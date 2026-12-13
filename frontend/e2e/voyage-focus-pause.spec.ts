import { expect, test } from "@playwright/test";

test("phone: quiet settings are contextual; toggling initiative never restores separate opt-ins", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/models/private/character.vrm", route => route.abort());
  await page.route("**/api/health", async route => {
    const local = await route.fetch();
    await route.fulfill({ json: { ...await local.json(), proactive_model_configured: true } });
  });
  await page.goto("/");
  await page.locator("#settings-open").click();
  await page.getByRole("tab", { name: "声かけ" }).click();
  const master = page.locator("#living-initiative");
  const hours = page.locator("#living-quiet-start");
  const voice = page.locator("#living-speak");
  const model = page.locator("#living-model-initiative");
  const idle = page.locator("#living-idle-initiative");
  await expect(master).not.toBeChecked();
  for (const control of [hours, voice, model, idle]) await expect(control).toBeHidden();
  await master.check();
  await expect(model).toBeEnabled();
  await expect(idle).toBeHidden();
  await hours.fill("23:15");
  await voice.check();
  await page.locator("[data-grant=living-model-initiative]").click();
  await expect(page.locator("#living-model-privacy")).toBeVisible();
  await model.check();
  await idle.check();
  await page.locator("#settings-back").click();
  await master.uncheck();
  for (const control of [hours, voice, model, idle]) await expect(control).toBeHidden();
  await master.check();
  await expect(hours).toHaveValue("23:15");
  for (const control of [voice, model, idle]) await expect(control).not.toBeChecked();
  await expect(idle).toBeDisabled();
  await master.uncheck();
  await page.keyboard.press("Escape");
  await page.locator("#dialogue-input").fill("しばらく話しかけないで。");
  const request = page.waitForRequest("**/api/dialogue/stream");
  await page.locator("#dialogue-input").press("Enter");
  expect((await request).postDataJSON().proactive).toBeUndefined();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await page.locator("#settings-open").click();
  await page.getByRole("tab", { name: "声かけ" }).click();
  await page.getByRole("button", { name: "一時停止を解除" }).click();
  await expect(master).toBeFocused();
  await expect(page.locator("#living-pause-note")).toBeHidden();
  await expect(master).not.toBeChecked();
  await expect(hours).toBeHidden();
});

test("concentration pauses only initiative across turns and resumes on explicit request", async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.abort());
  let proactivePosts = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname.startsWith("/api/proactive/")) proactivePosts++;
  });
  await page.goto("/");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "声かけ", exact: true }).click();
  await page.getByLabel("会話の合間に声をかける").check();
  await page.getByLabel("集中モードの長さ").selectOption("5");
  await page.keyboard.press("Escape");
  const input = page.getByRole("textbox", { name: "メッセージ" });
  const send = page.getByRole("button", { name: "送信", exact: true });
  async function says(message: string) {
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    await input.fill(message);
    const request = page.waitForRequest("**/api/dialogue/stream");
    await send.click();
    const options = (await request).postDataJSON().proactive;
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    return options;
  }
  expect(await says("今は作業に集中したい。")).toMatchObject({ enabled: true, paused: true });
  expect(await says("続きはあとで。")).toMatchObject({ enabled: true, paused: true });
  expect(await says("もう話しかけていいよ。")).toMatchObject({ enabled: true, paused: false });
  expect(proactivePosts).toBe(0);
  await expect(page.locator("#dialogue-log .is-user")).toHaveCount(3);
});

test("quiet without a duration survives reload; normal chat does not undo it", async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
  const input = page.getByRole("textbox", { name: "メッセージ" });
  const send = page.getByRole("button", { name: "送信", exact: true });
  const opened = async () => {
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await page.getByRole("tab", { name: "声かけ", exact: true }).click();
  };
  const says = async (message: string, paused: boolean) => {
    await input.fill(message);
    const request = page.waitForRequest("**/api/dialogue/stream");
    await send.click();
    expect((await request).postDataJSON().proactive).toMatchObject({ enabled: true, everyday: true, paused });
    await expect(input).toBeEnabled();
  };
  await page.goto("/");
  await opened();
  await page.getByLabel("会話の合間に声をかける").check();
  await page.getByRole("button", { name: "設定を閉じる" }).click();
  await says("しばらく話しかけないで。", true);
  await page.reload();
  await says("こんにちは。", true);
  await opened();
  await expect(page.getByLabel("会話の合間に声をかける")).toBeChecked();
  await expect(page.getByRole("button", { name: "声かけを再開" })).toBeVisible();
  await expect(page.locator("#living-pause-note")).toContainText("一時停止中");
  await page.getByRole("button", { name: "設定を閉じる" }).click();
  await says("もう話しかけていいよ。", false);
});
