import { expect, test } from "@playwright/test";

test("a related suggestion does not speak through a modal and fills only a draft", async ({ page }) => {
  const saved = await page.request.post("/api/memories", { data: {
    content: "灯籠模型の照明を詰めるのが次の工程。",
    kind: "semantic", facet: "project", timeline: { horizon: "ongoing", topic: "灯籠模型" },
  } });
  expect(saved.ok()).toBe(true);
  const item = (await saved.json()).item as { id: string };
  let sends = 0;
  let claimRequests = 0;
  let initiativeSpeech = 0;
  let releaseClaim: () => void = () => {};
  const holdClaim = new Promise<void>((resolve) => { releaseClaim = resolve; });
  await page.route("**/api/proactive/claim", async (route) => {
    claimRequests++;
    await holdClaim;
    await route.fulfill({ json: {
      text: "これはテスト用の控えめな音声提案です。", delivery_token: route.request().postDataJSON().offer,
    } }).catch(() => {});
  });
  await page.route("**/api/speech/health", (route) => route.fulfill({ json: {
    status: "ready", provider: "voicevox", speaker_id: 14, engine_version: null,
    speaker_name: null, style_name: null, credit: null, message: "音声エンジンに接続しました。",
  } }));
  await page.route("**/api/speech", (route) => {
    if (route.request().postDataJSON().text.includes("テスト用の控えめな音声提案")) initiativeSpeech++;
    const wav = Buffer.alloc(4844);
    wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8);
    wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
    wav.writeUInt32LE(24000, 24); wav.writeUInt32LE(48000, 28);
    wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(4800, 40);
    return route.fulfill({ contentType: "audio/wav", body: wav });
  });
  page.on("request", (request) => { if (request.url().endsWith("/api/dialogue/stream")) sends++; });
  await page.route("**/models/private/character.vrm", (route) => route.abort());
  try {
    await page.goto("/");
    const initiative = page.getByLabel("会話の区切りに前の話題を提案する");
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await page.getByRole("tab", { name: "記憶", exact: true }).click();
    await page.locator("summary").filter({ hasText: "対話の補助" }).click();
    await expect(initiative).not.toBeChecked();
    await initiative.check();
    const voice = page.getByLabel("提案を声でも伝える");
    await expect(voice).not.toBeChecked();
    await voice.check();
    const times = await page.evaluate(() => {
      const now = new Date();
      const opposite = (now.getHours() * 60 + now.getMinutes() + 720) % 1440;
      const format = (minutes: number) => [Math.floor(minutes / 60), minutes % 60]
        .map((part) => String(part).padStart(2, "0")).join(":");
      return [format(opposite), format((opposite + 10) % 1440)];
    });
    await page.locator("#living-quiet-start").fill(times[0]!);
    await page.locator("#living-quiet-end").fill(times[1]!);
    await page.keyboard.press("Escape");
    const input = page.getByRole("textbox", { name: "メッセージ" });
    const send = page.getByRole("button", { name: "送信", exact: true });
    await input.fill("灯籠模型の照明について話したい。");
    await send.click();
    await expect(send).toBeVisible();
    await expect(page.locator("#living-offer")).toBeHidden();
    await input.fill("灯籠模型の照明は一区切りだね。");
    await send.click();
    const offer = page.getByRole("button", { name: "「灯籠模型」の続きを話す" });
    await expect(offer).toBeVisible();
    await expect.poll(() => claimRequests).toBe(1);
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await expect(page.locator("#settings-dialog")).toBeVisible();
    releaseClaim();
    await page.keyboard.press("Escape");
    await offer.click();
    await expect(input).toHaveValue(/灯籠模型/u);
    expect(sends).toBe(2);
    expect(initiativeSpeech).toBe(0);
    await expect(page.locator("#living-offer")).toBeHidden();
  } finally {
    releaseClaim();
    expect((await page.request.delete("/api/memories/" + item.id)).ok()).toBe(true);
  }
});

