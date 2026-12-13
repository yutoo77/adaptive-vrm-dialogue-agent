import { expect, test, type Page } from "@playwright/test";

const JOB = "1".repeat(32);
const FIRST_TURN = "2".repeat(32);
const SECOND_TURN = "3".repeat(32);
const PREFERENCE = "4".repeat(32);
const GOAL = "5".repeat(32);
const MESSAGES = ["相談のときは静かに話を聞いてほしい", "説明よりも、まず私の話を聞いてくれると助かる"] as const;
const API = "**/api/dialogue/sessions/*/experience-reflection";

async function openReview(page: Page): Promise<void> {
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "接し方", exact: true }).click();
  const manual = page.locator("#personalization-manual");
  if (await manual.getAttribute("open") === null) await manual.locator(":scope > summary").click();
  const panel = page.locator("#experience-reflection-panel");
  if (await panel.getAttribute("open") === null) await panel.locator(":scope > summary").click();
}

async function completeTurn(page: Page, message: string): Promise<void> {
  const turn = page.waitForResponse((response) => response.url().endsWith("/api/dialogue/stream"));
  await page.getByRole("textbox", { name: "メッセージ", exact: true }).fill(message);
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await turn;
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
}

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
});

async function fixtureTurnReady(page: Page): Promise<void> {
  // The real Mock dialogue still finalizes the normal turn. Job fixtures let the
  // browser verify timing and states without sending anything to a model.
  let finalizedTurns = 0;
  await page.route("**/api/dialogue/stream", async (route) => {
    const data = route.request().postDataJSON() as { experience_reflection?: boolean };
    const response = await route.fetch();
    const events = (await response.text()).trim().split("\n").map((line) => JSON.parse(line));
    for (const event of events) {
      if (event.type === "complete" && data.experience_reflection) {
        event.response.experience_ready = ++finalizedTurns >= 2;
      }
    }
    await route.fulfill({ response, body: events.map((event) => JSON.stringify(event)).join("\n") + "\n" });
  });
}

function proposal(id: string, content: string) {
  return {
    id, content, operation: "remember", kind: "semantic",
    facet: id === PREFERENCE ? "preference" : "goal", source: "rules", rules: [],
    evidence: MESSAGES.map((quote, index) => ({
      quote, turn_id: index === 0 ? FIRST_TURN : SECOND_TURN, start: 0, end: quote.length,
    })),
    target_id: null, matches: [], decision: "pending", memory_id: null,
  };
}

