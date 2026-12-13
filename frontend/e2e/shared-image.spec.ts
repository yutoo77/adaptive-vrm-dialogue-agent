import { expect, test, type Page } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  // These tests target the sharing/consent flow, not a user-installed model.
  await page.route("**/models/private/character.vrm", (route) => route.abort());
});

async function fixtureJpeg(page: Page, color: string): Promise<Buffer> {
  const base64 = await page.evaluate((fill) => {
    const canvas = document.createElement("canvas");
    canvas.width = 24;
    canvas.height = 24;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = fill;
    ctx.fillRect(0, 0, 24, 24);
    return canvas.toDataURL("image/jpeg").split(",")[1]!;
  }, color);
  return Buffer.from(base64, "base64");
}

async function chooseImage(page: Page, color: string): Promise<void> {
  await page.locator("#vision-file").setInputFiles({
    name: "synthetic.jpg", mimeType: "image/jpeg", buffer: await fixtureJpeg(page, color),
  });
  await page.locator("[data-reader-manage]").click();
  await expect(page.getByRole("button", { name: "画像を読み取る" })).toBeEnabled();
}

test("mobile source chooser uses the keyboard and reveals only the selected still", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 760 });
  let sends = 0;
  await page.route("**/api/vision/observe", async (route) => {
    sends += 1;
    await route.abort();
  });
  await page.goto("/");
  await page.locator("#vision-open").click();
  const pick = page.getByRole("button", { name: "画像を選ぶ", exact: true });
  await expect(page.getByRole("button", { name: "カメラを使う" })).toBeVisible();
  await expect(page.locator("#vision-current")).toBeHidden();
  await expect(page.locator("#vision-permissions")).toBeHidden();
  await expect(page.locator("[data-camera-device-fields]")).toBeHidden();
  const file = page.waitForEvent("filechooser");
  await pick.press("Enter");
  await (await file).setFiles({ name: "synthetic.jpg", mimeType: "image/jpeg", buffer: await fixtureJpeg(page, "#537684") });
  await expect(page.locator("#shared-reader")).toBeVisible();
  await page.locator("[data-reader-manage]").press("Enter");
  await expect(page.locator("#vision-preview")).toBeVisible();
  await expect(page.locator("#vision-current-source")).toHaveText("選んだ画像");
  expect(sends).toBe(0);
  await page.getByRole("button", { name: "外す" }).press("Enter");
  await expect(page.locator("#vision-current")).toBeHidden();
  await expect(pick).toBeFocused();
});

test("only explicit confirmation sends a still, then only text goes into dialogue", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let visionCalls = 0;
  await page.route("**/api/vision/observe", async (route) => {
    visionCalls += 1;
    expect(route.request().headers()["content-type"]).toBe("image/jpeg");
    expect(route.request().postDataBuffer()?.subarray(0, 2)).toEqual(Buffer.from([0xff, 0xd8]));
    await route.fulfill({ json: { description: "合成の青いカップ", visibility: "visible" } });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "見せる", exact: true }).click();
  await chooseImage(page, "#3671ab");
  expect(visionCalls).toBe(0);
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await expect(page.locator("#vision-status")).toHaveText("合成の青いカップ");
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  expect(visionCalls).toBe(1);
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  const sent = page.waitForRequest("**/api/dialogue/stream");
  await page.getByRole("textbox", { name: "メッセージ" }).fill("この画像について教えて");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  const message = (await sent).postDataJSON();
  expect(message.visual_context).toEqual({
    observation: { description: "合成の青いカップ", visibility: "visible" },
    allow_openai_description: false,
    target_id: expect.stringMatching(/^[a-f0-9-]{36}$/u),
  });
  await expect(page.locator("#dialogue-presentation")).toContainText("合成の青いカップ");
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await page.locator("#vision-open").click();
  await page.getByRole("button", { name: "共有を終了" }).click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "見せる", exact: true })).toBeVisible();
});

test("changing shared target discards the older analysis even if it responds late", async ({ page }) => {
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  let calls = 0;
  await page.route("**/api/vision/observe", async (route) => {
    calls += 1;
    if (calls === 1) {
      await delayed;
      try {
        await route.fulfill({ json: { description: "古い画像", visibility: "visible" } });
      } catch { /* The browser is allowed to abandon the old response entirely. */ }
      return;
    }
    await route.fulfill({ json: { description: "新しい画像", visibility: "visible" } });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "見せる", exact: true }).click();
  await chooseImage(page, "#1357aa");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await expect.poll(() => calls).toBe(1);
  await chooseImage(page, "#aa4455");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await expect(page.locator("#vision-status")).toHaveText("新しい画像");
  release();
  await expect(page.locator("#vision-status")).toHaveText("新しい画像");
  await page.getByRole("button", { name: "共有を終了" }).click();
  await expect(page.locator("#vision-preview")).toBeHidden();
});

