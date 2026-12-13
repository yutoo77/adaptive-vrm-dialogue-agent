import { expect, test } from "@playwright/test";

const PLAN = "a".repeat(32);
const DISPLAY = "b".repeat(32);
const PREVIEW = "「星図」は次にどこから考えようか？";

for (const scenario of ["visible", "activity", "stale", "memoryless"] as const) {
test(`quiet-gap ${scenario}: does not probe early or show unauthorised text`, async ({ page }) => {
  const memoryless = scenario === "memoryless";
  const preview = memoryless ? "さっきの話、もう少し聞いてもいい？" : PREVIEW;
  await page.clock.install();
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
  await page.route("**/api/speech", (route) => route.fulfill({ status: 503, json: { detail: "fixture unavailable" } }));
  const saved = await page.request.post("/api/memories", { data: {
    content: "架空の星図の色を選ぶ。", facet: "project", timeline: { horizon: "ongoing", topic: "星図" },
  } });
  expect(saved.ok()).toBe(true);
  const memory = (await saved.json()).item as { id: string; revision: number };
  await page.route("**/api/health", async (route) => {
    const local = await route.fetch();
    await route.fulfill({ json: { ...await local.json(), proactive_model_configured: true } });
  });
  await page.route("**/api/dialogue/stream", async (route) => {
    expect(route.request().postDataJSON().proactive).toMatchObject({
      enabled: true, quiet_gap: true, model_planning: true, use_memory: !memoryless,
    });
    const local = await route.fetch();
    const events = (await local.text()).trim().split("\n").map((line) => JSON.parse(line));
    expect(events.at(-1)?.type).toBe("complete");
    events.at(-1).response.proactive = {
      action: "pending", reason: "model_pending", plan_offer: PLAN, quiet_gap: true, retry_after_ms: 30_000,
    };
    await route.fulfill({ response: local, body: events.map((event) => JSON.stringify(event)).join("\n") + "\n" });
  });
  let requests = 0;
  let cancelled = 0;
  let authorizations = 0;
  let receipts = 0;
  let releaseAuthorization: () => void = () => {};
  const holdAuthorization = new Promise<void>((done) => { releaseAuthorization = done; });
  await page.route("**/api/proactive/offer", (route) => {
    const body = route.request().postDataJSON();
    expect(body.offer).toBe(PLAN);
    if (!body.options.enabled) {
      cancelled++;
      return route.fulfill({ json: { action: "wait", reason: "quiet" } });
    }
    requests++;
    expect(Object.keys(body).sort()).toEqual(["offer", "options", "session_id"]);
    return route.fulfill({ json: {
      action: "suggest", ...(memoryless
        ? { reason: "everyday" } : { reason: "related_goal", memory_id: memory.id, revision: memory.revision }),
      label: "ひとこと", verify_display: true, display_offer: DISPLAY,
    } });
  });
  await page.route("**/api/proactive/presentation", async (route) => {
    authorizations++;
    expect(route.request().postDataJSON().offer).toBe(DISPLAY);
    await holdAuthorization;
    if (scenario === "stale") {
      await route.fulfill({ status: 409, json: { detail: "proactive_presentation_unavailable" } });
    } else {
      await route.fulfill({ json: {
        label: memoryless ? "ひとこと" : "星図", intent: "plan_next_step", presentation: "visible", preview,
      } });
    }
  });
  await page.route("**/api/proactive/heard", (route) => {
    expect(route.request().postDataJSON()).toMatchObject({ offer: DISPLAY, modality: "display" });
    receipts++;
    return route.fulfill({ status: 204 });
  });
  try {
    await page.goto("/");
    await page.getByRole("button", { name: "設定", exact: true }).click();
    if (memoryless) {
      await page.getByRole("tab", { name: "記憶", exact: true }).click();
      await page.locator("#use-persistent-memory").uncheck();
      await page.locator("#settings-back").click();
    }
    await page.getByRole("tab", { name: "声かけ", exact: true }).click();
    await page.locator("#living-initiative").check();
    await page.locator("#settings-initiative [data-grant=living-model-initiative]").click();
    const idle = page.locator("#living-idle-initiative");
    await expect(idle).toBeDisabled();
    await page.locator("#living-model-initiative").check();
    await expect(idle).not.toBeChecked();
    await idle.check();
    await page.locator("#settings-back").click();
    const voice = page.locator("#living-speak");
    await expect(voice).not.toBeChecked();
    if (scenario === "visible") await voice.check();
    const [start, end] = await page.evaluate(() => {
      const t = new Date(Date.now() + 12 * 60 * 60_000);
      const format = () => [t.getHours(), t.getMinutes()].map((v) => String(v).padStart(2, "0")).join(":");
      const start = format();
      t.setMinutes(t.getMinutes() + 10);
      return [start, format()];
    });
    await page.locator("#living-quiet-start").fill(start!);
    await page.locator("#living-quiet-end").fill(end!);
    await page.keyboard.press("Escape");
    expect(requests).toBe(0);
    const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
    await input.fill("架空の星図について考えられました。");
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    await expect(page.locator("#speech-status")).not.toHaveAttribute("data-speech-state", /^(?:playing|generating)$/u);
    await page.clock.fastForward(20_000);
    expect(requests).toBe(0);
    expect(authorizations).toBe(0);
    expect(cancelled).toBe(0);
    if (scenario === "activity") {
      await input.fill("新しい下書きです。");
      await expect.poll(() => cancelled).toBe(1);
      await input.clear();
      await page.clock.fastForward(60_000);
      expect(requests).toBe(0);
      await expect(page.locator("#living-offer")).toBeHidden();
      return;
    }
    await page.clock.fastForward(12_000);
    await expect.poll(() => authorizations).toBe(1);
    await expect(page.locator("#living-offer")).toBeHidden();
    await expect(page.locator("#living-offer-use")).not.toContainText(preview);
    expect(receipts).toBe(0);
    const preflight = page.waitForResponse("**/api/proactive/presentation");
    releaseAuthorization();
    expect((await preflight).status()).toBe(scenario === "stale" ? 409 : 200);
    if (scenario === "visible" || memoryless) {
      await expect(page.getByRole("button", { name: preview })).toBeVisible();
      await expect.poll(() => receipts).toBe(1);
      if (scenario === "visible") {
        await page.locator("#living-offer-pause").click();
        await page.getByRole("button", { name: "設定", exact: true }).click();
        await page.getByRole("tab", { name: "声かけ", exact: true }).click();
        await expect(voice).toBeChecked();
        await page.locator("#living-resume").click();
        await expect(voice).toBeChecked();
        await expect(idle).toBeChecked();
        await page.keyboard.press("Escape");
        await expect(page.locator("#living-offer")).toBeHidden();
      }
    } else {
      await expect(page.locator("#living-offer")).toBeHidden();
      await page.clock.fastForward(5_000);
      expect(receipts).toBe(0);
    }
    expect(requests).toBe(1);
    expect(authorizations).toBe(1);
  } finally {
    releaseAuthorization();
    expect((await page.request.delete("/api/memories/" + memory.id)).ok()).toBe(true);
  }
});
}
