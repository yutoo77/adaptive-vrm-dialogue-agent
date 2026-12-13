import { expect, test, type Page, type Route } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.addInitScript(() => {
    let activeTracks = 0;
    let permissionRequests = 0;
    const recorders: FakeRecorder[] = [];
    const update = () => {
      document.documentElement.dataset["testActiveTracks"] = String(activeTracks);
      document.documentElement.dataset["testPermissions"] = String(permissionRequests);
    };
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", { configurable: true, value: async () => {
      permissionRequests++; activeTracks++; update();
      let stopped = false;
      return { getTracks: () => [{ stop: () => { if (!stopped) { activeTracks--; stopped = true; update(); } } }] };
    } });
    class FakeRecorder {
      state = "inactive";
      ondataavailable: ((event: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      onerror: (() => void) | null = null;
      queued: (() => void) | null = null;
      constructor() { recorders.push(this); }
      start() {
        this.state = "recording";
        const data = this.ondataavailable; const stop = this.onstop; const error = this.onerror;
        this.queued = () => { data?.({ data: new Blob(["OBSOLETE"]) }); stop?.(); error?.(); };
      }
      stop() {
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob(["CURRENT"], { type: "audio/webm" }) });
        this.onstop?.();
      }
    }
    Object.defineProperty(window, "MediaRecorder", { configurable: true, value: FakeRecorder });
    document.addEventListener("test:old-recorder", () => recorders[0]?.queued?.());
  });
  await page.goto("/");
  await expect(page.getByRole("button", { name: "音声で入力", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "音声", exact: true }).click();
  if (!await page.locator("#voice-auto-stop").isVisible()) await page.locator("#voice-tools > summary").click();
  await page.locator("#voice-auto-stop").uncheck();
  await page.getByRole("button", { name: "設定を閉じる", exact: true }).click();
});

async function holdTranscript(page: Page) {
  let held: Route | undefined;
  await page.route("**/api/transcription", route => { held = route; });
  return async (text: string) => {
    await expect.poll(() => !!held).toBe(true);
    await held!.fulfill({ json: { text, language: "ja", language_probability: 1,
      audio_duration_seconds: 1, request_id: "fake-delayed", latency_ms: 10 } });
  };
}

// Synthetic visibility transitions exercise the same browser listener as changing tabs.
async function setHidden(page: Page, hidden: boolean) {
  await page.evaluate((value) => {
    Object.defineProperty(document, "hidden", { configurable: true, value });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
}

async function record(page: Page) {
  const microphone = page.locator("#voice-input-control");
  await microphone.click();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "1");
  await microphone.click();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "0");
}

test(`over-limit dialogue dictation is retained in full, blocks sending, and can be edited`, async ({ page }) => {
  const complete = await holdTranscript(page);
  const input = page.locator("#dialogue-input");
  const send = page.locator("#dialogue-submit");
  const max = 1000;
  let sends = 0;
  page.on("request", request => {
    if (request.url().endsWith("/api/dialogue/stream")) sends++;
  });
  await input.fill("文".repeat(max));
  await record(page); await complete("追記🌙");
  await expect(input).toHaveValue("文".repeat(max) + "\n追記🌙");
  await expect(input).toBeEnabled();
  await expect(input).toHaveJSProperty("validationMessage", `${max}文字以内に短くしてから送信してください。`);
  await send.click();
  expect(sends).toBe(0);
  await expect(input).toHaveValue("文".repeat(max) + "\n追記🌙");
  await input.fill("短く直した文");
  await expect(input).toHaveJSProperty("validationMessage", "");
  await send.click();
  await expect.poll(() => sends).toBe(1);
  await expect(input).toHaveValue("");
});

