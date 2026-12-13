import { expect, test, type Page } from "@playwright/test";

const VIEWPORTS = [{ width: 1440, height: 900 }, { width: 390, height: 844 }];
const STYLES = [
  { value: "concise", label: "短め" },
  { value: "balanced", label: "ふつう" },
  { value: "detailed", label: "詳しく" },
  { value: "beginner", label: "やさしく" },
];
const SILENT_WAV = silentWav();

interface SentMessage {
  readonly message: string;
  readonly response_style: string;
}

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.route("**/api/speech/health", route => route.fulfill({ json: {
    status: "ready", provider: "voicevox", speaker_id: 14, engine_version: null,
    speaker_name: null, style_name: null, credit: null, message: "音声エンジンに接続しました。",
  } }));
  // Generated silence exercises the real playback queue, without VOICEVOX or private audio.
  await page.route("**/api/speech", route => route.fulfill({ contentType: "audio/wav", body: SILENT_WAV }));
});

function observeMessages(page: Page): SentMessage[] {
  const messages: SentMessage[] = [];
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/dialogue/stream" && request.method() === "POST") {
      messages.push(request.postDataJSON() as SentMessage);
    }
  });
  return messages;
}

async function openVoiceSettings(page: Page): Promise<void> {
  await page.locator("#settings-open").click();
  const dialog = page.getByRole("dialog", { name: "設定", exact: true });
  const voice = dialog.getByRole("tab", { name: "音声", exact: true });
  if ((await voice.getAttribute("aria-selected")) !== "true") await voice.click();
  await expect(dialog.locator("#response-style-select")).toBeVisible();
}

async function expectReady(page: Page, replyCount: number): Promise<void> {
  await expect(page.locator("#dialogue-log .is-assistant:not(.is-streaming)")).toHaveCount(replyCount);
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "ready");
  await expect(page.getByRole("button", { name: "直前の音声をもう一度再生", exact: true })).toBeEnabled();
}

