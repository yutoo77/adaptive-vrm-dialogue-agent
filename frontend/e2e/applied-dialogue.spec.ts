import { expect, test, type Page } from "@playwright/test";
import type { PersistentMemoryItem, PersistentMemoryListResponse, PersistentMemoryMutationResponse } from "../src/dialogue/types";

test.beforeEach(async ({ page }) => {
  // These tests exercise settings and the real Mock backend without a local VRM.
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
});

async function openMemorySettings(page: Page): Promise<void> {
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
}

async function enableSuggestions(page: Page): Promise<void> {
  await page.locator("summary").filter({ hasText: /^対話の補助$/ }).click();
  await page.getByLabel("記憶の候補を提案する").check();
  await page.keyboard.press("Escape");
}

async function send(page: Page, text: string): Promise<void> {
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await input.fill(text);
  await input.press("Enter");
  await expect(page.getByRole("button", { name: "送信", exact: true })).toBeEnabled();
}

async function loadMemories(page: Page): Promise<readonly PersistentMemoryItem[]> {
  const response = await page.request.get("/api/memories");
  expect(response.ok()).toBe(true);
  const memoryList = await response.json() as PersistentMemoryListResponse;
  return memoryList.items;
}

test("suggested memory is RAM-only until reviewed, then can be disabled", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await openMemorySettings(page);
  await enableSuggestions(page);
  const proposed = "私は架空の月灯り工房を開発しています";
  const approved = "架空の月灯り工房を試作しています";
  try {
    await send(page, proposed + "。");
    await openMemorySettings(page);
    const candidate = page.getByRole("textbox", { name: "記憶の候補を編集" });
    await expect(candidate).toHaveValue(proposed);
    expect((await loadMemories(page)).some((item) => item.content === proposed)).toBe(false);
    await candidate.fill(approved);
    await page.getByRole("button", { name: "承認して保存", exact: true }).click();
    await expect(candidate).toBeHidden();
    const item = page.locator(".persistent-memory-item").filter({
      has: page.getByRole("textbox", { name: "長期記憶: " + approved, exact: true }),
    });
    await expect(item.locator("textarea")).toHaveValue(approved);
    await item.getByRole("button", { name: "利用停止", exact: true }).click();
    await expect(item.getByRole("button", { name: "利用を再開", exact: true })).toBeEnabled();
    expect((await loadMemories(page)).find(({ content }) => content === approved)).toMatchObject({
      enabled: false, facet: "project", kind: "semantic", revision: 2,
    });
    const panelWidth = await page.locator(".settings-body").evaluate((container) => container.scrollWidth);
    expect(panelWidth).toBeLessThanOrEqual(390);
  } finally {
    const saved = (await loadMemories(page)).find(({ content }) => content === approved);
    if (saved) await page.request.delete(`/api/memories/${saved.id}`);
  }
});

test("a stale replacement is not saved and the user can reject the candidate", async ({ page }) => {
  const original = await page.request.post("/api/memories", {
    data: { content: "架空の灯台デモを目指しています", facet: "goal" },
  });
  expect(original.ok()).toBe(true);
  const { item } = await original.json() as PersistentMemoryMutationResponse;
  const updated = "別窓で更新した架空の灯台デモ";
  try {
    await page.goto("/");
    await openMemorySettings(page);
    await enableSuggestions(page);
    const proposed = "私は架空の月面デモを目指しています";
    await send(page, proposed + "。");
    await openMemorySettings(page);
    await expect(page.getByRole("textbox", { name: "記憶の候補を編集" })).toHaveValue(proposed);
    await page.getByLabel("保存方法").selectOption(item.id);
    await expect(page.locator("#memory-candidate-previous")).toContainText(item.content);
    const changed = await page.request.patch(`/api/memories/${item.id}`, { data: { content: updated } });
    expect(changed.ok()).toBe(true);
    const conflict = page.waitForResponse((response) =>
      response.url().endsWith(`/api/memories/${item.id}`) &&
      response.request().method() === "PATCH",
    );
    await page.getByRole("button", { name: "更新を承認", exact: true }).click();
    expect((await conflict).status()).toBe(409);
    await expect(page.locator("#memory-operation-error")).toBeVisible();
    await expect(page.getByRole("textbox", { name: "記憶の候補を編集" })).toHaveValue(proposed);
    await page.getByRole("button", { name: "保存しない", exact: true }).click();
    await expect(page.locator("#memory-candidate-review")).toBeHidden();
    const items = await loadMemories(page);
    expect(items.find(({ id }) => id === item.id)?.content).toEqual(updated);
    expect(items.some(({ content }) => content === proposed)).toBe(false);
  } finally {
    await page.request.delete(`/api/memories/${item.id}`);
  }
});

test("opt-ins apply on the next turn without putting tool diagnostics in the scene", async ({ page }) => {
  await page.goto("/");
  await openMemorySettings(page);
  await page.locator("summary").filter({ hasText: /^対話の補助$/ }).click();
  await expect(page.getByLabel("会話に合わせて調整する")).not.toBeChecked();
  await expect(page.getByLabel("学習資料の検索を許可する")).not.toBeChecked();
  await page.getByLabel("会話に合わせて調整する").check();
  await page.getByLabel("学習資料の検索を許可する").check();
  await page.getByLabel("保存した記憶を使う").uncheck();
  await page.keyboard.press("Escape");

  await send(page, "資料を調べて：SQLiteのトランザクションを短く教えて");
  await expect(page.locator("#current-utterance p")).toContainText("SQLiteのトランザクション");
  await expect(page.locator("#current-utterance")).not.toContainText("search_learning_cards");
  await expect(page.getByRole("combobox", { name: "話し方", exact: true })).toHaveValue("balanced");
  await openMemorySettings(page);
  await page.getByText("直前の対話で使った情報", { exact: true }).click();
  const diagnostics = page.locator("#applied-context-trace");
  await expect(diagnostics).toContainText("目的：学習 ／ 話し方：短め");
  await expect(diagnostics).toContainText("記憶検索：使わない");
  await expect(diagnostics).toContainText("資料検索：2回");
});
