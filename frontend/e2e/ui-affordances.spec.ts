import { expect, test, type Locator, type Page } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
});

async function focusUsingTab(page: Page, target: Locator): Promise<void> {
  for (let index = 0; index < 30; index += 1) {
    if (await target.evaluate(element => element === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error("The icon control was not reachable with Tab");
}

test("keyboard access to conversation controls preserves drafts and returns focus", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await input.fill("送信前の下書き");
  const history = page.getByRole("button", { name: "会話履歴を開く", exact: true });
  await focusUsingTab(page, history);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog", { name: "会話履歴" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(history).toBeFocused();
  await expect(input).toHaveValue("送信前の下書き");
  await input.press("Enter");
  await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(1);
  await history.click();
  const reset = page.getByRole("button", { name: "新しい会話", exact: true });
  await focusUsingTab(page, reset);
  await page.keyboard.press("Enter");
  await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(0);
  await expect(page.locator("#current-utterance")).toBeEmpty();
});

test.describe("touch access without hover", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("scene controls and the fixed-reply disclosure are reachable by tapping", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("#room-connection-notice")).toBeHidden();

    const share = page.getByRole("button", { name: "見せる", exact: true });
    expect((await share.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    await share.tap();
    await expect(page.getByRole("dialog", { name: "しずくに見せる" })).toBeVisible();
    await page.locator("#vision-close").tap();
    await page.locator("#settings-open").tap();
    await page.locator("#settings-tab-character").tap();
    await expect(page.getByRole("tabpanel", { name: "キャラクター", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "設定を閉じる" }).tap();
    await page.getByRole("button", { name: "会話履歴を開く", exact: true }).tap();
    await expect(page.getByRole("dialog", { name: "会話履歴", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "履歴を閉じる" }).tap();
    await page.locator("#history-open").tap();
    await page.getByRole("button", { name: "新しい会話", exact: true }).tap();
    await expect(page.getByRole("textbox", { name: "メッセージ", exact: true })).toBeEnabled();

    await page.getByRole("button", { name: "設定", exact: true }).tap();
    await page.getByRole("tab", { name: "接続", exact: true }).tap();
    await expect(page.locator("#dialogue-provider")).toHaveText("定型応答");
    const privacy = page.locator("#dialogue-privacy");
    await privacy.scrollIntoViewIfNeeded();
    await expect(privacy).toBeVisible();
    await expect(privacy).toContainText("この対話は外部に送りません");
    await expect(privacy).toContainText("このセッション");
    await expect(privacy).toContainText("許可した自動記憶");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  });
});

test("OpenAI keeps external transmission visible and explains context and cost in settings", async ({ page }) => {
  // Display-only health fixture: no request is sent to an external LLM.
  await page.route("**/api/health", async route => {
    const response = await route.fetch();
    const health: unknown = await response.json();
    await route.fulfill({ response, json: { ...(health as object), provider: "openai" } });
  });
  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await page.goto("/");
    const notice = page.locator("#room-connection-notice");
    await expect(notice).toContainText("会話の応答にOpenAIを使います");
    await notice.getByRole("button", { name: "接続", exact: true }).click();
    await expect(page.locator("#dialogue-provider")).toHaveText("OpenAI");
    await expect(page.locator("#dialogue-provider-note")).toBeVisible();
    await expect(page.locator("#dialogue-provider-note")).toHaveText("会話を外部に送信");
    const privacy = page.locator("#dialogue-privacy");
    await privacy.scrollIntoViewIfNeeded();
    await expect(privacy).toContainText("会話の抜粋");
    await expect(privacy).toContainText("利用を許可した関連記憶");
    await expect(privacy).toContainText("従量課金");
    await expect(privacy).toContainText("モデル本体と録音音声は対話APIには送りません");
    await expect(privacy).toBeVisible();
    await page.keyboard.press("Escape");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
  }
});