for (const outcome of ["approved", "stale", "typing"] as const) {
test(`AI proposal delivery (${outcome}) gates the generated voice line before playback`, async ({ page }) => {
  const saved = await page.request.post("/api/memories", { data: {
    content: "星図の色を選ぶ。",
    facet: "project", timeline: { horizon: "ongoing", topic: "星図" },
  } });
  expect(saved.ok()).toBe(true);
  const memory = (await saved.json()).item as { id: string; revision: number };
  const pending = "a".repeat(32), speechOffer = "b".repeat(32);
  const initiativeVoice = "よかったら、星図の次の一歩を一緒に考えようか？";
  let planning = 0, synthesis = 0, delivery = 0;
  let releaseSynthesis = () => {};
  const heldSynthesis = new Promise<void>((resolve) => { releaseSynthesis = resolve; });
  await page.route("**/models/private/character.vrm", (route) => route.abort());
  await page.addInitScript(() => {
    const play = HTMLMediaElement.prototype.play;
    const counters = globalThis as typeof globalThis & { initiativePlaybackCount: number };
    counters.initiativePlaybackCount = 0;
    HTMLMediaElement.prototype.play = function () {
      counters.initiativePlaybackCount++;
      this.muted = true;
      return play.call(this);
    };
  });
  const played = () => page.evaluate(() =>
    (globalThis as typeof globalThis & { initiativePlaybackCount: number }).initiativePlaybackCount);
  await page.route("**/api/health", async (route) => {
    const local = await route.fetch();
    await route.fulfill({ json: { ...await local.json(), proactive_model_configured: true } });
  });
  await page.route("**/api/dialogue/stream", async (route) => {
    const input = route.request().postDataJSON();
    if (!input.proactive?.model_planning) return route.continue();
    const local = await route.fetch();
    const original = (await local.text()).trim().split("\n").map((line) => JSON.parse(line));
    const terminal = original.at(-1);
    expect(terminal.type).toBe("complete");
    terminal.response.proactive = { action: "pending", reason: "model_pending", plan_offer: pending };
    await route.fulfill({ response: local, body: original.map((event) => JSON.stringify(event)).join("\n") + "\n" });
  });
  await page.route("**/api/proactive/offer", (route) => {
    const request = route.request().postDataJSON();
    expect(request.offer).toBe(pending);
    expect(request.options.model_planning).toBe(true);
    planning++;
    return route.fulfill({ json: planning === 1
      ? { action: "pending", reason: "model_pending", plan_offer: pending }
      : { action: "suggest", reason: "related_goal", memory_id: memory.id, revision: memory.revision, label: "星図",
          presentation: "visible", intent: "plan_next_step", speech_offer: speechOffer, preview: initiativeVoice } });
  });
  await page.route("**/api/proactive/claim", (route) => route.fulfill({
    json: { text: initiativeVoice, delivery_token: speechOffer },
  }));
  await page.route("**/api/proactive/delivery", (route) => {
    expect(route.request().postDataJSON().offer).toBe(speechOffer);
    expect(synthesis).toBe(1);
    delivery++;
    return outcome === "approved" ? route.fulfill({ status: 204 })
      : route.fulfill({ status: 409, json: { detail: "proactive_offer_unavailable" } });
  });
  await page.route("**/api/speech/health", (route) => route.fulfill({ json: {
    status: "ready", provider: "voicevox", speaker_id: 14, engine_version: null,
    speaker_name: null, style_name: null, credit: null, message: "音声エンジンに接続しました。",
  } }));
  await page.route("**/api/speech", async (route) => {
    if (route.request().postDataJSON().text === initiativeVoice) {
      synthesis++;
      await heldSynthesis;
    }
    const wav = Buffer.alloc(4844);
    wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8);
    wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
    wav.writeUInt32LE(24000, 24); wav.writeUInt32LE(48000, 28);
    wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(4800, 40);
    await route.fulfill({ contentType: "audio/wav", body: wav }).catch(() => {});
  });
  try {
    await page.goto("/");
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await page.getByRole("tab", { name: "記憶", exact: true }).click();
    await page.locator("summary").filter({ hasText: "対話の補助" }).click();
    await page.getByLabel("会話の区切りに前の話題を提案する").check();
    const model = page.getByLabel("提案の判断にOpenAIを使う");
    await expect(model).not.toBeChecked();
    await model.check();
    await page.getByLabel("提案を声でも伝える").check();
    const times = await page.evaluate(() => {
      const now = new Date();
      const opposite = (now.getHours() * 60 + now.getMinutes() + 720) % 1440;
      const format = (minutes: number) => [Math.floor(minutes / 60), minutes % 60]
        .map((part) => String(part).padStart(2, "0")).join(":");
      return [format(opposite), format((opposite + 10) % 1440)];
    });
    await page.locator("#living-quiet-start").fill(times[0]!);
    await page.locator("#living-quiet-end").fill(times[1]!);
    await page.keyboard.press("Escape");
    expect(planning).toBe(0);
    const input = page.getByRole("textbox", { name: "メッセージ" });
    await input.fill("星図の色を選べたよ。");
    await page.getByRole("button", { name: "送信", exact: true }).click();
    const proposal = page.getByRole("button", { name: initiativeVoice });
    await expect(proposal).toBeVisible();
    expect(planning).toBe(2);
    await expect.poll(() => synthesis).toBe(1);
    expect(delivery).toBe(0);
    const normalPlayback = await played();
    if (outcome === "typing") {
      await input.dispatchEvent("compositionstart");
      await expect(proposal).toBeHidden();
      releaseSynthesis();
      await input.dispatchEvent("compositionend");
      await expect(proposal).toBeVisible();
      await expect.poll(() => synthesis).toBe(1);
      expect(delivery).toBe(0);
      expect(await played()).toBe(normalPlayback);
      return;
    }
    releaseSynthesis();
    await expect.poll(() => delivery).toBe(1);
    await expect(proposal).toBeVisible();
    if (outcome === "approved") {
      await expect.poll(played).toBe(normalPlayback + 1);
    } else {
      expect(await played()).toBe(normalPlayback);
    }
    await proposal.click();
    await expect(input).toHaveValue("「星図」について、次の一歩を一緒に考えたい。");
    await expect(proposal).toBeHidden();
    await expect(page.locator("#dialogue-log .is-user")).toHaveCount(1);
  } finally {
    releaseSynthesis();
    expect((await page.request.delete("/api/memories/" + memory.id)).ok()).toBe(true);
  }
});
}
