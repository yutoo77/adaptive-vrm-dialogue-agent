import { expect, test } from "@playwright/test";

for (const width of [320, 1366]) {
  test("keyboard: keep focus on the originating row and preserve the draft at " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 320 ? 430 : 900 });
    await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
    await page.goto("/");
    const draft = page.locator("#dialogue-input");
    if (!await draft.isVisible()) await page.locator("#keyboard-toggle").press("Enter");
    await draft.fill("あとで続ける話");
    await draft.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(2, 5));
    const opener = page.locator("#settings-open");
    if (!await opener.isVisible()) await page.locator("#room-menu").press("Enter");
    await opener.press("Enter");
    await page.locator("#settings-tab-voice").press("ArrowDown");
    const memory = page.locator("#settings-tab-memory");
    await expect(memory).toBeFocused();
    await page.keyboard.press("Enter");
    const mode = page.locator("[data-paper-go=mode]");
    const back = page.locator("#settings-back");
    const before = await back.boundingBox();
    await mode.press("Enter");
    await expect(page.locator("[data-memory-mode=auto]")).toBeInViewport();
    if (width > 860) expect(await back.boundingBox()).toEqual(before);
    await back.press("Enter");
    await expect(mode).toBeFocused();
    await back.press("Enter");
    await expect(memory).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(opener).toBeFocused();
    await expect(draft).toHaveValue("あとで続ける話");
    expect(await draft.evaluate((el: HTMLTextAreaElement) =>
      [el.selectionStart, el.selectionEnd])).toEqual([2, 5]);
  });
}
