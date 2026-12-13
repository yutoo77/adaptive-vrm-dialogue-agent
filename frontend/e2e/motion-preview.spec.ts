import { expect, test, type Page } from "@playwright/test";

async function characterSettings(page: Page) {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.goto("/");
  await expect(page.locator("#dialogue-input")).toBeEnabled();
  if (await page.locator("#room-menu").isVisible()) await page.locator("#room-menu").click();
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-character").click();
}

test("motion preview respects reduced motion, including after restoring automatic performance", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await characterSettings(page);
  const mode = page.locator("#performance-motion-mode");
  await expect(mode.locator("option:checked")).toHaveText("OS設定（控えめ）");
  await page.getByText("しぐさを試す", { exact: true }).click();
  await expect(page.locator(".state-section .motion-note")).toContainText("OSの設定");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await expect(page.locator(".state-section .motion-note")).toBeHidden();
  await page.locator("#settings-back").click();
  await mode.selectOption("reduced");
  await page.getByText("演技の強さ", { exact: true }).click();
  await expect(page.locator(".performance-preview-controls .motion-note")).toBeVisible();
  await page.locator('[data-performance-intensity="0.9"]').click();
  await expect(page.locator("#performance-preview-reset")).toBeDisabled();
  await page.locator("#performance-preview-play").click();
  // No VRM: don't hide the controls for a gesture that cannot be seen.
  await expect(page.locator(".motion-view")).toHaveCount(0);
  await page.locator("#performance-preview-reset").click();
  await expect(page.locator("#performance-preview-play")).toBeFocused();
  await page.locator("#settings-back").click();
  await expect(mode).toHaveValue("reduced");
});

test("a short sheet preserves the trigger, scroll and selection without reopening a closed dialog", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await characterSettings(page);
  await page.getByText("演技の強さ", { exact: true }).click();
  const choice = page.locator('[data-performance-intensity="0.9"]');
  await choice.click();
  // Leave only part of the sheet visible to require a real scroll.
  await page.setViewportSize({ width: 320, height: 340 });
  const trigger = page.locator("#performance-preview-play");
  await trigger.scrollIntoViewIfNeeded();
  const body = page.locator("#settings-dialog .settings-body");
  const scroll = await body.evaluate(el => el.scrollTop);
  expect(scroll).toBeGreaterThan(0);
  // Exercise the transient sheet independently of any privately installed VRM.
  const preview = () => trigger.evaluate(async el => {
    const path = "/src/ui/motionPreview.ts";
    const { showMotionPreview } = await import(path) as typeof import("../src/ui/motionPreview");
    showMotionPreview(el as HTMLButtonElement, "しぐさ");
  });
  await preview();
  const back = page.getByRole("button", { name: "調整に戻る" });
  await expect(back).toBeFocused();
  await back.click();
  await expect(trigger).toBeFocused();
  await expect(choice).toHaveAttribute("aria-pressed", "true");
  expect(await body.evaluate(el => el.scrollTop)).toBe(scroll);
  await preview();
  await page.keyboard.press("Escape");
  await expect(page.locator("#settings-dialog")).toBeHidden();
  await expect(page.locator(".motion-view")).toHaveCount(0);
});
