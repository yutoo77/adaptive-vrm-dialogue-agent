import { expect, test, type Page } from "@playwright/test";
import { chooseMode, stubLearningConsentStore } from "./learning-consent.fixture";

const FIXTURE = "葵紙の実験記法";

async function controls(page: Page, category: "記憶" | "接し方" = "記憶"): Promise<void> {
  if (!await page.locator("#settings-dialog").isVisible()) await page.getByRole("button", { name: "設定", exact: true }).click();
  else await page.locator("#settings-back").click();
  await page.getByRole("tab", { name: category, exact: true }).click();
  if (category === "接し方" && !await page.locator("#personalization-dialogue-options").isVisible()) {
    await page.locator("#policy-learning > summary").click();
  }
}

async function turn(page: Page, text: string): Promise<void> {
  const response = page.waitForResponse(reply => reply.url().endsWith("/api/dialogue/stream"));
  await page.getByRole("textbox", { name: "メッセージ", exact: true }).fill(text);
  await page.getByRole("button", { name: "送信", exact: true }).click();
  expect((await response).ok()).toBe(true);
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
}

test("local automatic memory is opt-in, survives reload and can be forgotten by asking", async ({ page }) => {
  const pageErrors: string[] = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const automatic = page.locator("#auto-learn-memory");
  let recordId: string | undefined;
  try {
    await controls(page);
    await expect(automatic).not.toBeChecked();
    await chooseMode(page, "auto");
    await controls(page, "接し方");
    await page.locator("#auto-learn-adaptation").check();
    await page.keyboard.press("Escape");
    await page.reload({ waitUntil: "domcontentloaded" });
    await controls(page);
    await expect(automatic).toBeChecked();
    await expect(page.locator("#auto-learn-adaptation")).toBeChecked();
    await expect(page.locator("#learning-tools")).not.toBeChecked();
    await page.keyboard.press("Escape");
    const dispatched = page.waitForRequest(request => request.url().endsWith("/api/dialogue/stream"));
    await turn(page, `${FIXTURE}を勉強しています。`);
    expect((await dispatched).postDataJSON()).toMatchObject({
      auto_learn_memory: true, auto_learn_adaptation: true, adaptive_context: false,
    });
    await expect(page.locator("#memory-review-open")).toBeHidden();
    const rows = (await (await page.request.get("/api/memories")).json()).items;
    const saved = rows.find((row: { content: string }) => row.content.includes(FIXTURE));
    expect(saved?.automatic_evidence?.origin).toBe("owner_statement");
    recordId = saved.id;
    await controls(page);
    const item = page.locator(`[data-memory-id="${recordId}"]`);
    await page.locator("#memory-open-book").click();
    await item.click();
    await item.getByText("覚えたきっかけ", { exact: true }).click();
    await expect(item.getByText(`${FIXTURE}を勉強しています`, { exact: false }).last()).toBeVisible();
    await page.locator("#settings-close").click();
    await turn(page, `「${saved.content}」を忘れて。`);
    await expect.poll(async () => (await page.request.get("/api/memories")).json().then(value =>
      value.items.some((row: { id: string }) => row.id === recordId),
    )).toBe(false);
    recordId = undefined;
    expect(pageErrors).toEqual([]);
  } finally {
    if (recordId) await page.request.delete(`/api/memories/${recordId}`);
  }
});

