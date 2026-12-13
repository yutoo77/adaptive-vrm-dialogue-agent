import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
});

test("can write offline, reconnect in place and choose when the draft is sent", async ({ page }) => {
  let offline = true;
  let sends = 0;
  await page.route("**/api/health", (route) => offline ? route.abort("failed") : route.continue());
  page.on("request", (request) => { if (request.url().endsWith("/api/dialogue/stream")) sends++; });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const input = page.getByLabel("メッセージ", { exact: true });
  const send = page.getByRole("button", { name: "送信", exact: true });
  const reconnect = page.getByRole("button", { name: "再接続", exact: true });
  await expect(reconnect).toBeInViewport();
  await expect(input).toBeEnabled();
  await input.fill("こんにちは。接続を待ちながら書いた文です。");
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeDisabled();
  await input.press("Enter");
  expect(sends).toBe(0);
  offline = false;
  await reconnect.click();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await expect(reconnect).toBeHidden();
  await expect(input).toHaveValue("こんにちは。接続を待ちながら書いた文です。");
  expect(sends).toBe(0);
  await send.click();
  await expect(page.locator("#current-utterance")).toContainText("今日はどんなことを話そうか");
  expect(sends).toBe(1);
});

test("changing providers blocks the old request and returns the draft without duplicating the history", async ({ page }) => {
  const seen: string[] = [];
  let changed = true;
  await page.route("**/api/dialogue/stream", async (route) => {
    seen.push(route.request().headers()["x-adaptive-expected-provider"] ?? "missing");
    if (!changed) { await route.continue(); return; }
    await route.fulfill({ status: 409, json: { detail: {
      code: "dialogue_provider_changed", message: "対話の接続先が変わりました。もう一度接続して確認してください。",
    } } });
  });
  await page.goto("/");
  const input = page.getByLabel("メッセージ", { exact: true });
  const send = page.getByRole("button", { name: "送信", exact: true });
  const reconnect = page.getByRole("button", { name: "再接続", exact: true });
  const draft = "こんにちは。送る前に接続先を確認したいです。";
  await input.fill(draft);
  await send.click();
  await expect(reconnect).toBeVisible();
  await expect(input).toHaveValue(draft);
  await expect(page.locator("#dialogue-log .is-user")).toHaveCount(0);
  expect(seen).toEqual(["mock"]);
  changed = false;
  await reconnect.click();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  expect(seen).toEqual(["mock"]);
  await send.click();
  await expect(page.locator("#dialogue-log .is-assistant:not(.is-streaming)")).toHaveCount(1);
  await expect(page.locator("#dialogue-log .is-user")).toHaveCount(1);
  expect(seen).toEqual(["mock", "mock"]);
});

test("3D initialization failure still leaves a working text conversation", async ({ page }) => {
  await page.addInitScript(() => {
    HTMLCanvasElement.prototype.getContext = new Proxy(HTMLCanvasElement.prototype.getContext, {
      apply: (method, canvas, args) => args[0] === "webgl2" || args[0] === "webgl" ? null : Reflect.apply(method, canvas, args),
    });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.locator("#fatal-panel")).toContainText("会話はそのまま続けられます");
  await expect(page.locator("#empty-guide")).toBeHidden();
  const send = page.getByRole("button", { name: "送信", exact: true });
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await page.getByLabel("メッセージ", { exact: true }).fill("こんにちは");
  await send.click();
  await expect(page.locator("#current-utterance")).toContainText("今日はどんなことを話そうか");
});

test("losing the connection during a turn never retries an uncertain request", async ({ page }) => {
  let attempts = 0;
  await page.route("**/api/dialogue/stream", (route) => {
    attempts++;
    return attempts === 1 ? route.abort("failed") : route.continue();
  });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  const send = page.getByRole("button", { name: "送信", exact: true });
  await input.fill("架空の送信結果が分からない会話");
  await send.click();
  await expect(page.locator("#dialogue-error")).toContainText("自動では送り直しません");
  await expect(page.locator("#dialogue-log .is-user")).toHaveCount(1);
  await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(0);
  await page.getByRole("button", { name: "再接続", exact: true }).click();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  expect(attempts).toBe(1);
  await input.fill("こんにちは");
  await send.click();
  await expect(page.locator("#current-utterance")).toContainText("今日はどんなことを話そうか");
  expect(attempts).toBe(2);
});

test("trying a voice never replaces the previous reply that replay uses", async ({ page }) => {
  const requested: string[] = [];
  await page.addInitScript(() => {
    const play = HTMLMediaElement.prototype.play;
    const world = globalThis as typeof globalThis & { evaluatedPlays: number };
    world.evaluatedPlays = 0;
    HTMLMediaElement.prototype.play = function () {
      world.evaluatedPlays++;
      this.muted = true;
      return play.call(this);
    };
  });
  await page.route("**/api/speech/health", (route) => route.fulfill({ json: {
    status: "ready", provider: "voicevox", speaker_id: 14, engine_version: null,
    speaker_name: null, style_name: null, credit: null, message: "音声は使用可能です。",
  } }));
  await page.route("**/api/speech/voices", (route) => route.fulfill({ json: {
    defaults: { speaker_id: 14, speed_scale: 0.96, pitch_scale: -0.01, intonation_scale: 0.94 },
    voices: [{ id: 14, name: "冥鳴ひまり", style: "ノーマル", credit: "VOICEVOX:冥鳴ひまり" }],
  } }));
  await page.route("**/api/speech", (route) => {
    requested.push(route.request().postDataJSON().text);
    const wav = Buffer.alloc(14_444);
    wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8);
    wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
    wav.writeUInt32LE(24000, 24); wav.writeUInt32LE(48000, 28);
    wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(14_400, 40);
    return route.fulfill({ contentType: "audio/wav", body: wav });
  });
  await page.goto("/");
  await page.getByLabel("メッセージ", { exact: true }).fill("こんにちは");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "ready");
  const utterance = page.locator("#current-utterance p");
  const committed = await utterance.textContent();
  if (!committed) throw new Error("The normal reply was not displayed");
  expect(committed).toContain("今日はどんなことを話そうか");

  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "音声", exact: true }).click();
  const preview = page.getByRole("button", { name: "声を試す", exact: true });
  await preview.click();
  await expect.poll(() => requested.some((text) => text.includes("忙しかった分"))).toBe(true);
  await expect(preview).toBeEnabled();
  await page.getByRole("button", { name: "設定を閉じる" }).click();
  const initialRequests = requested.length;
  const played = () => page.evaluate(() => (globalThis as typeof globalThis & { evaluatedPlays: number }).evaluatedPlays);
  const initialPlays = await played();
  await page.getByRole("button", { name: "直前の音声をもう一度再生", exact: true }).click();
  await expect.poll(played).toBeGreaterThan(initialPlays);
  await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "ready");
  expect(requested.length).toBe(initialRequests);
  await expect(utterance).toHaveText(committed);
});
