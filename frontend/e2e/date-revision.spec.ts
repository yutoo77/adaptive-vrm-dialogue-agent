import { expect, test } from "@playwright/test";
import type { PersistentMemoryMutationResponse } from "../src/dialogue/types";

test("folding a deadline only changes the draft; one save keeps the sentence and composer selection", async ({ page }) => {
  const content = "夜の読書には玄米茶が好き";
  const scope = "家で本を読むとき";
  const { item } = await (await page.request.post("/api/memories", { data: {
    content, timeline: { horizon: "stable", scope },
  } })).json() as PersistentMemoryMutationResponse;
  const path = "/api/memories/" + item.id;
  try {
    await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
    await page.setViewportSize({ width: 320, height: 740 });
    const at = (s: string) => page.locator(s);
    const opener = at("#room-bookmark");
    const open = async () => {
      if (!await opener.isVisible()) await at("#room-menu").press("Enter");
      await opener.press("Enter");
      await at(`[data-memory-id="${item.id}"]`).first().click();
      await at(`[data-dates-for="${item.id}"]`).click();
    };
    await page.goto("/");
    const draft = at("#dialogue-input");
    if (!await draft.isVisible()) await at("#keyboard-toggle").press("Enter");
    await draft.fill("今度は、どんなお茶にしよう。");
    await draft.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(4, 8, "backward"));
    const writes: string[] = [];
    page.on("request", request => {
      if (request.url().endsWith(path) && request.method() === "PATCH") writes.push(request.method());
    });
    await open();
    await at(".date-add").click();
    await at(".date-add-list").getByText("会話で使う期限").click();
    await at(".date-inline input").fill("2099-07-21T16:30");
    await at(".date-inline-actions").getByText("折りたたむ").click();
    await expect(at(".date-value[data-key=expires_at]")).toBeFocused();
    expect(writes).toHaveLength(0);
    await at(".date-foot").getByRole("button", { name: "変更を保存" }).click();
    await expect(at(".date-status")).toHaveText("記憶を保存しました。");
    await at("#settings-close").click();
    await expect(opener).toBeFocused();
    await expect(draft).toHaveValue("今度は、どんなお茶にしよう。");
    await draft.focus();
    expect(await draft.evaluate((el: HTMLTextAreaElement) =>
      [el.selectionStart, el.selectionEnd, el.selectionDirection])).toEqual([4, 8, "backward"]);
    await page.reload();
    await open();
    await expect(at(".date-edit textarea")).toHaveValue(content);
    await expect(at(".date-kind select")).toHaveValue("stable");
    await expect(at(".date-value[data-key=scope]")).toContainText(scope);
    await expect(at(".date-value[data-key=expires_at]")).toContainText("2099/07/21 16:30");
    expect(writes).toEqual(["PATCH"]);
  } finally {
    await page.request.delete(path);
  }
});

test("date edits rebase twice, never resume a paused entry or recreate a deleted one", async ({ page }) => {
  const api = page.request;
  const response = await api.post("/api/memories", {data: {
    content: "夜の読書には玄米茶が好き", timeline: {horizon:"stable", scope: "家", occurred_at: "2025-02-07T09:01:18+09:00"},
  }});
  expect(response.ok()).toBe(true);
  const {item} = await response.json() as PersistentMemoryMutationResponse;
  const path = "/api/memories/" + item.id;
  await page.route("**/models/private/character.vrm", route => route.fulfill({status:404}));
  try {
    await page.setViewportSize({width:320,height:740});
    await page.goto("/");
    const at = (selector: string) => page.locator(selector);
    await at("#room-menu").click();
    await at("#room-bookmark").click();
    await at(`[data-memory-id="${item.id}"]`).first().click();
    await at(`[data-dates-for="${item.id}"]`).click();
    const scope = at('.date-value[data-key="scope"]');
    const kind = at(".date-kind select");
    await kind.selectOption("temporary");
    await expect(at(".date-value[data-key=expires_at]")).toContainText("必須");
    await kind.selectOption("stable");
    await expect(scope).toContainText("家");
    await at(".date-add").click();
    await at(".date-add-list").getByText("会話で使う期限").click();
    const expiry = "2029-12-31T21:30";
    await at(".date-inline input").fill(expiry);
    await at(".date-inline-actions").getByText("折りたたむ").click();
    const save = at("[data-timeline-save]");
    const current = at(".date-current");
    const draft = at(".date-edit textarea");
    const refresh = at(".date-again");
    const deadline = at(".date-value[data-key=expires_at]");

    const update = async (data: object) => {
      const res = await api.patch(path, {data});
      expect(res.ok()).toBe(true);
      return ((await res.json()) as PersistentMemoryMutationResponse).item;
    };
    const first = await update({content:"朝の読書には玄米茶が好き", expected_revision:item.revision});
    await save.click();
    await refresh.click();
    await expect(current).toContainText(first.content);
    await expect(draft).toHaveValue(first.content);
    await expect(deadline).toContainText("2029/12/31 21:30");
    const second = await update({content:first.content, enabled:false, expected_revision:first.revision});
    await save.click();
    await refresh.click();
    await expect(current).toContainText("利用停止中");
    await expect(save).toHaveText("停止したまま保存");
    const saving = page.waitForResponse(r => r.url().endsWith(path) && r.request().method() === "PATCH");
    await save.click();
    const saved = await saving;
    expect(saved.ok()).toBe(true);
    expect(saved.request().postDataJSON()).toMatchObject({expected_revision:second.revision});
    const entry = (await saved.json() as PersistentMemoryMutationResponse).item;
    expect(entry).toMatchObject({enabled:false,content:first.content,timeline:{scope:"家",occurred_at:item.timeline?.occurred_at}});
    expect(Date.parse(entry.timeline!.expires_at!)).toBe(Date.parse(expiry));
    await deadline.click();
    await at(".date-inline-actions").getByText("解除").click();
    await expect(at(".date-impact")).toContainText("期限を解除");
    await page.route("**"+path, route => route.abort(), {times:1});
    await save.click();
    await expect(at(".date-status")).toContainText("保存を確認できません");
    await refresh.click();
    await expect(current).toContainText("2029/12/31");
    await expect(deadline).toHaveCount(0);
    expect((await api.delete(path)).ok()).toBe(true);
    await save.click();
    await refresh.click();
    await expect(current).toContainText("削除");
    await expect(save).toBeHidden();
    await expect(draft).toHaveValue(first.content);
    await at("#settings-back").click();
    await at(".date-confirm").getByText("編集を続ける").click();
    await expect(save).toBeHidden();
  } finally {
    await api.delete(path);
  }
});
