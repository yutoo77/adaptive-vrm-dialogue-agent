import { expect, test, type Page } from "@playwright/test";
import type { PersistentMemoryItem, PersistentMemoryListResponse, PersistentMemoryMutationResponse } from "../src/dialogue/types";

// Teardown has its own Playwright budget: a slow UI step retains its original
// diagnostic rather than being reported as a timeout at a DELETE in finally.
const fixtures = new WeakMap<Page, string>();
test.afterEach(async ({ page }) => {
  const id = fixtures.get(page);
  if (id) expect((await page.request.delete(`/api/memories/${id}`, { timeout: 6_000 })).ok()).toBe(true);
});

test.beforeEach(async ({ page }) => {
  // These tests exercise settings and the real Mock backend without a local VRM.
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
});

async function openMemorySettings(page: Page): Promise<void> {
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
}

async function enableSuggestions(page: Page): Promise<void> {
  await page.locator("[data-paper-go=mode]").click();
  const suggestions = page.getByRole("button", { name: "候補から選ぶ", exact: true });
  await suggestions.click();
  await expect(suggestions).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Escape");
}

async function send(page: Page, text: string): Promise<void> {
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await input.fill(text);
  const sendButton = page.getByRole("button", { name: "送信", exact: true });
  await expect(sendButton).toBeEnabled();
  await Promise.all([
    page.waitForResponse(response => response.url().endsWith("/api/dialogue/stream") && response.ok()),
    input.press("Enter"),
  ]);
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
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
  await test.step("review from the conversation, then pause and edit", async () => {
    await send(page, proposed + "。");
    const shortcut = page.locator("#memory-review-open");
    await shortcut.click();
    const sheet = page.getByRole("dialog", { name: "このことを覚えておく？" });
    await expect(sheet).toBeVisible();
    await expect(page.locator("#settings-dialog")).toBeHidden();
    await expect(page.locator("#memory-candidate-preview")).toHaveText(proposed);
    await expect(page.locator("#memory-candidate-content")).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(shortcut).toBeFocused();
    await shortcut.press("Enter");
    await sheet.getByRole("button", { name: "内容を直す" }).click();
    const candidate = page.getByRole("textbox", { name: "記憶の候補を編集" });
    await expect(candidate).toHaveValue(proposed);
    expect((await loadMemories(page)).some((item) => item.content === proposed)).toBe(false);
    await candidate.fill(approved);
    const [created] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/memories") && r.request().method() === "POST" && r.ok()),
      page.getByRole("button", { name: "承認して保存", exact: true }).click(),
    ]);
    const result = await created.json() as PersistentMemoryMutationResponse;
    expect(result.created).toBe(true);
    expect(result.item.content).toBe(approved);
    fixtures.set(page, result.item.id);
    await expect(sheet).toBeHidden();
    await expect(shortcut).toBeHidden();
    await openMemorySettings(page);
    await page.locator("#memory-open-book").click();
    const item = page.locator(`[data-memory-id="${result.item.id}"]`);
    await expect(item.locator("textarea")).toBeHidden();
    await item.click();
    const more = page.getByRole("button", { name: "その他の操作", exact: true });
    await more.click();
    await item.getByRole("button", { name: "利用停止", exact: true }).click();
    await expect(item).toContainText("利用停止中");
    await more.click();
    await expect(item.getByRole("button", { name: "利用を再開", exact: true })).toBeEnabled();
    expect((await loadMemories(page)).find(({ content }) => content === approved)).toMatchObject({
      enabled: false, facet: "project", kind: "semantic", revision: 2,
    });
    const panelWidth = await page.locator(".settings-body").evaluate((container) => container.scrollWidth);
    expect(panelWidth).toBeLessThanOrEqual(390);
  });
});

test("a stale replacement is not saved and the user can reject the candidate", async ({ page }) => {
  const original = await page.request.post("/api/memories", {
    data: { content: "架空の灯台デモを目指しています", facet: "goal" },
  });
  expect(original.ok()).toBe(true);
  const { item, created } = await original.json() as PersistentMemoryMutationResponse;
  expect(created).toBe(true);
  fixtures.set(page, item.id);
  const updated = "別窓で更新した架空の灯台デモ";
  const proposed = "私は架空の月面デモを目指しています";
  await test.step("make a RAM suggestion and open its settings shortcut", async () => {
    await page.goto("/");
    await openMemorySettings(page);
    await enableSuggestions(page);
    await send(page, proposed + "。");
    await openMemorySettings(page);
    await page.locator("#memory-settings-review").click();
    await expect(page.locator("#memory-candidate-preview")).toHaveText(proposed);
    await page.getByLabel("保存方法").selectOption(item.id);
    await expect(page.locator("#memory-candidate-previous")).toContainText(item.content);
  });
  await test.step("change the stored version, then reject the stale proposal without overwriting", async () => {
    const changed = await page.request.patch(`/api/memories/${item.id}`, { data: { content: updated } });
    expect(changed.ok()).toBe(true);
    const conflict = page.waitForResponse((response) =>
      response.url().endsWith(`/api/memories/${item.id}`) &&
      response.request().method() === "PATCH",
    );
    await page.getByRole("button", { name: "更新を承認", exact: true }).click();
    expect((await conflict).status()).toBe(409);
    await expect(page.locator("#memory-candidate-error")).toBeVisible();
    await expect(page.locator("#memory-candidate-preview")).toHaveText(proposed);
    await page.getByRole("button", { name: "保存しない", exact: true }).click();
    await expect(page.locator("#memory-candidate-review")).toBeHidden();
    await expect(page.locator("#settings-memory")).toBeFocused();
    const items = await loadMemories(page);
    expect(items.find(({ id }) => id === item.id)?.content).toEqual(updated);
    expect(items.some(({ content }) => content === proposed)).toBe(false);
  });
});

test("opt-ins apply on the next turn without putting tool diagnostics in the scene", async ({ page }) => {
  await page.goto("/");
  await openMemorySettings(page);
  await page.locator("#use-persistent-memory").uncheck();
  await page.locator("#settings-back").click();
  await page.getByRole("tab", { name: "接し方", exact: true }).click();
  await page.locator("#policy-learning > summary").click();
  await expect(page.getByLabel("場面に合わせて返答やしぐさを変える")).not.toBeChecked();
  await page.getByLabel("場面に合わせて返答やしぐさを変える").check();
  await page.locator("#settings-back").click();
  await expect(page.locator("#policy-learning > summary")).toBeFocused();
  await page.locator("#settings-back").click();
  await page.getByRole("tab", { name: "接続", exact: true }).click();
  await page.locator("#settings-connection summary").filter({ hasText: /^対話の補助$/ }).click();
  await expect(page.getByLabel("学習資料の検索を許可する")).not.toBeChecked();
  await page.getByLabel("学習資料の検索を許可する").check();
  await page.keyboard.press("Escape");

  await send(page, "資料を調べて：SQLiteのトランザクションを短く教えて");
  await expect(page.locator("#current-utterance p")).toContainText("SQLiteのトランザクション");
  await expect(page.locator("#current-utterance")).not.toContainText("search_learning_cards");
  await expect(page.locator("#response-style-select")).toHaveValue("balanced");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "接続", exact: true }).click();
  await page.getByText("直前の対話で使った情報", { exact: true }).click();
  const diagnostics = page.locator("#applied-context-trace");
  await expect(diagnostics).toContainText("目的：学習 ／ 話し方：短め");
  await expect(diagnostics).toContainText("記憶検索：使わない");
  await expect(diagnostics).toContainText("資料検索：2回");
});
