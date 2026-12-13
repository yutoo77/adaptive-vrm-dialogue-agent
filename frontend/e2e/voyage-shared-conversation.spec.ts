import { expect, test, type Page } from "@playwright/test";
import { chooseMode, stubLearningConsentStore } from "./learning-consent.fixture";

type Observation = {
  description: string;
  visibility: "visible";
  objects: Array<{ label: string; color: string; position: "left" | "right" }>;
};

const original: Observation = {
  description: "同じ形のランプが並んでいる。",
  visibility: "visible",
  objects: [
    { label: "ランプ", color: "青", position: "left" },
    { label: "ランプ", color: "赤", position: "right" },
  ],
};
const replacement: Observation = {
  ...original,
  description: "別の静止画。左に赤、右に青。",
  objects: [
    { label: "ランプ", color: "赤", position: "left" },
    { label: "ランプ", color: "青", position: "right" },
  ],
};

async function chooseStill(page: Page, color: string): Promise<void> {
  await page.locator("#vision-open").click();
  const jpeg = await page.evaluate((fill) => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 24;
    const context = canvas.getContext("2d")!;
    context.fillStyle = fill;
    context.fillRect(0, 0, 24, 24);
    return canvas.toDataURL("image/jpeg").split(",")[1]!;
  }, color);
  await page.locator("#vision-file").setInputFiles({
    name: "voyage-synthetic.jpg", mimeType: "image/jpeg", buffer: Buffer.from(jpeg, "base64"),
  });
  await page.locator("[data-reader-manage]").click();
}

async function submit(page: Page, message: string) {
  const send = page.getByRole("button", { name: "送信", exact: true });
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  const request = page.waitForRequest("**/api/dialogue/stream");
  await page.getByRole("textbox", { name: "メッセージ" }).fill(message);
  await send.click();
  return (await request).postDataJSON().visual_context;
}

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.abort());
});

test("voyage: the first natural right question and short left question move one shared focus, then leave it", async ({ page }) => {
  await page.route("**/api/vision/observe", (route) => route.fulfill({ json: original }));
  await page.goto("/");
  await chooseStill(page, "#976552");
  await page.getByRole("button", { name: "画像を読み取る" }).click();
  await expect(page.getByLabel("一緒に見るもの")).toHaveValue("");
  await expect(page.locator("#vision-status")).toContainText(original.description);
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  await page.getByRole("button", { name: "閉じる", exact: true }).click();

  const right = await submit(page, "右のほうは何色？");
  expect(right).toMatchObject({ observation: original, focus_index: 1, allow_openai_description: false });
  await expect(page.locator(".shared-focus[data-region=right]")).toBeVisible({ timeout: 2_500 });
  await expect(page.locator("#dialogue-presentation")).toContainText("ランプは赤");

  const left = await submit(page, "じゃあ左は？");
  expect(left).toMatchObject({ observation: original, focus_index: 0, follow_up: true, question_focus: "color" });
  expect(left.target_id).not.toBe(right.target_id);
  await expect(page.locator(".shared-focus[data-region=left]")).toBeVisible({ timeout: 2_500 });
  await expect(page.locator("#dialogue-presentation")).toContainText("ランプは青");

  expect(await submit(page, "ところで明日の予定なんだけど")).toBeUndefined();
  await expect(page.locator(".shared-focus")).toHaveCount(0);
  expect(await submit(page, "色は？")).toBeUndefined();
});

