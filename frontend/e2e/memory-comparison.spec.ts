import { expect, test, type Page } from "@playwright/test";
import type { PersistentMemoryMutationResponse } from "../src/dialogue/types";

async function edit(page: Page, content: string, reading = false) {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  const created = await page.request.post("/api/memories", { data: { content } });
  expect(created.ok()).toBe(true);
  const { item } = await created.json() as PersistentMemoryMutationResponse;
  await page.goto("/");
  if (reading) {
    const input = page.locator("#dialogue-input");
    await input.fill("こんにちは");
    await page.locator("#dialogue-submit").click();
    await expect(page.locator("#speech-control")).toHaveAttribute("data-action", "stop");
  }
  await page.locator("#room-bookmark").waitFor({ state: "attached" });
  if (!await page.locator("#room-bookmark").isVisible()) await page.locator("#room-menu").click();
  await page.locator("#room-bookmark").click();
  const row = page.locator(`[data-memory-id="${item.id}"]`);
  await row.click();
  await page.locator(".memory-cap").getByRole("button", { name: "編集" }).click();
  const editor = row.locator("textarea");
  const url = "/api/memories/" + item.id;
  const writes: number[] = [];
  page.on("request", request => {
    if (request.method() === "PATCH" && request.url().endsWith(url)) {
      writes.push(request.postDataJSON().expected_revision as number);
    }
  });
  const compare = page.getByRole("button", { name: "変更を見比べる" });
  return { editor, row, url, compare, writes, item };
}

test("a second revision requires another review; preserve the caret, the stopped state and the new CAS", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { editor, row, url, compare, writes, item } = await edit(page, "夜は麦茶が好き");
  try {
    const draft = "夜は玄米茶が好き";
    await editor.fill(draft);
    await editor.evaluate((area: HTMLTextAreaElement) => area.setSelectionRange(2, 5, "backward"));
    const selection = () => editor.evaluate((area: HTMLTextAreaElement) =>
      [area.selectionStart, area.selectionEnd, area.selectionDirection]);
    const change = await page.request.patch(url, { data: { content: "夜は和紅茶が好き" } });
    expect(change.ok()).toBe(true);
    const first = (await change.json() as PersistentMemoryMutationResponse).item;
    await row.getByRole("button", { name: "保存", exact: true }).click();
    await compare.click();
    await expect(row.locator(".paper-current")).toContainText(first.content);
    await expect(editor).toHaveValue(draft);
    await expect(editor).toBeFocused();
    expect(await selection()).toEqual([2, 5, "backward"]);
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "編集を続ける" }).click();
    await expect(editor).toHaveValue(draft);
    expect(await selection()).toEqual([2, 5, "backward"]);
    await page.mouse.click(3, 3);
    await page.getByRole("button", { name: "編集を続ける" }).click();
    await expect(editor).toHaveValue(draft);
    expect(writes).toEqual([item.revision]);
    const stop = await page.request.patch(url, { data: { content: first.content, enabled: false } });
    expect(stop.ok()).toBe(true);
    const second = (await stop.json() as PersistentMemoryMutationResponse).item;
    expect(second.enabled).toBe(false);
    await row.getByRole("button", { name: "この文で保存" }).click();
    await expect(compare).toBeVisible();
    await expect(row.locator(".paper-current")).toBeHidden();
    await compare.click();
    await expect(row.locator(".paper-current")).toContainText("利用停止中");
    await expect(editor).toHaveValue(draft);
    expect(writes).toEqual([item.revision, first.revision]);
    const save = row.getByRole("button", { name: "停止したまま保存" });
    await expect(save).toBeEnabled();
    await save.evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
    await expect(row.locator(".paper-current")).toHaveCount(0);
    await expect(row.locator(".paper-lead")).toHaveText(draft);
    expect(writes).toEqual([item.revision, first.revision, second.revision]);
    const db = await page.request.get("/api/memories");
    expect((await db.json()).items).toContainEqual(expect.objectContaining({
      id: item.id, content: draft, enabled: false,
    }));
  } finally {
    expect((await page.request.delete(url)).ok()).toBe(true);
  }
});

test("a failed write preserves the draft; a deleted memory never becomes editable again", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 480 });
  const { editor, row, url, writes, item } = await edit(page, "朝の喫茶店の窓際");
  const verify = page.getByRole("button", { name: "現在の記憶を確認" });
  const draft = "朝の喫茶店の奥の席";
  await editor.fill(draft);
  await page.route("**" + url, route => route.abort(), { times: 1 });
  await row.getByRole("button", { name: "保存", exact: true }).click();
  await expect(verify).toBeVisible();
  await expect(page.locator("#memory-operation-error")).toHaveText("接続できません。下書きは残っています。");
  await expect(editor).toHaveValue(draft);
  await expect(row.getByRole("button", { name: "保存", exact: true })).toBeDisabled();
  await verify.click();
  await expect(row.locator(".paper-current")).toContainText(item.content);
  await expect(editor).toHaveValue(draft);
  expect(writes).toEqual([item.revision]);
  expect((await page.request.delete(url)).ok()).toBe(true);
  await row.getByRole("button", { name: "この文で保存" }).click();
  await expect(page.locator("#memory-operation-error")).toHaveText("記憶が見つかりません。下書きは残っています。");
  await verify.click();
  await expect(row).toHaveCount(0);
  await expect(page.locator(".memory-draft-recovery p")).toHaveText(draft);
  await expect(page.locator("#persistent-memory-list textarea")).toHaveCount(0);
  expect(writes).toEqual([item.revision, item.revision]);
  const db = await page.request.get("/api/memories");
  expect((await db.json()).items).not.toContainEqual(expect.objectContaining({ id: item.id }));
});

test("ending speech during review must not move the current memory or the draft", async ({ page }) => {
  await page.route("**/api/speech/health", route => route.fulfill({ json: {
    status: "ready", provider: "voicevox", speaker_id: 14, engine_version: null,
    speaker_name: null, style_name: null, credit: null, message: "音声エンジンに接続しました。",
  } }));
  await page.route("**/api/speech", () => { /* Keep synthesis pending until the user stops it. */ });
  const { editor, row, url, compare } = await edit(page, "朝は温かい飲み物", true);
  try {
    await editor.fill("朝は紅茶");
    expect((await page.request.patch(url, { data: { content: "朝は緑茶" } })).ok()).toBe(true);
    await row.getByRole("button", { name: "保存", exact: true }).click();
    await compare.click();
    const current = row.locator(".paper-current");
    const before = [await current.boundingBox(), await editor.boundingBox()];
    const stop = page.locator("#settings-dialog [data-panel-stop=speech]");
    await stop.click();
    await expect(stop).toBeHidden();
    expect([await current.boundingBox(), await editor.boundingBox()]).toEqual(before);
    await expect(editor).toHaveValue("朝は紅茶");
  } finally {
    expect((await page.request.delete(url)).ok()).toBe(true);
  }
});