test("closing the share dialog abandons a pending observation but allows rechecking the still", async ({ page }) => {
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  let calls = 0;
  await page.route("**/api/vision/observe", async (route) => {
    calls += 1;
    if (calls === 1) {
      await delayed;
      try {
        await route.fulfill({ json: { description: "閉じる前の結果", visibility: "visible" } });
      } catch { /* The stopped response may already have been discarded by the browser. */ }
    } else {
      await route.fulfill({ json: { description: "改めて確認した画像", visibility: "visible" } });
    }
  });
  await page.goto("/");
  const open = page.locator("#vision-open");
  const observe = page.getByRole("button", { name: "画像を読み取る" });
  await open.click();
  await chooseImage(page, "#627258");
  await observe.click();
  await expect.poll(() => calls).toBe(1);
  await page.keyboard.press("Escape");
  await expect(page.locator("#vision-dialog")).toBeHidden();
  release();
  await open.click();
  await expect(page.locator("#vision-status")).toHaveText("画像の確認を中止しました。");
  await expect(page.getByLabel("一緒に見るもの")).toBeHidden();
  await observe.click();
  await expect(page.locator("#vision-status")).toHaveText("改めて確認した画像");
});

test("uncertain detection gives retake advice and does not start an implicit follow-up", async ({ page }) => {
  await page.route("**/api/vision/observe", (route) => route.fulfill({
    json: {
      description: "保留された認識", visibility: "unclear",
      objects: [{ label: "根拠のない候補", color: "青", position: "left" }],
    },
  }));
  await page.goto("/");
  await page.getByRole("button", { name: "見せる", exact: true }).click();
  await chooseImage(page, "#656565");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await expect(page.locator("#vision-status")).toContainText("見せたい部分を大きくして");
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  await expect(page.getByLabel("一緒に見るもの")).toBeHidden();
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  const input = page.getByRole("textbox", { name: "メッセージ" });
  const send = page.getByRole("button", { name: "送信", exact: true });
  async function submit(message: string) {
    const request = page.waitForRequest("**/api/dialogue/stream");
    await input.fill(message);
    await send.click();
    return (await request).postDataJSON();
  }
  const explicit = await submit("この画像について教えて");
  expect(explicit.visual_context.observation).toEqual({
    description: "対象を判別できませんでした。", visibility: "unclear",
  });
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  const followUp = await submit("色は？");
  expect(followUp.visual_context).toBeUndefined();
});

test("reviewed motion feedback changes the active preference and can be disabled", async ({ page }) => {
  const feedback = "もう少し大きく手を振ってくれる方が好き";
  await page.goto("/");
  await page.getByRole("button", { name: "見せる", exact: true }).click();
  await page.locator("#vision-performance > summary").click();
  await page.getByLabel("しぐさを豊かに").check();
  await expect(page.locator("#motion-preference")).toBeHidden();
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-memory").click();
  await page.locator("[data-paper-go=mode]").click();
  const suggestions = page.getByRole("button", { name: "候補から選ぶ", exact: true });
  await suggestions.click();
  await expect(suggestions).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Escape");
  try {
    await page.getByRole("textbox", { name: "メッセージ" }).fill(feedback);
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect(page.locator("#dialogue-presentation")).toContainText(feedback);
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    await page.locator("#memory-review-open").click();
    await expect(page.getByRole("dialog", { name: "このことを覚えておく？" })).toBeVisible();
    await page.getByRole("button", { name: "承認して保存" }).click();
    await expect(page.locator("#memory-candidate-review")).toBeHidden();
    await page.getByRole("button", { name: "見せる", exact: true }).click();
    await expect(page.locator("#motion-preference")).toHaveText("手振り：少し大きめ");
    await page.getByRole("button", { name: "閉じる", exact: true }).click();
    await page.locator("#settings-open").click();
    await page.locator("#settings-tab-memory").click();
    await page.locator("#use-persistent-memory").uncheck();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "見せる", exact: true }).click();
    await expect(page.locator("#motion-preference")).toBeHidden();
  } finally {
    // All browser scenarios share the E2E server's in-memory fixture store.
    const response = await page.request.get("/api/memories");
    expect(response.ok()).toBe(true);
    const snapshot = await response.json() as { items: { id: string; content: string }[] };
    const fixture = snapshot.items.find((item) => item.content === feedback);
    if (fixture) expect((await page.request.delete("/api/memories/" + fixture.id)).ok()).toBe(true);
  }
});