async function expectComposerLayout(page: Page, originalInputWidth: number): Promise<void> {
  const surface = page.locator(".composer-surface");
  const form = page.locator("#dialogue-form");
  await expect(surface).toHaveCount(1);
  await expect(form.locator("#vision-open")).toHaveCount(1);
  await expect(surface.locator("#dialogue-form")).toHaveCount(1);
  await expect(page.locator("#settings-dialog #response-style-select")).toHaveCount(1);
  await expect(page.locator("#speech-control")).toHaveAttribute("type", "button");
  await expect(form).toBeInViewport();
  await expect(page.locator("#dialogue-submit")).toBeHidden(); // No empty send action next to the microphone.
  for (const selector of ["#vision-open", "#voice-input-control"]) {
    const control = page.locator(selector);
    await expect(control).toBeVisible();
    await expect(control).toBeInViewport();
    const bounds = await control.boundingBox();
    expect(bounds, selector).not.toBeNull();
    expect(bounds!.width, `${selector} touch width`).toBeGreaterThanOrEqual(44);
    expect(bounds!.height, `${selector} touch height`).toBeGreaterThanOrEqual(44);
  }
  const inputBox = await page.locator("#dialogue-input").boundingBox();
  expect(inputBox).not.toBeNull();
  expect(inputBox!.width).toBeGreaterThanOrEqual(140);
  expect(inputBox!.width).toBeCloseTo(originalInputWidth, 1);
  expect(inputBox!.height).toBeGreaterThanOrEqual(44);
  const before = await form.boundingBox();
  await page.locator("#dialogue-input").fill("一言だけ");
  await expect(page.getByRole("button", { name: "送信", exact: true })).toBeInViewport();
  await expect(page.getByRole("button", { name: "音声で入力", exact: true })).toBeInViewport();
  expect(await form.boundingBox()).toEqual(before);
  await page.locator("#dialogue-input").fill("");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

for (const viewport of VIEWPORTS) {
  test(`the integrated composer preserves all four styles, request values and touch targets at ${viewport.width}px`, async ({ page }) => {
    const messages = observeMessages(page);
    await page.setViewportSize(viewport);
    // This assertion suite waits for the actual editor, not optional assets' load event.
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const style = page.locator("#response-style-select");
    const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
    await expect(input).toBeEnabled();
    await expect(style).toHaveValue("balanced");
    expect(await style.locator("option").evaluateAll(options => options.map(option => ({
      value: (option as HTMLOptionElement).value,
      label: option.textContent,
    })))).toEqual(STYLES);
    // Compare the same writing mode, not the folded one-pixel focus target.
    await page.locator("#keyboard-toggle").click();
    await expect(input).toBeFocused();
    const initialInputBox = await input.boundingBox();
    expect(initialInputBox).not.toBeNull();
    const sentBefore = messages.length;

    await input.fill("まだ送らない下書き");
    await openVoiceSettings(page);
    await style.focus();
    await style.press("Home");
    await expect(style).toHaveValue("concise");
    await style.press("ArrowDown");
    await expect(style).toHaveValue("balanced");
    // The phone sheet hides the composer until dismissed. Check both the
    // underlying draft while inert and its accessible value back in the room.
    await expect(page.locator("#dialogue-input")).toHaveValue("まだ送らない下書き");
    expect(messages).toHaveLength(sentBefore);

    await page.keyboard.press("Escape");
    await expect(input).toHaveValue("まだ送らない下書き");

    for (const [index, option] of STYLES.entries()) {
      await openVoiceSettings(page);
      await style.selectOption(option.value);
      await page.keyboard.press("Escape");
      await expect(style.locator("option:checked")).toHaveText(option.label);
      expect(messages).toHaveLength(sentBefore + index);
      const message = `こんにちは、${option.label}で話そう`;
      await input.fill(message);
      await page.getByRole("button", { name: "送信", exact: true }).click();
      await expectReady(page, index + 1);
      expect(messages).toHaveLength(sentBefore + index + 1);
      expect(messages.at(-1)).toMatchObject({ message, response_style: option.value });
    }
    await expectComposerLayout(page, initialInputBox!.width);
  });
}

test("generation locks the style but offers distinct text and audio stops, then recovers", async ({ page }) => {
  const heldMessage = "この返答は途中で止める";
  let release = () => {};
  const gate = new Promise<void>(resolve => { release = resolve; });
  let requestHeld = false;
  await page.route("**/api/dialogue/stream", async route => {
    if ((route.request().postDataJSON() as SentMessage).message !== heldMessage) {
      await route.continue();
      return;
    }
    requestHeld = true;
    await gate;
    await route.abort("aborted").catch(() => undefined);
  });
  await page.route("**/api/dialogue/sessions/*/active", route => route.fulfill({ json: {
    session_id: new URL(route.request().url()).pathname.split("/").at(-2), cancelled: true,
  } }));
  await page.goto("/");
  const style = page.locator("#response-style-select");
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await expect(input).toBeEnabled();
  await openVoiceSettings(page);
  await style.selectOption("detailed");
  await page.keyboard.press("Escape");
  try {
    await input.fill(heldMessage);
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect.poll(() => requestHeld).toBe(true);
    await expect(style).toBeDisabled();
    await expect(style).toHaveValue("detailed");
    await expect(input).toBeDisabled();
    await expect(page.getByRole("button", { name: "現在の音声処理を停止", exact: true })).toBeEnabled();
    const stop = page.getByRole("button", { name: "応答を停止", exact: true });
    await expect(stop).toBeEnabled();
    await stop.click();
    release();
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    await expect(style).toBeEnabled();
    await expect(input).toBeEnabled();
    await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(0);
    await expect(page.locator("#toast")).toContainText("応答を停止しました");
    await openVoiceSettings(page);
    await style.selectOption("concise");
    await page.keyboard.press("Escape");
    await input.fill("こんにちは");
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expectReady(page, 1);
  } finally {
    release();
  }
});

for (const viewport of VIEWPORTS) {
  test(`settings preserve the draft and style, and replay or stop never sends it at ${viewport.width}px`, async ({ page }) => {
    // Multiple native playback cycles need a larger total budget; individual waits stay unchanged.
    test.setTimeout(90_000);
    await page.route("**/api/speech", route => route.fulfill({ contentType: "audio/wav", body: silentWav(2000) }));
    const messages = observeMessages(page);
    await page.setViewportSize(viewport);
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
    const style = page.locator("#response-style-select");
    await expect(input).toBeEnabled();
    await input.fill("こんにちは");
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expectReady(page, 1);
    const sentBeforeReplay = messages.length;
    const draft = "この下書きは再生操作では送らない";
    await input.fill(draft);
    await openVoiceSettings(page);
    await style.selectOption("beginner");
    await page.keyboard.press("Escape");

    const settings = page.getByRole("button", { name: "設定", exact: true });
    await settings.click();
    await expect(page.getByRole("dialog", { name: "設定", exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(settings).toBeFocused();
    await expect(input).toHaveValue(draft);
    await expect(style).toHaveValue("beginner");

    await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(1);

    const replay = page.getByRole("button", { name: "直前の音声をもう一度再生", exact: true });
    await expect(replay).toBeEnabled();
    await replay.click();
    await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "playing");
    const stopSpeech = page.getByRole("button", { name: "現在の音声処理を停止", exact: true });
    await expect(stopSpeech).toBeEnabled();
    await stopSpeech.click();
    await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "stopped");
    await expect(replay).toBeEnabled();
    await expect(input).toHaveValue(draft);
    await expect(style).toHaveValue("beginner");
    expect(messages).toHaveLength(sentBeforeReplay);
    await replay.click();
    await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "playing");
    await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "ready");
    await expect(input).toHaveValue(draft);
    await expect(style).toHaveValue("beginner");
    expect(messages).toHaveLength(sentBeforeReplay);
    // Only replay needs the longer observation window; the next turn keeps normal playback short.
    await page.route("**/api/speech", route => route.fulfill({ contentType: "audio/wav", body: SILENT_WAV }));
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expectReady(page, 2);
    expect(messages).toHaveLength(sentBeforeReplay + 1);
    expect(messages.at(-1)).toMatchObject({ message: draft, response_style: "beginner" });
  });
}