test("voyage: ambiguous left does not pick a candidate; replacement cannot revive that topic", async ({ page }) => {
  let observed = 0;
  const ambiguous: Observation = {
    ...original,
    description: "右に赤が一つ。左には二つある。",
    objects: [...original.objects, { label: "ランプ", color: "白", position: "left" }],
  };
  await page.route("**/api/vision/observe", (route) => route.fulfill({ json: observed++ ? replacement : ambiguous }));
  await page.goto("/");
  const close = page.getByRole("button", { name: "閉じる", exact: true });
  const analyze = page.getByRole("button", { name: "画像を読み取る" });
  const visibleScope = page.locator(".shared-focus");
  const presentation = page.locator("#dialogue-presentation");
  await chooseStill(page, "#705b91");
  await analyze.click();
  await expect(page.locator("#vision-status")).toContainText(ambiguous.description);
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  await close.click();

  const first = await submit(page, "右のほうは何色？");
  expect(first).toMatchObject({ focus_index: 1 });
  await expect(presentation).toContainText("ランプは赤");
  const unresolved = await submit(page, "じゃあ左は？");
  expect(unresolved).toMatchObject({ follow_up: true });
  expect(unresolved.focus_index).toBeUndefined();
  expect(unresolved.target_id).not.toBe(first.target_id);
  await expect(visibleScope).toHaveCount(0);
  await expect(presentation).toContainText("一つ選んで");
  expect(await submit(page, "色は？")).toBeUndefined();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();

  await chooseStill(page, "#43658d");
  await expect(analyze).toBeEnabled();
  await close.click();
  const unrelated = submit(page, "じゃあ左は？");
  await page.locator("#vision-question-skip").click();
  expect(await unrelated).toBeUndefined();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await page.locator("#vision-open").click();
  await analyze.click();
  await expect(page.locator("#vision-status")).toContainText(replacement.description);
  await page.locator("#vision-permissions > summary").click();
  await page.getByLabel("確認した説明をこの会話に使う").check();
  await close.click();
  const current = await submit(page, "写真の左端のランプは何色？");
  expect(current).toMatchObject({ observation: replacement, focus_index: 0 });
  expect(current.target_id).not.toBe(unresolved.target_id);
  await expect(presentation).toContainText("ランプは赤");
});

test("voyage: natural references cannot bypass individual consent or survive its withdrawal", async ({ page }) => {
  await page.route("**/api/health", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...await response.json(), provider: "openai" } });
  });
  // Browser follows the OpenAI consent path; its requests still use the in-process Mock provider.
  await page.route("**/api/dialogue/stream", async (route) => {
    const headers = { ...route.request().headers(), "x-adaptive-expected-provider": "mock" };
    await route.fulfill({ response: await route.fetch({ headers }) });
  });
  await page.route("**/api/vision/status", (route) => route.fulfill({
    json: { configured: true, model: "fixture", external_configured: true },
  }));
  let imagePosts = 0;
  await page.route("**/api/vision/observe/external", (route) => {
    imagePosts += 1;
    expect(route.request().headers()["x-image-consent"]).toBe("explicit-v1");
    return route.fulfill({ json: original });
  });
  await page.goto("/");
  await chooseStill(page, "#6659a8");
  const imageConsent = page.locator("#vision-external-consent");
  const external = page.locator("#vision-external-observe");
  const description = page.locator("#vision-openai-consent");
  const close = page.getByRole("button", { name: "閉じる", exact: true });
  await expect(external).toBeDisabled();
  expect(imagePosts).toBe(0);
  await page.locator("#vision-permissions > summary").click();
  await imageConsent.check();
  await external.click();
  await expect(page.locator("#vision-status")).toContainText("OpenAIで確認");
  expect(imagePosts).toBe(1);
  await expect(imageConsent).not.toBeChecked();
  await expect(description).not.toBeChecked();
  await close.click();
  expect(await submit(page, "右のほうは何色？")).toBeUndefined();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();

  await page.locator("#vision-open").click();
  await page.getByRole("button", { name: "説明をOpenAIに送って話す" }).click();
  await expect(description).toBeChecked();
  expect(imagePosts).toBe(1);
  const permitted = await submit(page, "右のほうは何色？");
  expect(permitted).toMatchObject({ focus_index: 1, allow_openai_description: true });
  await expect(page.locator("#dialogue-presentation")).toContainText("ランプは赤");
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();

  await page.locator("#vision-open").click();
  await description.uncheck();
  await close.click();
  expect(await submit(page, "じゃあ左は？")).toBeUndefined();
  await expect(page.locator(".shared-focus")).toHaveCount(0);
  expect(imagePosts).toBe(1);
});