test("waits for multiple completed turns, then shows separate evidence for edit and reject", async ({ page }) => {
  await fixtureTurnReady(page);
  const submitted: object[] = [];
  const decisions: object[] = [];
  await page.route(API, async (route) => {
    if (route.request().method() === "POST") {
      submitted.push(route.request().postDataJSON());
      await route.fulfill({ json: { job_id: JOB, status: "queued", proposals: [] } });
    } else {
      await route.fulfill({ status: 204 });
    }
  });
  let queries = 0;
  await page.route(API + "/" + JOB, async (route) => {
    if (route.request().method() !== "GET") return route.fulfill({ status: 204 });
    const status = ++queries === 1 ? "running" : "ready";
    await route.fulfill({
      json: {
        job_id: JOB, status, proposals: status === "ready"
          ? [proposal(PREFERENCE, "相談中は静かに聞く"), proposal(GOAL, "会話の目標を振り返る")] : [],
      },
    });
  });
  await page.route(API + "/" + JOB + "/approve", (route) => {
    decisions.push(route.request().postDataJSON());
    return route.fulfill({ json: { memory_id: "7".repeat(32) } });
  });
  await page.route(API + "/" + JOB + "/reject", (route) => {
    decisions.push(route.request().postDataJSON());
    return route.fulfill({ json: { status: "rejected" } });
  });
  await page.goto("/");
  await openReview(page);
  const panel = page.locator("#experience-reflection-panel");
  const start = panel.getByRole("button", { name: "今の会話を振り返る" });
  const external = page.locator("#experience-reflection-external");
  await panel.getByLabel("この会話で使う").check();
  await expect(external).not.toBeChecked();
  await expect(start).toBeDisabled();
  await page.keyboard.press("Escape");
  await completeTurn(page, MESSAGES[0]);
  await openReview(page);
  await expect(start).toBeDisabled();
  await page.keyboard.press("Escape");
  await completeTurn(page, MESSAGES[1]);
  await openReview(page);
  await expect(start).toBeEnabled();
  await start.click();
  await expect(panel.getByText("順番を待っています。")).toBeVisible();
  await expect(panel.getByText("発言を振り返っています。")).toBeVisible();
  await expect(panel.getByText("振り返りが終わりました。")).toBeVisible();
  const forms = panel.locator("form");
  await expect(forms).toHaveCount(2);
  for (const message of MESSAGES) await expect(forms.first()).toContainText(message);
  expect(submitted).toHaveLength(1);
  expect(submitted[0]).toMatchObject({ allow_external: false });
  expect(decisions).toHaveLength(0);
  await expect(forms.first().locator(".memory-prose")).toBeVisible();
  await forms.first().locator(".reflection-edit summary").click();
  await forms.first().getByLabel("まとめた候補を編集").fill("相談中は最後まで静かに聞く");
  await forms.first().getByRole("button", { name: "承認して保存", exact: true }).click();
  await expect(forms).toHaveCount(1);
  await forms.first().getByRole("button", { name: "見送る", exact: true }).click();
  await expect(forms).toHaveCount(0);
  expect(decisions).toEqual([
    { proposal_id: PREFERENCE, edited_content: "相談中は最後まで静かに聞く" },
    { proposal_id: GOAL },
  ]);
  await page.keyboard.press("Escape");
  await expect(page.locator("#current-utterance")).not.toContainText("相談中は最後まで静かに聞く");
});

test("withdrawing optional external consent cancels a queued job", async ({ page }) => {
  await fixtureTurnReady(page);
  const requests: object[] = [];
  let cancelled = false;
  await page.route(API, async (route) => {
    if (route.request().method() === "POST") {
      requests.push(route.request().postDataJSON());
      await route.fulfill({ json: { job_id: JOB, status: "queued", proposals: [] } });
    } else await route.fulfill({ status: 204 });
  });
  await page.route(API + "/" + JOB, async (route) => {
    if (route.request().method() === "DELETE") {
      cancelled = true;
      await route.fulfill({ status: 204 });
    } else await route.fulfill({ json: { job_id: JOB, status: "running", proposals: [] } });
  });
  await page.goto("/");
  await openReview(page);
  const panel = page.locator("#experience-reflection-panel");
  await panel.getByLabel("この会話で使う").check();
  const external = page.locator("#experience-reflection-external");
  await panel.locator("[data-grant=experience-reflection-automatic-external]").click();
  await external.check();
  await page.locator("#settings-back").click();
  await page.keyboard.press("Escape");
  await completeTurn(page, MESSAGES[0]);
  await completeTurn(page, MESSAGES[1]);
  await openReview(page);
  await panel.getByRole("button", { name: "今の会話を振り返る" }).click();
  await expect(panel.getByRole("button", { name: "処理を中止" })).toBeVisible();
  await panel.locator("[data-grant=experience-reflection-automatic-external]").click();
  await external.uncheck();
  await page.locator("#settings-back").click();
  await expect(panel.getByText("振り返りを中止しました。")).toBeVisible();
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({ allow_external: true });
  expect(cancelled).toBe(true);
  await expect(panel.locator("form")).toHaveCount(0);
});

