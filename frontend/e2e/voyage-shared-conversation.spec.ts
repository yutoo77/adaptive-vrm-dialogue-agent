import { expect, test, type Page } from "@playwright/test";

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
}

async function submit(page: Page, message: string) {
  const send = page.getByRole("button", { name: "送信", exact: true });
  await expect(send).toBeEnabled();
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
  await page.getByRole("button", { name: "画像を確認" }).click();
  await expect(page.getByLabel("一緒に見るもの")).toHaveValue("");
  await expect(page.locator("#vision-status")).toContainText(original.description);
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
  const analyze = page.getByRole("button", { name: "画像を確認" });
  const visibleScope = page.locator(".shared-focus");
  const presentation = page.locator("#dialogue-presentation");
  await chooseStill(page, "#705b91");
  await analyze.click();
  await expect(page.locator("#vision-status")).toContainText(ambiguous.description);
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
  await expect(page.getByRole("button", { name: "送信", exact: true })).toBeEnabled();

  await chooseStill(page, "#43658d");
  await expect(analyze).toBeEnabled();
  await close.click();
  expect(await submit(page, "じゃあ左は？")).toBeUndefined();
  await expect(page.getByRole("button", { name: "送信", exact: true })).toBeEnabled();
  await page.locator("#vision-open").click();
  await analyze.click();
  await expect(page.locator("#vision-status")).toContainText(replacement.description);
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
  await imageConsent.check();
  await external.click();
  await expect(page.locator("#vision-status")).toContainText("OpenAIで確認");
  expect(imagePosts).toBe(1);
  await expect(imageConsent).not.toBeChecked();
  await expect(description).not.toBeChecked();
  await close.click();
  expect(await submit(page, "右のほうは何色？")).toBeUndefined();
  await expect(page.getByRole("button", { name: "送信", exact: true })).toBeEnabled();

  await page.locator("#vision-open").click();
  await description.check();
  await close.click();
  const permitted = await submit(page, "右のほうは何色？");
  expect(permitted).toMatchObject({ focus_index: 1, allow_openai_description: true });
  await expect(page.locator("#dialogue-presentation")).toContainText("ランプは赤");
  await expect(page.getByRole("button", { name: "送信", exact: true })).toBeEnabled();

  await page.locator("#vision-open").click();
  await description.uncheck();
  await close.click();
  expect(await submit(page, "じゃあ左は？")).toBeUndefined();
  await expect(page.locator(".shared-focus")).toHaveCount(0);
  expect(imagePosts).toBe(1);
});