test("chooses one visible object and keeps that target for a short follow-up", async ({ page }) => {
  await page.route("**/api/vision/observe", (route) => route.fulfill({
    json: {
      description: "カップと本が見えます", visibility: "visible",
      objects: [
        { label: "カップ", color: "青", position: "left" },
        { label: "本", color: "黄色", position: "right" },
      ],
    },
  }));
  await page.goto("/");
  await page.getByRole("button", { name: "見せる", exact: true }).click();
  await chooseImage(page, "#20324f");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  await page.getByLabel("一緒に見るもの").selectOption("1");
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  await page.getByRole("textbox", { name: "メッセージ" }).fill("この画像について教えて");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect(page.locator("#dialogue-presentation")).toContainText("画像の右側に、本が見えるよ。");
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  const sent = page.waitForRequest("**/api/dialogue/stream");
  await page.getByRole("textbox", { name: "メッセージ" }).fill("色は？");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  expect((await sent).postDataJSON().visual_context).toMatchObject({ follow_up: true, focus_index: 1 });
  await expect(page.locator("#dialogue-presentation")).toContainText("本は黄色に見えるよ。");
});

test("a unique region replaces previous focus, but ambiguity cannot carry a previous focus or open follow-ups", async ({ page }) => {
  await page.route("**/api/vision/observe", (route) => route.fulfill({
    json: {
      description: "同じ名前のカップが三つあります", visibility: "visible",
      objects: [
        { label: "カップ", color: "青", position: "left" },
        { label: "カップ", color: "白", position: "right" },
        { label: "カップ", color: "青", position: "left" },
      ],
    },
  }));
  await page.goto("/");
  const open = page.locator("#vision-open");
  const close = page.getByRole("button", { name: "閉じる", exact: true });
  const focus = page.getByLabel("一緒に見るもの");
  await open.click();
  await chooseImage(page, "#265372");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  await expect(focus.locator("option")).toHaveText([
    "画像全体", "カップ（左・青）の候補1", "カップ（右・白）", "カップ（左・青）の候補2",
  ]);
  await focus.selectOption("0");
  await close.click();
  const input = page.getByRole("textbox", { name: "メッセージ" });
  const send = page.getByRole("button", { name: "送信", exact: true });
  async function submit(message: string) {
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    const request = page.waitForRequest("**/api/dialogue/stream");
    await input.fill(message);
    await send.click();
    return (await request).postDataJSON().visual_context;
  }
  expect(await submit("右のカップは？")).toBeUndefined();
  const left = await submit("この画像について教えて");
  expect(left).toMatchObject({ focus_index: 0 });
  const right = await submit("この画像の右にあるカップは？");
  expect(right).toMatchObject({ focus_index: 1 });
  expect(right.target_id).not.toBe(left.target_id);
  expect(await submit("色は？")).toMatchObject({ focus_index: 1, follow_up: true, target_id: right.target_id });
  const ambiguous = await submit("画像の左のカップは？");
  expect(ambiguous.focus_index).toBeUndefined();
  expect(ambiguous.target_id).not.toBe(right.target_id);
  await expect(page.locator(".shared-focus")).toHaveCount(0);
  expect(await submit("色は？")).toBeUndefined();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await open.click();
  await expect(focus).toHaveValue("");
});

