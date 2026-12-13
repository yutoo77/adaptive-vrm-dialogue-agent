import { expect, test, type Page } from "@playwright/test";
import type { DialogueResponse } from "../src/dialogue/types";

const projectTopic = "紙灯台模型";
const decisionTopic = "架空の灯台展示の試作";
const decisionChoice = "琥珀色のランプ";
const decisionReason = "細かい文字が目に入りやすかった";
const checkpoint = `${projectTopic}の窓は一区切りだね。`;

type ObservedPage = Window & { experienceStreams: Array<string | null> };

test("Core waits on an unavailable visual turn even when an approved project matches", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async ({ topic, checkpoint }) => {
    const post = (path: string, body: object) => fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const saved = await post("/api/memories", {
      content: `${topic}の窓の形を決めるのが次の工程。`,
      facet: "project", timeline: { horizon: "ongoing", topic },
    });
    if (!saved.ok) throw new Error(`Synthetic memory creation failed: ${saved.status}`);
    const id = (await saved.json()).item.id as string;
    const session_id = crypto.randomUUID();
    try {
      const turn = async (message: string, options: object = {}) => {
        const reply = await post("/api/dialogue/stream", { session_id, message, ...options });
        if (!reply.ok) throw new Error(`Synthetic turn failed: ${reply.status}`);
        const complete = (await reply.text()).trim().split("\n").map(line => JSON.parse(line))
          .find(frame => frame.type === "complete")?.response;
        if (!complete) throw new Error("Synthetic turn did not commit.");
        return complete as DialogueResponse;
      };
      await turn(`${topic}の窓の形を考えているよ。`);
      const proactive = { enabled: true, display: true, local_minute: 720 };
      const unavailable = await turn(checkpoint, { unavailable_visual_reference: true, proactive });
      // The positive case runs in an isolated Backend test. Delivering an offer here would
      // set a global cooldown on Playwright's shared server for later initiative specs.
      return { unavailable, id };
    } finally {
      await fetch(`/api/memories/${id}`, { method: "DELETE" });
    }
  }, { topic: projectTopic, checkpoint });
  expect(result.unavailable).toMatchObject({ provider: "mock", memory_turns: 2 });
  expect(result.unavailable.ai_context?.memory_refs.map(ref => ref.id)).toContain(result.id);
  expect(result.unavailable.proactive).toMatchObject({ action: "wait", reason: "quiet" });
});

async function send(page: Page, message: string): Promise<DialogueResponse> {
  const index = await page.evaluate(() => (window as ObservedPage).experienceStreams.length);
  await page.getByRole("textbox", { name: "メッセージ" }).fill(message);
  const submit = page.getByRole("button", { name: "送信", exact: true });
  await submit.click();
  await page.waitForFunction(i => typeof (window as ObservedPage).experienceStreams[i] === "string", index);
  const wire = await page.evaluate(i => (window as ObservedPage).experienceStreams[i], index);
  const complete = wire?.trim().split("\n").map(line => JSON.parse(line)).find(frame => frame.type === "complete");
  expect(complete?.response?.provider).toBe("mock");
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  return complete.response as DialogueResponse;
}

test("shared experience: approve a decision, recall it after release, and respect the correction", async ({ page }) => {
  let episodeId: string | undefined;
  await page.route("**/models/private/character.vrm", route => route.abort());
  // Exercise real UI and FastAPI with Mock dialogue and a fixed Vision observation, without loading a VRM.
  await page.route("**/api/vision/observe", route => route.fulfill({ json: {
    description: "架空の展示用ランプが並んでいる。",
    visibility: "visible",
    objects: [{ label: "ランプ", position: "right", color: "琥珀色" }],
  } }));
  await page.addInitScript(() => {
    const observed = (window as ObservedPage).experienceStreams = [];
    const nativeFetch = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const response = await nativeFetch(...args);
      if (new URL(response.url).pathname !== "/api/dialogue/stream") return response;
      const index = observed.push(null) - 1;
      void response.clone().text().then(wire => { observed[index] = wire; }).catch(() => {});
      return response;
    };
  });
  try {
    await page.goto("/");
    const open = page.locator("#vision-open");
    const close = page.getByRole("button", { name: "閉じる", exact: true });
    await open.click();
    const data = await page.evaluate(() => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 40;
      const ctx = canvas.getContext("2d")!;
      ctx.fillStyle = "#c78332";
      ctx.fillRect(0, 0, 40, 40);
      return canvas.toDataURL("image/jpeg").split(",")[1]!;
    });
    await page.locator("#vision-file").setInputFiles({
      name: "fictional-lamp.jpg", mimeType: "image/jpeg", buffer: Buffer.from(data, "base64"),
    });
    await page.locator("[data-reader-manage]").click();
    await page.getByRole("button", { name: "画像を読み取る" }).click();
    await expect(page.locator("#vision-status")).toContainText("架空の展示用ランプ");
    await page.locator("#vision-permissions > summary").click();
    await page.getByLabel("確認した説明をこの会話に使う").check();
    await close.click();
    await send(page, `この画像について、${decisionReason}から、${decisionChoice}に決めた。`);
    await open.click();
    await page.locator("#vision-decision-toggle").click();
    await page.locator("#vision-decision-topic").fill(decisionTopic);
    const saving = page.waitForResponse("**/api/memories/shared-decision");
    await page.locator("#vision-decision-save").click();
    const saved = await saving;
    expect(saved.ok()).toBe(true);
    const episode = (await saved.json()).item as { id: string; content: string; revision: number };
    episodeId = episode.id;
    await page.locator("#vision-clear").click();
    await close.click();

    const question = `前回、${decisionTopic}で何を選んだ？ 理由も教えて。`;
    const recall = await send(page, question);
    expect(recall.ai_context?.memory_refs.map(ref => ref.id)).toContain(episodeId);
    expect(recall.reply).toContain(decisionChoice);
    expect(recall.reply).toContain(decisionReason);
    const corrected = "青いランプ";
    const newReason = "隣の展示と見分けやすかった";
    const content = episode.content.replace(decisionChoice, corrected).replace(decisionReason, newReason);
    expect(content).not.toBe(episode.content);
    const updated = await page.request.patch(`/api/memories/${episodeId}`, {
      data: { content, expected_revision: episode.revision },
    });
    expect(updated.ok()).toBe(true);
    const afterEdit = await send(page, question);
    expect(afterEdit.session_id).toBe(recall.session_id);
    expect(afterEdit.ai_context?.memory_refs.map(ref => ref.id)).toContain(episodeId);
    expect(afterEdit.reply).toContain(corrected);
    expect(afterEdit.reply).toContain(newReason);
    expect(afterEdit.reply).not.toContain(decisionChoice);

    expect((await page.request.patch(`/api/memories/${episodeId}`, {
      data: { content, enabled: false },
    })).ok()).toBe(true);
    const afterWithdrawal = await send(page, question);
    expect(afterWithdrawal.ai_context?.memory_refs.map(ref => ref.id)).not.toContain(episodeId);
    expect(afterWithdrawal.reply).not.toContain(corrected);
    expect(afterWithdrawal.reply).not.toContain(newReason);
  } finally {
    if (episodeId) await page.request.delete(`/api/memories/${episodeId}`, { timeout: 3000 });
  }
});