for (const cancel of [false, true]) {
  test(`real FastAPI pending turn: ${cancel ? "cancel reply" : "stop sound only"} from voice settings`, async ({ page }) => {
    const message = cancel ? "覚えて：山旅のしおりは海色〔保留〕" : "こんにちは〔保留〕";
    const deleted: string[] = [];
    page.on("request", request => {
      if (request.method() === "DELETE" && request.url().endsWith("/active")) deleted.push(request.url());
    });
    await page.setViewportSize(cancel ? VIEWPORTS[1]! : VIEWPORTS[0]!);
    await page.route("**/api/speech", route => route.fulfill({ contentType: "audio/wav", body: silentWav(20_000) }));
    await page.addInitScript(() => {
      const play = HTMLMediaElement.prototype.play;
      HTMLMediaElement.prototype.play = function () {
        for (const event of ["playing", "pause"]) this.addEventListener(event, () => {
          document.documentElement.dataset["nativeAudio"] = event;
        }, { once: true });
        return play.call(this);
      };
    });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const memories = async () => (await page.request.get("/api/memories")).json();
    const before = await memories();
    const input = page.locator("#dialogue-input");
    await input.fill(message);
    await input.press("Enter");
    await expect(page.locator("html")).toHaveAttribute("data-native-audio", "playing");
    await openVoiceSettings(page);
    await page.locator("#voice-tools summary").click();
    const panel = page.locator("#settings-dialog");
    const voice = panel.locator("[data-panel-stop=speech]");
    const reply = panel.locator("[data-panel-stop=reply]");
    await expect(voice).toBeInViewport();
    await expect(reply).toBeInViewport();
    const release = async () => (await page.request.post("/api/e2e/release")).json();
    if (cancel) {
      const result = page.waitForResponse(r => r.request().method() === "DELETE" && r.url().endsWith("/active"));
      await reply.click();
      expect(await (await result).json()).toMatchObject({ cancelled: true });
      await expect(page.locator("html")).toHaveAttribute("data-native-audio", "pause");
      expect(await release()).toBe(false);
      expect(deleted).toHaveLength(1);
    } else {
      await voice.click();
      await expect(page.locator("html")).toHaveAttribute("data-native-audio", "pause");
      await expect(reply).toBeEnabled();
      expect(await release()).toBe(true);
      expect(deleted).toEqual([]);
    }
    await expect(reply).toBeHidden();
    await expect(voice).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(input).toBeEnabled();
    await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(cancel ? 0 : 1);
    await expect(page.locator("html")).toHaveAttribute("data-native-audio", "pause");
    expect(await memories()).toEqual(before);
    // An uncommitted turn must not surface in the next real provider context.
    await input.fill("さっきの話は？");
    await input.press("Enter");
    const answer = page.locator("#dialogue-log .is-assistant:not(.is-streaming)").last();
    await expect(answer).toContainText(cancel ? "まだ前の話題はない" : message);
  });
}