test("external semantic memory restores only a standing grant and stays off after withdrawal", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await stubLearningConsentStore(page);
  await page.route("**/api/health", async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), semantic_memory_configured: true } });
  });
  await page.route("**/api/dialogue/sessions/*/semantic-memory", route =>
    route.request().method() === "GET"
      ? route.fulfill({ json: { available: true, status: "verifying", saved: 0 } })
      : route.continue());
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await controls(page);
  const automatic = page.locator("#auto-learn-memory");
  const external = page.locator("#auto-memory-external");
  await expect(external).toBeDisabled();
  const summary = page.locator("[data-purpose=auto-memory-external] small");
  await expect(summary).toHaveText("未許可・休止中");
  await chooseMode(page, "auto");
  await expect(page.locator("#applied-dialogue-note")).toContainText("一件ずつ確認せず");
  await expect(page.locator("[data-memory-mode=auto]")).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-memory-mode=suggest]")).toHaveAttribute("aria-pressed", "false");
  await page.locator("[data-grant=auto-memory-external]").click();
  await expect(external).toBeEnabled();
  await expect(external).not.toBeChecked();
  await expect(summary).toHaveText("未許可・設定可");
  await external.check();
  await page.locator("#semantic-memory-status").click();
  await expect(summary).toHaveText("許可済み・利用可");
  await expect(page.locator("#semantic-memory-note")).toContainText("整理しています");
  await page.keyboard.press("Escape");
  const dispatched = page.waitForRequest(request => request.url().endsWith("/api/dialogue/stream"));
  await turn(page, "試験のための架空の対話です。");
  expect((await dispatched).postDataJSON()).toMatchObject({
    auto_learn_memory: true, auto_memory_external: true, memory_consent_revision: expect.stringMatching(/^[a-f0-9]{32}$/u),
  });
  await controls(page);
  await page.locator("[data-grant=auto-memory-external]").click();
  const cancelled = page.waitForResponse(reply => reply.url().endsWith("/semantic-memory") &&
    reply.request().method() === "DELETE");
  await external.uncheck();
  expect((await cancelled).status()).toBe(204);
  await expect(page.locator("#semantic-memory-status")).toBeHidden();
  await external.check();
  await expect(page.locator("#semantic-memory-status")).toBeVisible();
  await page.reload({ waitUntil: "domcontentloaded" });
  await controls(page);
  await expect(automatic).toBeChecked();
  await expect(external).toBeEnabled();
  await expect(external).toBeChecked();
  await chooseMode(page, "manual");
  await expect(summary).toHaveText("許可済み・休止中");
  await expect(external).toBeChecked();
  await expect(external).toBeEnabled();
  await chooseMode(page, "auto");
  await page.locator("[data-grant=auto-memory-external]").click();
  await expect(summary).toHaveText("許可済み・利用可");
  await external.uncheck();
  await expect(external).toBeEnabled();
  await page.reload({ waitUntil: "domcontentloaded" });
  await controls(page);
  await expect(external).toBeEnabled();
  await expect(external).not.toBeChecked();
  await expect(summary).toHaveText("未許可・設定可");
});

test("external personalization has separate consent and revokes a reduced scope", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await stubLearningConsentStore(page);
  await page.route("**/api/health", async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: {
      ...await response.json(), semantic_memory_configured: true, semantic_adaptation_configured: true,
    } });
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await controls(page, "接し方");
  const explicit = page.locator("#auto-learn-adaptation");
  const behavior = page.locator("#auto-learn-behavior");
  const external = page.locator("#auto-adaptation-external");
  await expect(external).toBeDisabled();
  await explicit.check();
  await behavior.check();
  await page.locator("[data-grant=auto-adaptation-external]").click();
  await expect(external).toBeEnabled();
  await expect(external).not.toBeChecked();
  await expect(page.locator("#auto-memory-external")).not.toBeChecked();
  await external.check();
  await expect(page.locator("#semantic-adaptation-status")).toBeVisible();
  await expect(page.locator("#policy-grant-status")).toHaveText("OpenAI 許可済み");
  await page.keyboard.press("Escape");
  const dispatched = page.waitForRequest(request => request.url().endsWith("/api/dialogue/stream"));
  await turn(page, "もう少しこの架空の話を続けよう。");
  expect((await dispatched).postDataJSON()).toMatchObject({
    auto_learn_adaptation: true, auto_learn_behavior: true, auto_adaptation_external: true,
    auto_memory_external: false, adaptation_consent_revision: expect.stringMatching(/^[a-f0-9]{32}$/u),
  });
  await controls(page, "接し方");
  const revoked = page.waitForResponse(reply => reply.url().endsWith("/semantic-adaptation") &&
    reply.request().method() === "DELETE");
  await behavior.uncheck();
  expect((await revoked).status()).toBe(204);
  await expect(external).toBeChecked();
  await page.locator("#settings-back").click();
  await controls(page);
  await chooseMode(page, "auto");
  await page.locator("[data-grant=auto-memory-external]").click();
  await page.locator("#auto-memory-external").check();
  await expect(page.locator("#semantic-memory-status")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "会話履歴を開く", exact: true }).click();
  await page.getByRole("button", { name: "新しい会話", exact: true }).click();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await controls(page, "接し方");
  await expect(external).toBeChecked();
  await expect(page.locator("#auto-memory-external")).toBeChecked();
  await explicit.uncheck();
  await page.locator("[data-grant=auto-adaptation-external]").click();
  await expect(external).toBeEnabled();
  await external.uncheck();
  await expect(page.locator("#semantic-adaptation-consent-note")).not.toContainText("更新中");
  await page.reload({ waitUntil: "domcontentloaded" });
  await controls(page, "接し方");
  await expect(explicit).not.toBeChecked();
  await expect(behavior).not.toBeChecked();
  await expect(external).not.toBeChecked();
  await expect(page.locator("#auto-memory-external")).toBeChecked();
});

