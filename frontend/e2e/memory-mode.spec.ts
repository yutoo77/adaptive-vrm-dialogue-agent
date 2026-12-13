import { expect, test, type Page } from "@playwright/test";
import { stubLearningConsentStore } from "./learning-consent.fixture";

const key = "adaptive.everyday-settings.v1";
const stored = {
  "#use-persistent-memory": true,
  "#auto-learn-memory": true,
  "#suggest-memory": true,
  "#auto-learn-adaptation": false,
  "#auto-learn-behavior": false,
  "#adaptive-context": false,
};

async function openMemory(page: Page) {
  if (await page.locator("#settings-open").isHidden()) await page.locator("#room-menu").click();
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-memory").click();
  await expect(page.locator("[data-paper-go=mode]")).toBeVisible();
}

async function send(page: Page, text: string) {
  await page.locator("#dialogue-input").fill(text);
  const reply = page.waitForResponse(r => r.url().endsWith("/api/dialogue/stream") && r.ok());
  await page.locator("#dialogue-submit").click();
  const options = (await reply).request().postDataJSON();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  return options;
}

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", r => r.fulfill({ status: 404 }));
  await stubLearningConsentStore(page);
  await page.addInitScript(({ key, stored }) => {
    if (!localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify(stored));
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function (name, value) {
      if (name === key) {
        const writes = Number(sessionStorage.getItem("mode-writes") ?? "0");
        original.call(sessionStorage, "mode-writes", String(writes + 1));
        if (sessionStorage.getItem("storage-full")) throw new DOMException("full", "QuotaExceededError");
      }
      original.call(this, name, value);
    };
  }, { key, stored });
});

test("automatic and fallback modes round-trip without changing permissions or writing intermediate options", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 580 });
  const updates: string[] = [];
  page.on("request", r => {
    if (r.url().endsWith("/api/learning-consents") && r.method() !== "GET") updates.push(r.method());
  });
  const state = () => page.evaluate(key => ({
    writes: Number(sessionStorage.getItem("mode-writes")),
    options: JSON.parse(localStorage.getItem(key)!),
  }), key);
  const use = page.locator("#use-persistent-memory");
  const mode = page.locator("[data-paper-go=mode]");
  const auto = page.locator("[data-memory-mode=auto]");
  const summary = page.locator("#memory-mode-summary");
  await page.goto("/");
  await openMemory(page);
  await expect(summary).toHaveText("自動");
  await mode.press("Enter");
  await expect(auto).toHaveAttribute("aria-pressed", "true");
  await auto.press("Space");
  await page.locator("#settings-back").press("Enter");
  await expect(mode).toBeFocused();
  expect(await state()).toEqual({ writes: 0, options: stored });
  await use.uncheck();
  await expect(summary).toHaveText("自動は休止中");
  expect(await state()).toEqual({ writes: 1, options: { ...stored, "#use-persistent-memory": false } });
  await page.reload();
  await openMemory(page);
  await mode.click();
  await expect(auto).toBeDisabled();
  await expect(page.locator("#applied-dialogue-note")).toContainText("今は候補から選べます");
  await page.locator("#settings-close").click();
  expect(await send(page, "私は架空の紙風船を制作しています。")).toMatchObject({
    use_persistent_memory: false, auto_learn_memory: false, suggest_memory: true, auto_memory_external: false,
  });
  await expect(page.locator("#memory-review-open")).toBeVisible();
  await openMemory(page);
  await use.check();
  await expect(summary).toHaveText("自動");
  expect(await state()).toEqual({ writes: 2, options: stored });
  await mode.click();
  await page.locator("[data-memory-mode=manual]").click();
  const manual = { ...stored, "#auto-learn-memory": false, "#suggest-memory": false };
  expect(await state()).toEqual({ writes: 3, options: manual });
  await page.reload();
  await openMemory(page);
  await expect(summary).toHaveText("手動");
  await mode.click();
  await page.locator("[data-memory-mode=suggest]").click();
  expect(await state()).toEqual({ writes: 4, options: { ...manual, "#suggest-memory": true } });
  await auto.click();
  expect(await state()).toEqual({ writes: 5, options: stored });
  await page.locator("#settings-close").click();
  expect(await send(page, "ひと息つこう。")).toMatchObject({
    use_persistent_memory: true, auto_learn_memory: true, suggest_memory: true, auto_memory_external: false,
  });
  expect(updates).toEqual([]);
});

test("a failed combined mode write reports the local-only state and keeps the previous record intact", async ({ page }) => {
  await page.goto("/");
  await page.evaluate(() => sessionStorage.setItem("storage-full", "yes"));
  await openMemory(page);
  await page.locator("[data-paper-go=mode]").click();
  await page.locator("[data-memory-mode=manual]").click();
  await expect(page.locator("[data-everyday-save-error]")).toBeVisible();
  expect(await page.evaluate(key => localStorage.getItem(key), key)).toBe(JSON.stringify(stored));
  await page.locator("#settings-close").click();
  expect(await send(page, "テスト中です。")).toMatchObject({
    auto_learn_memory: false, suggest_memory: false, auto_memory_external: false,
  });
  await page.reload();
  await openMemory(page);
  await expect(page.locator("#memory-mode-summary")).toHaveText("自動");
});