test("voyage: owner text remains visible and revocable after switching off description sharing", async ({ page }) => {
  await stubLearningConsentStore(page);
  await page.route("**/api/health", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...await response.json(), provider: "openai", semantic_memory_configured: true } });
  });
  await page.route("**/api/vision/observe", (route) => route.fulfill({ json: original }));
  await page.route("**/api/vision/status", (route) => route.fulfill({ json: { external_configured: true } }));
  // Keep dialogue local even when presenting the OpenAI controls.
  await page.route("**/api/dialogue/stream", async (route) => {
    const headers = { ...route.request().headers(), "x-adaptive-expected-provider": "mock" };
    await route.fulfill({ response: await route.fetch({ headers }) });
  });
  const revoked: string[] = [];
  await page.route("**/api/dialogue/sessions/*/semantic-memory*", (route) => {
    const target = new URL(route.request().url()).searchParams.get("shared_learning_target");
    if (route.request().method() === "DELETE" && target) revoked.push(target);
    return route.fulfill({ status: 204 });
  });
  await page.goto("/");
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-memory").click();
  await chooseMode(page, "auto");
  await page.locator("[data-grant=auto-memory-external]").click();
  await page.locator("#auto-memory-external").check();
  await expect(page.locator("#semantic-memory-status")).toBeVisible();
  await expect(page.locator("#shared-experience-dialogue-external")).not.toBeChecked();
  await page.keyboard.press("Escape");
  await chooseStill(page, "#314572");
  await page.locator("#vision-observe").click();
  await expect(page.locator("#vision-status")).toHaveText(original.description);
  await page.locator("#vision-permissions > summary").click();
  const description = page.locator("#vision-openai-consent");
  const owner = page.locator("#vision-owner-text-memory-consent");
  const manage = page.locator("[data-reader-manage]");
  await description.check();
  await owner.check();
  await description.uncheck();
  await expect(owner).toBeChecked();
  await page.locator("#vision-close").click();
  const before = page.waitForRequest("**/api/dialogue/stream");
  expect(await submit(page, "工房の照明は展示の軸として考えています。")).toBeUndefined();
  const request = (await before).postDataJSON();
  expect(request).toMatchObject({ shared_memory_owner_text_external: true, shared_learning_target: expect.any(String) });
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await expect(manage).toContainText("発言整理");
  await page.locator("#shared-reader-fold").click();
  await expect(page.locator("#shared-desk-caption")).toContainText("発言整理");
  await page.locator("#shared-desk-open").click();
  await manage.click();
  await expect(page.locator("#vision-options-label")).toContainText("OpenAIでの発言整理を許可中");
  await expect(page.locator("#vision-use-note")).toContainText("説明の送信はオフ");
  await expect(description).not.toBeChecked();
  await expect(page.locator("#vision-external-consent")).not.toBeChecked();
  await expect(owner).toBeVisible();
  await expect(owner).toBeChecked();
  await expect(page.locator("#vision-owner-text-memory-note")).toContainText("自分の発言だけをOpenAI");
  await expect(page.locator("#vision-description-note")).toContainText("画像なし");
  await owner.uncheck();
  await expect.poll(() => revoked).toContain(request.shared_learning_target);
  await expect(description).not.toBeChecked();
  await page.locator("#vision-close").click();
  await expect(manage).not.toContainText("発言整理");
  const after = page.waitForRequest("**/api/dialogue/stream");
  expect(await submit(page, "引き続き工房の照明について考えます。")).toBeUndefined();
  const stopped = (await after).postDataJSON();
  expect(stopped.shared_learning_quarantined).toBe(true);
  expect(stopped).not.toHaveProperty("shared_memory_owner_text_external");
  expect(stopped).not.toHaveProperty("shared_learning_target");
  await expect(page.locator("#shared-experience-dialogue-external")).not.toBeChecked();
});

test("a retained owner grant is not an external-learning request when the local observation has priority", async ({ page }) => {
  await stubLearningConsentStore(page);
  await page.route("**/api/health", async route => {
    const health = await route.fetch();
    await route.fulfill({ json: {
      ...await health.json(), semantic_memory_configured: true, visual_decision_learning_configured: true,
    } });
  });
  // Test the browser's outgoing contract, not backend acceptance of a fabricated receipt.
  await page.route("**/api/vision/observe", route => route.fulfill({
    headers: { "X-Adaptive-Vision-Receipt": `1-${"a".repeat(16)}.${"b".repeat(64)}` }, json: original,
  }));
  await page.route("**/api/dialogue/stream", route => route.abort("blockedbyclient"));
  await page.goto("/");
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-memory").click();
  await chooseMode(page, "auto");
  await page.locator("[data-grant=auto-memory-external]").click();
  await page.locator("#auto-memory-external").check();
  await expect(page.locator("#semantic-memory-status")).toBeVisible();
  await page.keyboard.press("Escape");
  await chooseStill(page, "#446383");
  await page.locator("#vision-observe").click();
  await page.locator("#vision-permissions > summary").click();
  await page.locator("#vision-openai-consent").check();
  await page.locator("#vision-owner-text-memory-consent").check();
  await expect(page.locator("#vision-owner-text-mode")).toContainText("端末での整理を優先");
  await page.locator("#vision-close").click();
  const outgoing = page.waitForRequest("**/api/dialogue/stream");
  await page.locator("#dialogue-input").fill("この画像のランプ、どちらにしよう？");
  await page.locator("#dialogue-input").press("Enter");
  const payload = (await outgoing).postDataJSON();
  expect(payload).toMatchObject({
    shared_learning_visual: { observation_source: "local", objects: original.objects },
    visual_context: { observation: original, allow_openai_description: false },
  });
  expect(payload).not.toHaveProperty("shared_memory_owner_text_external");
});

