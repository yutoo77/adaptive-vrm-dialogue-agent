import { expect, test, type Page } from "@playwright/test";
import type { DialogueResponse, PersistentMemoryMutationResponse } from "../src/dialogue/types";

const topic = "月灯り文庫の照明";
const choice = "琥珀色のランプ";
const reason = "細かい文字が目に入りやすかった";
const decisionLine = `この画像について、${reason}から、${choice}に決めた。`;

type ProbeWindow = Window & { decisionStreams: Array<{ wire: string | null; done: boolean }> };

async function captureStreams(page: Page) {
  // Chromium can discard a completed streamed response before the test runner
  // asks CDP for its body. Read a clone in the page without buffering the UI path.
  await page.addInitScript(() => {
    const probe = window as ProbeWindow;
    probe.decisionStreams = [];
    const fetch = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const response = await fetch(...args);
      if (new URL(response.url).pathname === "/api/dialogue/stream") {
        const slot = { wire: null as string | null, done: false };
        probe.decisionStreams.push(slot);
        void response.clone().text().then(wire => { slot.wire = wire; })
          .catch(() => {}).finally(() => { slot.done = true; });
      }
      return response;
    };
  });
}

async function showStill(page: Page, current: boolean) {
  const shade = current ? "青" : "琥珀色";
  await page.unroute("**/api/vision/observe");
  await page.route("**/api/vision/observe", route => route.fulfill({ json: {
    description: "色の違う架空のランプが並んでいる。",
    visibility: "visible",
    objects: [{ label: "ランプ", position: "left", color: "白" }, { label: "ランプ", position: "right", color: shade }],
  } }));
  const data = await page.evaluate((later) => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 40;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = later ? "#2a72de" : "#c78332";
    ctx.fillRect(0, 0, 40, 40);
    return canvas.toDataURL("image/jpeg").split(",")[1]!;
  }, current);
  await page.locator("#vision-open").click();
  await page.locator("#vision-file").setInputFiles({
    name: "fictional-lamps.jpg", mimeType: "image/jpeg", buffer: Buffer.from(data, "base64"),
  });
  await page.locator("[data-reader-manage]").click();
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await expect(page.locator("#vision-status")).toContainText("架空のランプ");
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
}

async function turn(page: Page, message: string): Promise<{
  body: { session_id: string; visual_context?: unknown };
  complete: DialogueResponse;
}> {
  const slot = await page.evaluate(() => (window as ProbeWindow).decisionStreams.length);
  const result = page.waitForRequest("**/api/dialogue/stream");
  await page.getByRole("textbox", { name: "メッセージ" }).fill(message);
  await page.getByRole("button", { name: "送信", exact: true }).click();
  const request = await result;
  await page.waitForFunction(index => (window as ProbeWindow).decisionStreams[index]?.done, slot);
  const wire = await page.evaluate(index => (window as ProbeWindow).decisionStreams[index]?.wire, slot);
  expect(wire).toBeTruthy();
  const raw = wire!.trim().split("\n").map(line => JSON.parse(line));
  const complete = raw.find(event => event.type === "complete")?.response;
  expect(complete).toBeTruthy();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  return { body: request.postDataJSON(), complete };
}

test("shared decision: approve, revisit the next day with a different still, and withdraw", async ({ page, browser }) => {
  await page.route("**/models/private/character.vrm", route => route.abort());
  await captureStreams(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await showStill(page, false);
  await expect(page.locator("#vision-decision-toggle")).not.toBeVisible();
  await page.getByRole("button", { name: "閉じる", exact: true }).click();
  const previous = await turn(page, decisionLine);
  expect(previous.body.visual_context).toBeTruthy();
  await page.locator("#vision-open").click();
  await page.locator("#vision-decision-toggle").click();
  await page.locator("#vision-decision-topic").fill("窓");
  await expect(page.locator("#vision-decision-choice")).toHaveValue(choice);
  await expect(page.locator("#vision-decision-reason")).toHaveValue(reason);
  await page.locator("#vision-decision-save").click();
  await expect(page.locator("#vision-decision-status")).toContainText("2文字以上");
  await page.locator("#vision-decision-topic").fill(topic);
  const before = await (await page.request.get("/api/memories")).json();
  expect(before.items.some((row: { content: string }) => row.content.includes(topic))).toBe(false);
  const pending = page.waitForResponse("**/api/memories/shared-decision");
  await page.locator("#vision-decision-save").click();
  const saved = await pending;
  expect(saved.ok()).toBe(true);
  expect(saved.request().postDataJSON()).toEqual({ topic, choice, reason, approved: true });
  const { item } = await saved.json() as PersistentMemoryMutationResponse;
  try {
    expect(item.kind).toBe("episodic");
    expect(item.content).toContain(reason);
    await expect(page.locator("#vision-decision-status")).toContainText(/記憶|残し/);

    // Shift only the synthetic episode clock. The new browser has neither history nor shared media.
    const prior = new Date(Date.now() - 86_400_000).toISOString();
    expect((await page.request.patch(`/api/memories/${item.id}`, { data: {
      content: item.content, expected_revision: item.revision, timeline: { ...item.timeline, occurred_at: prior },
    } })).ok()).toBe(true);
    const later = await browser.newContext({ baseURL: new URL(page.url()).origin });
    try {
      const next = await later.newPage();
      await next.route("**/models/private/character.vrm", route => route.abort());
      await captureStreams(next);
      await next.goto("/");
      await showStill(next, true);
      await next.getByRole("button", { name: "閉じる", exact: true }).click();
      const compare = `この画像の右のランプと比べたい。昨日、${topic}で何を選んだ？ 理由も教えて。`;
      const current = await turn(next, compare);
      expect(current.body.session_id).not.toBe(previous.body.session_id);
      expect(current.body.visual_context).toBeTruthy();
      expect(current.complete.ai_context?.memory_refs.map(ref => ref.id)).toContain(item.id);
      expect(current.complete.reply).toContain(reason);
      expect((await page.request.patch(`/api/memories/${item.id}`, {
        data: { content: item.content, enabled: false },
      })).ok()).toBe(true);
      const withdrawn = await turn(next, compare);
      expect(withdrawn.complete.ai_context?.memory_refs.map(ref => ref.id)).not.toContain(item.id);
      expect(withdrawn.complete.reply).not.toContain(reason);
    } finally {
      await later.close();
    }
  } finally {
    await page.request.delete(`/api/memories/${item.id}`);
  }
});