test("dialogue dictation preserves processing-time edits, focus and selection without auto-send", async ({ page }) => {
  const complete = await holdTranscript(page);
  const input = page.locator("#dialogue-input");
  let sends = 0;
  page.on("request", request => { if (request.url().endsWith("/api/dialogue/stream")) sends++; });
  await input.fill("録音前");
  await record(page);
  await input.fill("待っている間に修正");
  await expect(page.locator("#dialogue-submit")).toBeDisabled();
  await input.press("Enter");
  expect(sends).toBe(0);
  await expect(input).toHaveValue("待っている間に修正");
  await input.evaluate((element: HTMLTextAreaElement) => element.setSelectionRange(2, 4, "backward"));
  await complete("声の追記");
  await expect(input).toHaveValue("待っている間に修正\n声の追記");
  await expect(input).toBeFocused();
  await expect(input).toHaveJSProperty("selectionStart", 2);
  await expect(input).toHaveJSProperty("selectionEnd", 4);
  await expect(input).toHaveJSProperty("selectionDirection", "backward");
  expect(sends).toBe(0);
});

for (const backgrounded of [false, true]) {
  test(`IME-pending dictation ${backgrounded ? "is discarded when the page is hidden" : "waits for composition and final input"}`, async ({ page }) => {
    const complete = await holdTranscript(page);
    const input = page.locator("#dialogue-input");
    await record(page);
    await input.fill("みかくてい");
    await input.dispatchEvent("compositionstart", { data: "みかくてい" });
    await complete("声の追記");
    await expect(page.locator("#voice-input-status")).toHaveAttribute("data-voice-input-state", "ready");
    await expect(input).toHaveValue("みかくてい");
    await expect(input).toHaveJSProperty("validationMessage", "文字入力を確定してから送信してください。");
    if (backgrounded) { await setHidden(page, true); await setHidden(page, false); }
    await input.evaluate((element: HTMLTextAreaElement) => {
      element.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true, data: "未確定" }));
      element.value = "未確定";
      element.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertCompositionText" }));
    });
    await expect(input).toHaveValue(backgrounded ? "未確定" : "未確定\n声の追記");
    await expect(input).toHaveJSProperty("validationMessage", "");
  });
}

test("the notebook can stop the microphone and cancel recognition without losing a draft", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const complete = await holdTranscript(page);
  const draft = page.locator("#dialogue-input");
  await draft.fill("先に打った文");
  await page.locator("#voice-input-control").click();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "1");
  await page.locator("#room-bookmark").click();
  const panel = page.locator("#settings-dialog");
  const upload = page.waitForRequest("**/api/transcription");
  const stop = panel.locator("[data-panel-stop=recording]");
  await stop.click();
  await upload;
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "0");
  await stop.dispatchEvent("click");
  await panel.locator("[data-panel-stop=dictation]").click();
  await complete("採用しない音声");
  await page.keyboard.press("Escape");
  await expect(page.locator("#voice-input-control")).toHaveAttribute("data-action", "start");
  await expect(draft).toHaveValue("先に打った文");
});

test("history can stop recording then cancel transcription without starting a new recording", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const complete = await holdTranscript(page);
  const input = page.locator("#dialogue-input");
  const stop = page.locator("[data-history-stop=recording]");
  const cancel = page.locator("[data-history-stop=dictation]");
  await input.fill("録音前の下書き");
  await page.locator("#voice-input-control").click();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "1");
  await page.locator("#history-open").click();
  await expect(cancel).toBeHidden();
  const upload = page.waitForRequest("**/api/transcription");
  await stop.click();
  await upload;
  await expect(stop).toBeHidden();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "0");
  await stop.dispatchEvent("click"); // A delayed recording stop must not cancel processing.
  await expect(page.locator("#voice-input-status")).toHaveAttribute("data-voice-input-state", "processing");
  await cancel.click();
  await expect(cancel).toBeHidden();
  await expect(page.locator("#dialogue-log")).toBeFocused();
  await cancel.dispatchEvent("click");
  await complete("取り消した文字起こし");
  await page.locator("#history-close").click();
  await expect(page.locator("#voice-input-control")).toHaveAttribute("data-action", "start");
  await expect(page.locator("html")).toHaveAttribute("data-test-permissions", "1");
  await expect(input).toHaveValue("録音前の下書き");
});

test("a late transcription cancelled when the page is hidden cannot overwrite the draft", async ({ page }) => {
  const complete = await holdTranscript(page);
  await page.locator("#dialogue-input").fill("対話を残す");
  await record(page);
  await expect(page.locator("#voice-input-status")).toHaveAttribute("data-voice-input-state", "processing");
  await setHidden(page, true);
  await setHidden(page, false);
  await complete("取消済みの声");
  await expect(page.locator("#dialogue-input")).toHaveValue("対話を残す");
});