test("a committed reply for the previous focus cannot reopen visual follow-ups", async ({ page }) => {
  await page.route("**/api/vision/observe", (route) => route.fulfill({
    json: {
      description: "カップと本が見えます", visibility: "visible",
      objects: [
        { label: "カップ", color: "青", position: "left" },
        { label: "本", color: "黄色", position: "right" },
      ],
    },
  }));
  let release!: () => void;
  const releaseReply = new Promise<void>((resolve) => { release = resolve; });
  let committed!: () => void;
  const oldReplyCommitted = new Promise<void>((resolve) => { committed = resolve; });
  await page.route("**/api/dialogue/stream", async (route) => {
    const response = await route.fetch({ maxRetries: 0 });
    expect(response.ok()).toBe(true);
    committed();
    await releaseReply;
    await route.fulfill({ response });
  }, { times: 1 });
  await page.goto("/");
  await page.getByRole("button", { name: "見せる", exact: true }).click();
  await chooseImage(page, "#25385f");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  await page.getByLabel("一緒に見るもの").selectOption("0");
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  const draft = page.getByRole("textbox", { name: "メッセージ" });
  const send = page.getByRole("button", { name: "送信", exact: true });
  const old = page.waitForRequest("**/api/dialogue/stream");
  try {
    await draft.fill("この画像について教えて");
    await send.click();
    await oldReplyCommitted;
    await expect(page.locator(".shared-focus[data-region=left]")).toBeVisible();
    const halt = page.waitForResponse((response) => response.url().endsWith("/active")
      && response.request().method() === "DELETE");
    await page.locator("#vision-open").click();
    await page.getByLabel("一緒に見るもの").selectOption("1");
    expect(await (await halt).json()).toMatchObject({ cancelled: false });
    await page.getByRole("button", { name: "閉じる", exact: true }).click();
    await expect(page.locator(".shared-focus")).toHaveCount(0);
  } finally {
    release();
  }
  await expect(page.locator("#dialogue-presentation")).toContainText("画像の左側に、カップが見えるよ。");
  await expect(page.locator(".shared-focus")).toHaveCount(0);
  const unrelated = page.waitForRequest("**/api/dialogue/stream");
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await draft.fill("色は？");
  await send.click();
  expect((await unrelated).postDataJSON().visual_context).toBeUndefined();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  const current = page.waitForRequest("**/api/dialogue/stream");
  await draft.fill("この画像について教えて");
  await send.click();
  const newContext = (await current).postDataJSON().visual_context;
  expect(newContext.focus_index).toBe(1);
  expect(newContext.target_id).not.toBe((await old).postDataJSON().visual_context.target_id);
  await expect(page.locator(".shared-focus[data-region=right]")).toBeVisible();
  await expect(page.locator("#dialogue-presentation")).toContainText("画像の右側に、本が見えるよ。");
});

test("grounds audible replay in the current image and withdraws it when the focus changes", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/vision/observe", (route) => route.fulfill({
    json: {
      description: "カップと本が見えます", visibility: "visible",
      objects: [
        { label: "カップ", color: "青", position: "left" },
        { label: "本", color: "黄色", position: "right" },
      ],
    },
  }));
  const samples = 8800;
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(16000, 28);
  wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34);
  wav.write("data", 36); wav.writeUInt32LE(samples * 2, 40);
  await page.route("**/api/speech", (route) => route.fulfill({ contentType: "audio/wav", body: wav }));
  await page.route("**/api/dialogue/stream", async (route) => {
    const original = await route.fetch({ maxRetries: 0 });
    // Real Mock reply/commit plus a synthetic, typed stage cue: no model credentials or VOICEVOX.
    const events = (await original.text()).trim().split("\n").map((line) => JSON.parse(line));
    const textEvent = events.findIndex((event) => event.type === "text_delta");
    const text = events.filter((event) => event.type === "text_delta")
      .map((event) => event.delta).join("").match(/^(.*?。)/u)?.[1];
    expect(text).toBeTruthy();
    events.splice(textEvent, 0, {
      type: "stage_cue", segment_index: 0, text,
      direction: { intent: "curiosity", intensity: .45, delivery: "steady", focus: "shared" },
    });
    await route.fulfill({ response: original, body: events.map((event) => JSON.stringify(event)).join("\n") + "\n" });
  });
  await page.goto("/");
  const openVision = page.locator("#vision-open");
  await openVision.click();
  await page.locator("#vision-performance > summary").click();
  await page.getByLabel("しぐさを豊かに").check();
  await chooseImage(page, "#254079");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  const focus = page.getByLabel("一緒に見るもの");
  await focus.selectOption("1");
  const closeVision = page.getByRole("button", { name: "閉じる", exact: true });
  await closeVision.click();
  await page.getByRole("textbox", { name: "メッセージ" }).fill("この画像について教えて");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  const replay = page.getByRole("button", { name: "直前の音声をもう一度再生" });
  const preview = page.locator(".shared-focus");
  await expect(replay).toBeEnabled();
  await expect(preview).toHaveCount(0);
  await replay.click();
  await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "playing");
  await expect(preview).toHaveAttribute("data-region", "right");
  await openVision.click();
  await focus.selectOption("0");
  await closeVision.click();
  await expect(preview).toHaveCount(0);
  await expect(replay).toHaveCount(0);
  await expect(page.locator("#dialogue-presentation")).toContainText("画像の右側に、本が見えるよ。");
});
