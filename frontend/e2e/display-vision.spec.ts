import { expect, test, type Page } from "@playwright/test";

test.use({ video: "off", screenshot: "off", trace: "off" });

declare global {
  interface Window {
    displayFixture: {
      opens: number;
      audio: boolean | MediaTrackConstraints | undefined;
      track?: MediaStreamTrack;
      grant?: () => void;
    };
  }
}

async function syntheticDisplay(page: Page, deferred = false): Promise<void> {
  await page.route("**/models/private/character.vrm", (route) => route.abort());
  await page.addInitScript((waitForGrant) => {
    window.displayFixture = { opens: 0, audio: undefined };
    Object.defineProperty(navigator.mediaDevices, "getDisplayMedia", {
      configurable: true,
      value: async (options: DisplayMediaStreamOptions) => {
        const state = window.displayFixture;
        state.opens += 1;
        state.audio = options.audio;
        if (waitForGrant) await new Promise<void>((resolve) => { state.grant = resolve; });
        const canvas = document.createElement("canvas");
        canvas.width = 960;
        canvas.height = 540;
        const context = canvas.getContext("2d")!;
        function draw(): void {
          context.fillStyle = "#226699";
          context.fillRect(0, 0, canvas.width, canvas.height);
        }
        draw();
        const stream = canvas.captureStream(20);
        const track = stream.getVideoTracks()[0]!;
        state.track = track;
        const timer = window.setInterval(() => {
          if (track.readyState === "ended") clearInterval(timer);
          else draw();
        }, 25);
        return stream;
      },
    });
  }, deferred);
}

test("captures one screen preview and asks separately before sending image or observation text", async ({ page }) => {
  await syntheticDisplay(page);
  await page.route("**/api/health", async (route) => {
    const realLocalHealth = await route.fetch();
    await route.fulfill({ json: { ...await realLocalHealth.json(), provider: "openai" } });
  });
  // Keep the UI in the consent state under test, but dispatch only to the in-process Mock backend.
  await page.route("**/api/dialogue/stream", async (route) => {
    const headers = { ...route.request().headers(), "x-adaptive-expected-provider": "mock" };
    await route.fulfill({ response: await route.fetch({ headers }) });
  });
  await page.route("**/api/vision/status", (route) => route.fulfill({
    json: { configured: true, model: "fixture", external_configured: true },
  }));
  let imageRequests = 0;
  let localRequests = 0;
  await page.route("**/api/vision/observe", (route) => {
    localRequests += 1;
    return route.fulfill({ json: { description: "ローカルの合成画面", visibility: "visible" } });
  });
  await page.route("**/api/vision/observe/external", (route) => {
    imageRequests += 1;
    expect(route.request().headers()["x-image-consent"]).toBe("explicit-v1");
    expect(route.request().headers()["content-type"]).toBe("image/jpeg");
    expect(route.request().postDataBuffer()?.subarray(0, 2)).toEqual(Buffer.from([0xff, 0xd8]));
    return route.fulfill({ json: {
      description: "外部経由の合成画面", visibility: "visible",
      details: [{ kind: "layout", region: "left", detail: "展示資料の見出し" }],
    } });
  });
  await page.goto("/");
  await page.locator("#vision-open").click();
  expect(await page.evaluate(() => window.displayFixture.opens)).toBe(0);
  await page.locator("#vision-display").click();
  const preview = page.locator("#vision-preview");
  await expect(preview).toBeVisible();
  expect(await preview.evaluate(async (element: HTMLImageElement) => {
    await element.decode();
    return [element.naturalWidth, element.naturalHeight];
  })).toEqual([640, 360]);
  expect(await page.evaluate(() => ({
    audio: window.displayFixture.audio, state: window.displayFixture.track?.readyState,
  }))).toEqual({ audio: false, state: "ended" });
  expect(localRequests + imageRequests).toBe(0);

  const external = page.locator("#vision-external-observe");
  await page.locator("#vision-permissions > summary").click();
  await expect(external).toBeVisible();
  await expect(external).toBeDisabled();
  await page.locator("#vision-observe").click();
  await expect(page.locator("#vision-status")).toHaveText("ローカルの合成画面");
  expect(localRequests).toBe(1);
  expect(imageRequests).toBe(0);
  await page.locator("#vision-permissions > summary").click();
  await page.locator("#vision-external-row > summary").click();
  await page.locator("#vision-external-consent").check();
  await page.locator("#vision-external-row > summary").click();
  await expect(page.locator("#vision-external-consent")).not.toBeChecked();
  await expect(external).toBeDisabled();
  await page.locator("#vision-external-row > summary").click();
  await page.locator("#vision-external-consent").check();
  await external.click();
  await expect(page.locator("#vision-status")).toHaveText("OpenAIで確認：外部経由の合成画面");
  await expect(external).toBeDisabled();
  expect(imageRequests).toBe(1);
  const descriptionConsent = page.locator("#vision-openai-consent");
  await expect(descriptionConsent).not.toBeChecked();

  const input = page.getByRole("textbox", { name: "メッセージ" });
  const send = page.getByRole("button", { name: "送信", exact: true });
  async function sendAboutScreen() {
    const request = page.waitForRequest("**/api/dialogue/stream");
    await input.fill("この画面について教えて");
    await send.click();
    const outgoing = await request;
    expect(outgoing.headers()["x-adaptive-expected-provider"]).toBe("openai");
    return outgoing.postDataJSON();
  }
  await page.locator("#vision-close").click();
  expect((await sendAboutScreen()).visual_context).toBeUndefined();
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await page.locator("#vision-open").click();
  await page.locator("#vision-permissions > summary").click();
  await descriptionConsent.check();
  await page.locator("#vision-close").click();
  expect((await sendAboutScreen()).visual_context).toMatchObject({
    allow_openai_description: true,
    observation: {
      description: "外部経由の合成画面",
      details: [{ kind: "layout", region: "left", detail: "展示資料の見出し" }],
    },
  });
  await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
  await page.locator("#vision-open").click();
  await page.locator("#vision-clear").click();
  await expect(preview).toBeHidden();
  await expect(descriptionConsent).not.toBeChecked();
  await expect(external).toBeHidden();
});

test("closes a display grant that arrives after the tab is hidden", async ({ page }) => {
  await syntheticDisplay(page, true);
  await page.goto("/");
  await page.locator("#vision-open").click();
  await page.locator("#vision-display").click();
  await expect.poll(() => page.evaluate(() => window.displayFixture.opens)).toBe(1);
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    document.dispatchEvent(new Event("visibilitychange"));
    window.displayFixture.grant?.();
  });
  await expect.poll(() => page.evaluate(() => window.displayFixture.track?.readyState)).toBe("ended");
  await expect(page.locator("#vision-preview")).toBeHidden();
});