test("background cancellation and immediate re-record ignore obsolete media events and never auto-send", async ({ page }) => {
  const uploads: string[] = [];
  let dialogueRequests = 0;
  await page.route("**/api/transcription", async route => {
    uploads.push(route.request().postDataBuffer()?.toString() ?? "");
    await route.fulfill({ json: { text: "新しい録音だけ", language: "ja", language_probability: 1,
      audio_duration_seconds: 1, request_id: "fake-asr", latency_ms: 10 } });
  });
  page.on("request", request => { if (request.url().endsWith("/api/dialogue/stream")) dialogueRequests++; });
  await page.locator("#dialogue-input").fill("対話の下書き");
  await page.getByRole("button", { name: "音声で入力", exact: true }).click();
  await expect(page.getByRole("button", { name: "録音を停止して認識", exact: true })).toBeVisible();
  await setHidden(page, true);
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "0");
  await setHidden(page, false);
  await expect(page.locator("#dialogue-input")).toHaveValue("対話の下書き");
  await page.getByRole("button", { name: "音声で入力", exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "1");
  await page.evaluate(() => document.dispatchEvent(new Event("test:old-recorder")));
  await expect(page.getByRole("button", { name: "録音を停止して認識", exact: true })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "1");
  await page.getByRole("button", { name: "録音を停止して認識", exact: true }).click();
  await expect(page.locator("#dialogue-input")).toHaveValue("対話の下書き\n新しい録音だけ");
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "0");
  expect(uploads).toHaveLength(1);
  expect(uploads[0]).toContain("CURRENT"); expect(uploads[0]).not.toContain("OBSOLETE");
  expect(dialogueRequests).toBe(0);
});

test("repeatedly hiding while recording releases every track without sending", async ({ page }) => {
  let uploads = 0;
  page.on("request", request => { if (request.url().endsWith("/api/transcription")) uploads++; });
  await page.locator("#dialogue-input").fill("対話は残す");
  for (let turn = 0; turn < 10; turn++) {
    await page.getByRole("button", { name: "音声で入力", exact: true }).click();
    await expect(page.getByRole("button", { name: "録音を停止して認識", exact: true })).toBeVisible();
    await setHidden(page, true);
    await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "0");
    await setHidden(page, false);
  }
  await expect(page.locator("html")).toHaveAttribute("data-test-permissions", "10");
  await expect(page.locator("#dialogue-input")).toHaveValue("対話は残す");
  expect(uploads).toBe(0);
});

test(`busy recognizer preserves dialogue draft and recovers only on explicit re-record`, async ({ page }) => {
  let uploads = 0;
  await page.route("**/api/transcription", async route => {
    uploads++;
    if (uploads === 1) await route.fulfill({ status: 429, json: { detail: {
      code: "transcription_busy", message: "前の音声をまだ処理しています。", request_id: "fake-busy",
    } } });
    else await route.fulfill({ json: { text: "もう一度話した文", language: "ja", language_probability: 1,
      audio_duration_seconds: 1, request_id: "fake-retry", latency_ms: 10 } });
  });
  const input = page.locator("#dialogue-input");
  const microphone = page.locator("#voice-input-control");
  const status = page.locator("#voice-input-status-summary");
  await input.fill("消さない下書き");
  await microphone.click();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "1");
  await microphone.click();
  await expect(status).toContainText("前の音声を処理中");
  await expect(input).toHaveValue("消さない下書き");
  await expect(input).toBeEnabled();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "0");
  expect(uploads).toBe(1);
  await expect(page.locator("html")).toHaveAttribute("data-test-permissions", "1");
  await microphone.click();
  await expect(page.locator("html")).toHaveAttribute("data-test-active-tracks", "1");
  await microphone.click();
  await expect(input).toHaveValue("消さない下書き\nもう一度話した文");
  expect(uploads).toBe(2);
  await expect(status).not.toContainText("前の音声を処理中");
});