test("local reflection keeps both turns as evidence and applies the approved correction", async ({ page }) => {
  const first = "相談のときは表情を豊かにしてほしい";
  const correction = "やっぱり相談のときは表情を控えめにしてほしい";
  let savedId: string | undefined;
  await page.goto("/");
  await openReview(page);
  const panel = page.locator("#experience-reflection-panel");
  const start = panel.getByRole("button", { name: "今の会話を振り返る" });
  await panel.getByLabel("この会話で使う").check();
  await page.keyboard.press("Escape");
  try {
    await completeTurn(page, first);
    await openReview(page);
    await expect(start).toBeDisabled();
    await page.keyboard.press("Escape");
    await completeTurn(page, correction);
    await openReview(page);
    await expect(start).toBeEnabled();
    await start.click();
    const card = panel.locator("form");
    await expect(card).toHaveCount(1);
    await expect(card).toContainText(first);
    await expect(card).toContainText(correction);
    await expect(card).toContainText("相談：表情 控えめ");
    const before = await page.request.get("/api/adaptation/policies");
    expect((await before.json()).consultation.expression).toBe("normal");
    const approved = page.waitForResponse((response) =>
      response.request().method() === "POST" &&
      /\/experience-reflection\/[a-f0-9]{32}\/approve$/u.test(new URL(response.url()).pathname),
    );
    await card.getByRole("button", { name: "承認して保存", exact: true }).click();
    const response = await approved;
    expect(response.ok()).toBe(true);
    ({ memory_id: savedId } = await response.json() as { memory_id: string });
    await expect(card).toHaveCount(0);
    const after = await page.request.get("/api/adaptation/policies");
    expect((await after.json()).consultation.expression).toBe("less");
  } finally {
    if (savedId) {
      const deleted = await page.request.delete("/api/memories/" + savedId);
      expect(deleted.ok()).toBe(true);
    }
  }
});

test("an approved consultation pace adds a bounded gap between playable sentences", async ({ page }) => {
  await page.addInitScript(() => {
    type Mark = { kind: "play" | "ended"; at: number };
    const marks: Mark[] = [];
    const observations = window as Window & { cadenceMarks?: Mark[]; cadenceFrames?: number[] };
    observations.cadenceMarks = marks;
    observations.cadenceFrames = [];
    const fetchNormally = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const result = await fetchNormally(...args);
      if (result.ok && result.url.endsWith("/api/dialogue/stream")) {
        // Observe the app's browser stream, without buffering the app branch or relying
        // on CDP's response-body cache for an already consumed streaming response.
        void result.clone().text().then((payload) => {
          for (const line of payload.trim().split("\n")) {
            const frame = JSON.parse(line);
            if (frame.type === "turn_pacing") observations.cadenceFrames?.push(frame.gap_ms);
          }
        }).catch(() => {});
      }
      return result;
    };
    const playAudio = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      this.muted = true;
      marks.push({ kind: "play", at: performance.now() });
      this.addEventListener("ended", () => marks.push({ kind: "ended", at: performance.now() }), { once: true });
      return playAudio.call(this);
    };
  });
  await page.route("**/api/speech/health", (route) => route.fulfill({ json: {
    status: "ready", provider: "voicevox", speaker_id: 14, engine_version: null,
    speaker_name: null, style_name: null, credit: null, message: "音声エンジンに接続しました。",
  } }));
  const wav = Buffer.alloc(4844);
  wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(24000, 24); wav.writeUInt32LE(48000, 28);
  wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(4800, 40);
  await page.route("**/api/speech", (route) => route.fulfill({ contentType: "audio/wav", body: wav }));
  let saved: string | undefined;
  try {
    await page.goto("/");
    await openReview(page);
    const panel = page.locator("#experience-reflection-panel");
    await panel.getByLabel("この会話で使う").check();
    await page.keyboard.press("Escape");
    await completeTurn(page, "相談では文と文の間を少し空けて話してほしい。");
    await completeTurn(page, "お話はわかりました。");
    await openReview(page);
    await panel.getByRole("button", { name: "今の会話を振り返る" }).click();
    const card = panel.locator("form").filter({ hasText: "相談：文と文の間を少し空ける" });
    await expect(card).toHaveCount(1);
    const approval = page.waitForResponse((response) =>
      response.request().method() === "POST" && response.url().endsWith("/approve"));
    await card.getByRole("button", { name: "承認して保存", exact: true }).click();
    const response = await approval;
    expect(response.ok()).toBe(true);
    saved = (await response.json() as { memory_id: string }).memory_id;
    // Approval saves the preference; application still needs its own opt-in.
    await page.locator("#settings-back").click();
    await page.locator("#settings-back").click();
    await page.locator("#policy-learning > summary").click();
    const adaptation = page.getByRole("checkbox", { name: "場面に合わせて返答やしぐさを変える", exact: true });
    await expect(adaptation).not.toBeChecked();
    await adaptation.check();
    await page.keyboard.press("Escape");

    await page.evaluate(() => {
      const target = window as Window & { cadenceMarks?: unknown[]; cadenceFrames?: number[] };
      if (target.cadenceMarks) target.cadenceMarks.length = 0;
      if (target.cadenceFrames) target.cadenceFrames.length = 0;
    });
    await completeTurn(page, "相談：ここで一緒に、話の続きを確かめたい。");
    await expect.poll(() => page.evaluate(() => (window as Window & { cadenceFrames?: number[] }).cadenceFrames))
      .toEqual([180]);
    const marks = () => page.evaluate(() =>
      (window as Window & { cadenceMarks?: { kind: string; at: number }[] }).cadenceMarks ?? []);
    await expect.poll(async () => (await marks()).filter((event) => event.kind === "play").length).toBeGreaterThanOrEqual(2);
    const history = await marks();
    const firstEnd = history.find((event) => event.kind === "ended")!;
    const secondStart = history.filter((event) => event.kind === "play")[1]!;
    expect(secondStart.at - firstEnd.at).toBeGreaterThanOrEqual(165);
  } finally {
    if (saved) expect((await page.request.delete("/api/memories/" + saved)).ok()).toBe(true);
  }
});