test("voyage: text-only memory permission is separate and expires with the observation", async ({ page }) => {
  await page.route("**/api/health", async (route) => {
    const health = await route.fetch();
    await route.fulfill({ json: { ...await health.json(), semantic_memory_configured: true } });
  });
  await page.route("**/api/vision/observe", (route) => route.fulfill({ json: original }));
  await page.route("**/api/vision/status", (route) => route.fulfill({ json: { external_configured: true } }));
  await stubLearningConsentStore(page);
  const revoked: string[] = [];
  await page.route("**/api/dialogue/sessions/*/semantic-memory*", (route) => {
    const target = new URL(route.request().url()).searchParams.get("shared_learning_target");
    if (route.request().method() === "DELETE" && target) revoked.push(target);
    return route.fulfill({ status: 204 });
  });
  await page.goto("/");
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-memory").click();
  await chooseMode(page, "auto");
  await page.locator("[data-grant=auto-memory-external]").click();
  await page.locator("#auto-memory-external").check();
  await expect(page.locator("#semantic-memory-status")).toBeVisible();
  await page.keyboard.press("Escape");

  async function confirmStill(): Promise<void> {
    await expect(page.locator("#vision-observe")).toBeEnabled();
    await page.locator("#vision-observe").click();
    await expect(page.locator("#vision-status")).toHaveText(original.description);
  }
  async function sendOwnerMessage(message: string): Promise<Record<string, unknown>> {
    const request = page.waitForRequest("**/api/dialogue/stream");
    await page.getByRole("textbox", { name: "メッセージ" }).fill(message);
    await page.getByRole("button", { name: "送信", exact: true }).click();
    const body = (await request).postDataJSON() as Record<string, unknown>;
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    return body;
  }

  const ownerConsent = page.locator("#vision-owner-text-memory-consent");
  const close = page.locator("#vision-close");
  await chooseStill(page, "#705b91");
  await confirmStill();
  await page.locator("#vision-permissions > summary").click();
  await expect(ownerConsent).toBeVisible();
  await expect(ownerConsent).not.toBeChecked();
  await close.click();
  const defaultOff = await sendOwnerMessage("工房の照明には、青い案と赤い案を考えました。");
  expect(defaultOff).toMatchObject({ auto_memory_external: true, shared_learning_quarantined: true });
  expect(defaultOff).not.toHaveProperty("shared_memory_owner_text_external");
  expect(defaultOff).not.toHaveProperty("visual_context");

  await page.locator("#vision-open").click();
  await page.locator("#vision-permissions > summary").click();
  await ownerConsent.check();
  await expect(page.locator("#vision-openai-consent")).not.toBeChecked();
  await expect(page.locator("#vision-external-consent")).not.toBeChecked();
  await close.click();
  const first = await sendOwnerMessage("工房の照明は展示の軸として考えています。");
  expect(first).toMatchObject({ shared_memory_owner_text_external: true, shared_learning_target: expect.any(String) });
  expect(first).not.toHaveProperty("visual_context");
  expect(first).not.toHaveProperty("shared_learning_focus");
  const followUp = await sendOwnerMessage("落ち着いて見えるので、工房の照明は青い案に決めました。");
  expect(followUp.shared_learning_target).toBe(first.shared_learning_target);

  await page.locator("#vision-open").click();
  await ownerConsent.uncheck();
  await expect.poll(() => revoked).toContain(first.shared_learning_target);
  await expect(ownerConsent).toBeEnabled();
  await page.locator("#vision-focus").selectOption("0");
  await ownerConsent.check();
  await close.click();
  const next = await sendOwnerMessage("配色と照明は別の案として扱います。");
  expect(next.shared_memory_owner_text_external).toBe(true);
  expect(next.shared_learning_focus).toBe("left");
  expect(next).not.toHaveProperty("visual_context");
  expect(next.shared_learning_target).not.toBe(first.shared_learning_target);
  await page.locator("#vision-open").click();
  await confirmStill();
  await expect.poll(() => revoked).toContain(next.shared_learning_target);
  await expect(ownerConsent).not.toBeChecked();
  await close.click();
  expect(await sendOwnerMessage("配色の候補も引き続き考えます。")).toMatchObject({ shared_learning_quarantined: true });
});
