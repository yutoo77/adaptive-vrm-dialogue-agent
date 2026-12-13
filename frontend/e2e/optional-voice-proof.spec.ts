import { expect, test } from "@playwright/test";

test("real local VOICEVOX playback emits an actual behavior receipt", async ({ page }) => {
  test.skip(process.env["ADAPTIVE_E2E_REAL_VOICEVOX"] !== "1", "requires an isolated local VOICEVOX engine");
  const realAvatar = process.env["ADAPTIVE_E2E_VRM_FIXTURE"];
  await page.route("**/models/private/character.vrm", route => route.fulfill(
    realAvatar ? { path: realAvatar, contentType: "model/gltf-binary" } : { status: 404 },
  ));
  const avatar = realAvatar ? page.waitForResponse("**/models/private/character.vrm") : undefined;
  await page.goto("/", { waitUntil: "domcontentloaded" });
  if (avatar) {
    const renderedAsset = await avatar;
    expect(renderedAsset.ok()).toBeTruthy();
    expect(renderedAsset.headers()["content-type"]).toBe("model/gltf-binary");
    await expect(page.locator("canvas").first()).toBeVisible();
    await expect(page.locator("#model-status")).toHaveAttribute("data-status", "ready");
  }
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "接し方", exact: true }).click();
  await page.locator("#policy-learning > summary").click();
  await page.locator("#auto-learn-behavior").check();
  await page.keyboard.press("Escape");
  // Check the bytes independently. Prefetched browser requests can be
  // cancelled when the streamed dialogue switches to the final playback plan.
  const sample = await page.request.post("/api/speech", { data: { text: "音声試験です。" } });
  expect(sample.ok()).toBeTruthy();
  const sampleBody = await sample.body();
  expect(sampleBody.subarray(0, 4).toString()).toBe("RIFF");
  const decoded = page.waitForResponse(reply =>
    reply.url().endsWith("/api/speech") && reply.ok() && reply.headers()["content-type"]?.includes("audio/wav"));
  const playback = page.waitForResponse(reply => reply.ok() && reply.url().endsWith("/presentation") &&
    reply.request().postDataJSON()?.speech === "completed");
  await page.getByRole("textbox", { name: "メッセージ", exact: true }).fill("こんにちは");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  const [audio, acknowledgement] = await Promise.all([decoded, playback]);
  expect(audio.headers()["x-speech-speaker-id"]).toBe("14");
  expect(acknowledgement.status()).toBe(204);
});