test("prepares a local background candidate without saving, then clears automatic consent", async ({ page }) => {
  const manualStarts: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/experience-reflection")) {
      manualStarts.push(request.url());
    }
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await openReview(page);
  const panel = page.locator("#experience-reflection-panel");
  await panel.locator("#experience-reflection-enabled").check();
  const auto = panel.locator("#experience-reflection-automatic");
  const assistant = panel.locator("#experience-reflection-assistant");
  await expect(auto).not.toBeChecked();
  await expect(assistant).not.toBeChecked();
  const settingsSaved = page.waitForResponse((response) =>
    response.url().endsWith("/experience-reflection/settings") && response.request().method() === "PUT" &&
    response.request().postDataJSON().automatic === true,
  );
  await auto.check();
  expect((await settingsSaved).ok()).toBe(true);
  await page.keyboard.press("Escape");
  // Use a genuinely long turn: the local reply no longer pads its echo with provider setup advice.
  await completeTurn(page, "普段は表情を控えめにしてほしい。窓の向こうを眺めながら、いろいろなことを一緒に考える時間が私にはちょうどいいんだ。");
  // A truncated caption is available in history but is not evidence of full display.
  const readFull = page.getByRole("button", { name: "全文を読む", exact: true });
  await expect(readFull).toBeVisible();
  for (const greeting of ["こんにちは。このまま話を続けよう。", "こんにちは。今日はここまでにしよう。"]) {
    const shown = page.waitForResponse((response) =>
      response.ok() && response.url().endsWith("/presentation") &&
      response.request().postDataJSON()?.displayed === true,
    );
    await completeTurn(page, greeting);
    await expect(readFull).toBeHidden();
    await shown;
  }
  await openReview(page);
  await expect(panel.locator("#experience-reflection-status")).toContainText("自動：振り返りが終わりました。");
  await expect(panel.locator("form")).toHaveCount(1);
  await expect(panel.locator("form")).toContainText("表情 控えめ");
  await panel.getByText("表示・再生の記録", { exact: true }).click();
  await expect(panel.getByText(/返答：生成 3・全文表示 2/u)).toBeVisible();
  expect(manualStarts).toHaveLength(0);
  const policy = await page.request.get("/api/adaptation/policies");
  expect((await policy.json()).general.expression).toBe("normal");
  await auto.uncheck();
  await expect(panel.locator("form")).toHaveCount(0);
  await expect(panel.locator("#experience-reflection-status")).not.toContainText("自動：");
});
