import { expect, test } from "@playwright/test";

// A fresh Core is required: the product's per-user cooldown is global to the
// process and must not disturb the existing initiative scenarios in CI.
test.skip(process.env["ADAPTIVE_EVERYDAY_ISOLATED_E2E"] !== "1",
  "Run this spec alone on a fresh synthetic browser-test Core.");

test("actual social question is observed by display and completed WAV and consumed by the next reply", async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
  await page.route("**/api/speech/health", (route) => route.fulfill({ json: {
    status: "ready", provider: "voicevox", speaker_id: 14, engine_version: null,
    speaker_name: null, style_name: null, credit: null, message: "音声エンジンに接続しました。",
  } }));
  await page.route("**/api/speech", (route) => {
    const wav = Buffer.alloc(4844);
    wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8);
    wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
    wav.writeUInt32LE(24000, 24); wav.writeUInt32LE(48000, 28);
    wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(4800, 40);
    return route.fulfill({ contentType: "audio/wav", body: wav });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "声かけ", exact: true }).click();
  await page.getByLabel("会話の合間に声をかける").check();
  await page.getByLabel("声でも伝える").check();
  const [start, end] = await page.evaluate(() => {
    const now = new Date();
    const opposite = (now.getHours() * 60 + now.getMinutes() + 720) % 1440;
    const format = (minutes: number) => [Math.floor(minutes / 60), minutes % 60]
      .map((part) => String(part).padStart(2, "0")).join(":");
    return [format(opposite), format((opposite + 10) % 1440)] as const;
  });
  await page.locator("#living-quiet-start").fill(start);
  await page.locator("#living-quiet-end").fill(end);
  await page.getByRole("button", { name: "設定を閉じる" }).click();

  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  const send = page.getByRole("button", { name: "送信", exact: true });
  const says = async (message: string) => {
    await input.fill(message);
    await send.click();
    await expect(input).toBeEnabled();
  };
  await says("こんにちは");
  const displayed = page.waitForResponse(r => r.url().endsWith("/api/proactive/heard")
      && r.request().postDataJSON().modality === "display");
  const heard = page.waitForResponse(r => r.url().endsWith("/api/proactive/heard")
      && r.request().postDataJSON().modality === "speech");
  await says("ちょっと雑談しよう");
  await expect(page.locator("#living-offer-use")).toContainText("心に残ったこと");
  expect((await displayed).status()).toBe(204);
  expect((await heard).status()).toBe(204);
  await says("うん、星空かな");
  await expect(page.locator("#dialogue-log .is-assistant").last()).toContainText("心に残ったこと");
  await says("うん、もういいよ");
  await expect(page.locator("#dialogue-log .is-assistant").last()).not.toContainText("心に残ったこと");
});
