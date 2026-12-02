import { expect, test } from "@playwright/test";

test("concentration pauses only initiative across turns and resumes on explicit request", async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.abort());
  let proactivePosts = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname.startsWith("/api/proactive/")) proactivePosts++;
  });
  await page.goto("/");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
  await page.locator("summary").filter({ hasText: "対話の補助" }).click();
  await page.getByLabel("会話の区切りに前の話題を提案する").check();
  await page.getByLabel("集中するときに提案を休む時間").selectOption("5");
  await page.keyboard.press("Escape");
  const input = page.getByRole("textbox", { name: "メッセージ" });
  const send = page.getByRole("button", { name: "送信", exact: true });
  async function says(message: string) {
    await expect(send).toBeEnabled();
    await input.fill(message);
    const request = page.waitForRequest("**/api/dialogue/stream");
    await send.click();
    const options = (await request).postDataJSON().proactive;
    await expect(send).toBeEnabled();
    return options;
  }
  expect(await says("今は作業に集中したい。")).toMatchObject({ enabled: true, paused: true });
  expect(await says("続きはあとで。")).toMatchObject({ enabled: true, paused: true });
  expect(await says("もう話しかけていいよ。")).toMatchObject({ enabled: true, paused: false });
  expect(proactivePosts).toBe(0);
  await expect(page.locator("#dialogue-log .is-user")).toHaveCount(3);
});