test("stopping audio during generation keeps the reply and does not resume sound on commit", async ({ page }) => {
  // Delay only the real Mock stream's commit; keep production text handling, native playback and stop paths.
  await page.addInitScript(() => {
    const fetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const response = await fetch(input, init);
      if (!String(input).endsWith("/api/dialogue/stream") || !response.ok) return response;
      const lines = (await response.text()).trimEnd().split("\n");
      const last = lines.pop()!;
      const encoder = new TextEncoder();
      return new Response(new ReadableStream<Uint8Array>({ start(controller) {
        controller.enqueue(encoder.encode(lines.join("\n") + "\n"));
        window.addEventListener("daylight:commit-reply", () => {
          controller.enqueue(encoder.encode(last + "\n")); controller.close();
        }, { once: true });
      } }), { headers: response.headers });
    };
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      this.addEventListener("playing", () => {
        document.documentElement.dataset["testRoomAudio"] = "playing";
      }, { once: true });
      this.addEventListener("pause", () => {
        document.documentElement.dataset["testRoomAudio"] = "paused";
      }, { once: true });
      return play.call(this);
    };
  });
  const cancellations: string[] = [];
  page.on("request", request => {
    if (request.method() === "DELETE" && request.url().endsWith("/active")) cancellations.push(request.url());
  });
  await page.route("**/api/speech", route => route.fulfill({ contentType: "audio/wav", body: silentWav(10_000) }));
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.locator("#dialogue-input").fill("こんにちは");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("data-test-room-audio", "playing");
  const generationStop = page.getByRole("button", { name: "応答を停止", exact: true });
  await expect(generationStop).toBeEnabled();
  await page.getByRole("button", { name: "現在の音声処理を停止", exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("data-test-room-audio", "paused");
  await expect(generationStop).toBeEnabled();
  await page.evaluate(() => window.dispatchEvent(new Event("daylight:commit-reply")));
  await expect(page.locator("#dialogue-log .is-assistant:not(.is-streaming)")).toHaveCount(1);
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await expect(page.getByRole("button", { name: "直前の音声をもう一度再生", exact: true })).toBeEnabled();
  await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "stopped");
  await expect(page.locator("html")).toHaveAttribute("data-test-room-audio", "paused");
  expect(cancellations).toEqual([]);
});

test("a server-cancelled streamed turn stops native audio, removes replay and offers a draft", async ({ page }) => {
  const draft = "前の決定を教えて";
  await page.addInitScript((cancelledDraft) => {
    const fetch = window.fetch.bind(window);
    let cancelledFixtureServed = false;
    window.fetch = (input, init) => {
      if (cancelledFixtureServed || !String(input).endsWith("/api/dialogue/stream")
        || JSON.parse(String(init?.body ?? "{}")).message !== cancelledDraft) return fetch(input, init);
      cancelledFixtureServed = true;
      const encoder = new TextEncoder();
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          const send = (event: object) => controller.enqueue(encoder.encode(JSON.stringify(event) + "\n"));
          send({ type: "start", request_id: "cancel-fixture", provider: "mock", model: "mock-v1" });
          send({ type: "text_delta", delta: "一文目を読み上げます。二文目は取り消します。", elapsed_ms: 1 });
          window.addEventListener("daylight:dependency-cancelled", () => {
            send({ type: "error", error: {
              code: "dialogue_cancelled", message: "応答生成を停止しました。", request_id: "cancel-fixture",
            } });
            controller.close();
          }, { once: true });
        },
      }), { headers: { "Content-Type": "application/x-ndjson" } }));
    };
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      this.addEventListener("playing", () => {
        const data = document.documentElement.dataset;
        data["testRoomAudio"] = "playing";
        data["testRoomPlayCount"] = String(Number(data["testRoomPlayCount"] ?? "0") + 1);
      }, { once: true });
      this.addEventListener("pause", () => {
        document.documentElement.dataset["testRoomAudio"] = "paused";
      }, { once: true });
      return play.call(this);
    };
  }, draft);
  const speechRequests: string[] = [];
  const dialogueRequests = observeMessages(page);
  await page.route("**/api/speech", route => {
    speechRequests.push(route.request().url());
    return route.fulfill({ contentType: "audio/wav", body: silentWav(10_000) });
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const input = page.locator("#dialogue-input");
  await expect(input).toBeEnabled();
  await input.fill(draft);
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("data-test-room-audio", "playing");
  await expect.poll(() => speechRequests.length).toBe(2);
  await expect(page.locator("#dialogue-log .is-assistant.is-streaming")).toHaveCount(1);
  await page.evaluate(() => window.dispatchEvent(new Event("daylight:dependency-cancelled")));
  await expect(page.locator("html")).toHaveAttribute("data-test-room-audio", "paused");
  await expect(page.locator("html")).toHaveAttribute("data-test-room-play-count", "1");
  await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "stopped");
  await expect(page.getByRole("button", { name: "直前の音声をもう一度再生", exact: true })).toHaveCount(0);
  await expect(page.locator("#dialogue-log .is-assistant, #dialogue-log .is-user")).toHaveCount(0);
  await expect(input).toHaveValue(draft);
  expect(dialogueRequests).toEqual([]); // The synthetic turn never reached FastAPI.

  await page.route("**/api/speech", route => route.fulfill({ contentType: "audio/wav", body: SILENT_WAV }));
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expectReady(page, 1);
  expect(dialogueRequests.map(({ message }) => message)).toEqual([draft]);
});

function silentWav(durationMs = 320): Buffer {
  const samples = Math.round(8000 * durationMs / 1000);
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0); wav.writeUInt32LE(36 + samples * 2, 4); wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(16000, 28);
  wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34);
  wav.write("data", 36); wav.writeUInt32LE(samples * 2, 40);
  return wav;
}