for (const width of [1365, 390]) {
  test(`a wish from chat can be paused and resumed without opening its evidence (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
    await page.goto("/");
    await controls(page, "接し方");
    await page.locator("#auto-learn-adaptation").check();
    await page.locator("#settings-back").click();
    await page.keyboard.press("Escape");
    const api = "/api/memories";
    const wishes = async () => (await (await page.request.get(api)).json()).items
      .filter((row: {automatic_evidence?: {origin: string}}) => row.automatic_evidence?.origin === "owner_adaptation");
    const before = await wishes();
    expect(before).toEqual([]);
    await turn(page, "今後は例から説明して。");
    const [saved] = await wishes();
    expect(saved.content).toContain("身近な具体例から");
    try {
      await page.locator("#dialogue-input").fill("次は何にしようかな");
      await page.locator("#settings-open").click();
      await page.locator("#settings-tab-personalization").click();
      await expect(page.locator("#policy-use-status")).toHaveText("場面に応じて参照");
      const active = page.locator("#owner-preferences");
      const paused = page.locator("#paused-preferences");
      await expect(active).toContainText("身近な具体例から");
      await expect(page.locator("#auto-learn-adaptation")).toBeHidden();
      let revision = saved.revision;
      for (const enabled of [false, true]) {
        const group = enabled ? paused : active;
        await group.locator(".wish-actions > summary").click();
        const update = page.waitForRequest(req => req.url().endsWith(api + "/" + saved.id) && req.method() === "PATCH");
        await group.getByRole("button", { name: enabled ? "利用を再開" : "利用停止" }).click();
        expect((await update).postDataJSON()).toMatchObject({ expected_revision: revision, enabled, content: saved.content });
        await expect(enabled ? active : paused).toContainText("身近な具体例から");
        await expect(page.locator("#policy-use-status")).toHaveText(
          enabled ? "場面に応じて参照" : "有効な項目だけを場面別に参照",
        );
        await expect(group).toBeEmpty();
        await expect(page.locator("#behavior-reflection-panel")).not.toHaveAttribute("open");
        const [fresh] = await wishes();
        expect(fresh).toMatchObject({ id: saved.id, content: saved.content, enabled, revision: ++revision });
      }
      await active.locator(".wish-actions > summary").click();
      await active.getByRole("button", { name: "会話で伝え直す" }).click();
      await expect(page.locator("#settings-dialog")).not.toHaveAttribute("open");
      await expect(page.locator("#dialogue-input")).toBeFocused();
      await expect(page.locator("#dialogue-input")).toHaveValue("次は何にしようかな");
      await turn(page, "この仕組みについて教えて。");
    } finally {
      await page.request.delete(api + "/" + saved.id);
    }
  });
}
