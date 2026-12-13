import { expect, test } from "@playwright/test";

test("the room keeps diagnosis out of sight and exposes icon actions to the keyboard", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.goto("/");
  const provider = page.locator("#dialogue-provider");
  await expect(provider).toContainText("定型応答");
  await expect(provider).toBeHidden();
  await expect(page.locator("#room-connection-notice")).toBeHidden();

  const historyButton = page.getByRole("button", { name: "会話履歴を開く" });
  await page.keyboard.press("Tab");
  await historyButton.focus();
  await expect(historyButton).toBeFocused();
  await expect.poll(() => historyButton.evaluate(button => getComputedStyle(button, "::after").visibility))
    .toBe("visible");
  await historyButton.press("Enter");
  const history = page.getByRole("dialog", { name: "会話履歴" });
  await expect(history).toBeVisible();
  await expect(history.getByRole("button", { name: "履歴を閉じる" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(history).toBeHidden();
  await expect(historyButton).toBeFocused();

  const composer = page.locator(".dialogue-dock");
  await expect(composer.getByRole("button", { name: /見せる/ })).toBeVisible();
  const message = composer.getByRole("textbox", { name: "メッセージ" });
  await message.fill("空の色について話そう");
  await message.press("Enter");
  await expect(composer.locator(".scene-utterance")).not.toBeEmpty();
  await historyButton.click();
  await expect(history.locator(".dialogue-message.is-user")).toHaveText(/空の色について話そう/);
  await expect(history.locator(".dialogue-message.is-assistant:not(.is-streaming)")).toHaveCount(1);
  // The close event is queued. Keyboard focus may have already moved on by delivery.
  await history.evaluate(async node => {
    const closed = new Promise<void>(resolve => node.addEventListener("close", () => resolve(), { once: true }));
    (node as HTMLDialogElement).close();
    document.querySelector<HTMLTextAreaElement>("#dialogue-input")!.focus();
    await closed;
  });
  await expect(message).toBeFocused();
});

test("the transfer index only navigates, and Back returns to the chosen purpose", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({status:404}));
  const writes: string[] = [];
  await page.goto("/");
  await expect(page.locator("#dialogue-provider")).toContainText("定型応答");
  await page.locator("#settings-open").click();
  await page.locator("#settings-transfers").click();
  page.on("request", request => {
    if (/consent|permissions/.test(request.url()) && request.method() !== "GET") writes.push(request.url());
  });
  const index = page.locator("#settings-privacy");
  const entries = index.locator("[data-purpose]");
  await expect(entries).toHaveCount(6);
  for (const entry of await entries.all()) {
    const id = await entry.getAttribute("data-purpose");
    await entry.focus();
    await entry.press("Enter");
    await expect(index).toBeHidden();
    const target = page.locator("#" + id);

    if (id === "living-model-initiative" || id === "experience-reflection-automatic-external") {
      const pageForPurpose = page.locator(`[data-paper-view="${id}"]`);
      await expect(pageForPurpose).toBeVisible();
      await expect(pageForPurpose.locator("[data-why]")).not.toBeEmpty();
      await expect(pageForPurpose.locator("[data-paper-go]")).toBeVisible();
    } else await expect(target).toBeVisible();
    await page.locator("#settings-back").click();
    await expect(entry).toBeFocused();
  }
  await page.locator("#settings-back").click();
  await expect(page.locator("#settings-transfers")).toBeFocused();
  expect(writes).toEqual([]);
});

test.describe("inspection with a software keyboard-sized viewport", () => {
  test.use({hasTouch:true, viewport:{width:390,height:480}});
  test("a long press does not open a sheet; the next tap still works", async ({page}) => {
    await page.route("**/models/private/character.vrm", route => route.fulfill({ status:404 }));
    await page.goto("/");
    const menu = page.locator("#room-menu");
    await menu.tap();
    const opener = page.locator("#settings-open");
    const rect = await opener.boundingBox();
    const cdp = await page.context().newCDPSession(page);
    await cdp.send("Input.dispatchTouchEvent", {type:"touchStart", touchPoints:[{
      x:rect!.x + rect!.width/2, y:rect!.y + rect!.height/2,
    }]});
    await expect(opener).toHaveAttribute("data-inspected", "");
    await cdp.send("Input.dispatchTouchEvent", {type:"touchEnd",touchPoints:[]});
    await expect(page.locator("#settings-dialog")).toBeHidden();
    await opener.tap();
    await expect(page.locator("#settings-dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(opener).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(menu).toBeFocused();
  });
});
