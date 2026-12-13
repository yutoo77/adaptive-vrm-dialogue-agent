import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.addInitScript(() => {
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", { configurable: true, value: async () => {
      const root = document.documentElement;
      root.dataset["testMicrophoneRequests"] = String(Number(root.dataset["testMicrophoneRequests"] ?? 0) + 1);
      throw new DOMException("This recovery test must not record", "NotAllowedError");
    } });
  });
});

test("one transient invalid health response recovers automatically without recording", async ({ page }) => {
  let requests = 0;
  await page.route("**/api/transcription/health", async route => {
    requests++;
    if (requests === 1) await route.fulfill({ contentType: "text/html", body: "<html>starting</html>" });
    else await route.continue();
  });
  await page.goto("/");
  await expect(page.getByRole("button", { name: "音声で入力", exact: true })).toBeEnabled();
  expect(requests).toBe(2);
  await expect(page.locator("html")).not.toHaveAttribute("data-test-microphone-requests");
  await expect(page.locator("#dialogue-input")).toBeEnabled();
});

test("manual reconnection preserves the dialogue draft and preferences cannot bypass failed health", async ({ page }) => {
  let healthy = false;
  let requests = 0;
  await page.route("**/api/transcription/health", async route => {
    requests++;
    if (!healthy) await route.fulfill({ json: { status: "ready", unexpected: "test-only" } });
    else await route.continue();
  });
  await page.goto("/");
  await page.locator("#dialogue-input").fill("対話の下書きは残す");
  await expect(page.getByRole("button", { name: "音声入力に再接続", exact: true })).toBeEnabled();
  expect(requests).toBe(2);
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "音声", exact: true }).click();
  if (!await page.locator("#voice-auto-stop").isVisible()) await page.locator("#voice-tools > summary").click();
  await page.locator("#voice-auto-stop").uncheck();
  await expect(page.locator("#voice-input-status-message")).toContainText("想定した形式と異なります");
  await page.getByRole("button", { name: "設定を閉じる", exact: true }).click();
  await expect(page.getByRole("button", { name: "音声入力に再接続", exact: true })).toBeEnabled();
  healthy = true;
  await page.getByRole("button", { name: "音声入力に再接続", exact: true }).click();
  await expect(page.locator("html")).not.toHaveAttribute("data-test-microphone-requests");
  expect(requests).toBe(3);
  await expect(page.locator("#dialogue-input")).toHaveValue("対話の下書きは残す");
  await expect(page.getByRole("button", { name: "音声で入力", exact: true })).toBeEnabled();
});

test("input details retry only recognition, keep the draft and return to a live control", async ({ page }) => {
  let probes = 0;
  const catalog: string[] = [];
  page.on("request", request => {
    if (request.url().endsWith("/speech/voices")) catalog.push(request.url());
  });
  await page.route("**/api/transcription/health", route => ++probes < 3
    ? route.fulfill({ status: 503, json: { detail: { code: "unavailable", message: "音声入力の接続先を確認してください。" } } })
    : route.continue());
  await page.goto("/");
  const input = page.locator("#dialogue-input");
  await input.fill("まだ書いている途中");
  await page.getByRole("button", { name: "音声入力の詳細" }).press("Enter");
  await expect(page.locator("#voice-input-target")).toContainText("この端末");
  await page.locator("#voice-input-retry").press("Enter");
  await expect(page.locator("#voice-input-status-message")).toContainText("音声入力できます");
  await expect(page.locator("#voice-input-retry")).toBeHidden();
  expect(catalog).toEqual([]);
  expect(probes).toBe(3);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "音声で入力", exact: true })).toBeFocused();
  await expect(input).toHaveValue("まだ書いている途中");
  await expect(page.locator("html")).not.toHaveAttribute("data-test-microphone-requests");
});

test("when Core is offline, repair it first and return to the specific input failure", async ({ page }) => {
  let offline = true;
  await page.route("**/api/health", route => offline ? route.abort("connectionrefused") : route.continue());
  await page.route("**/api/transcription/health", route => route.abort("connectionrefused"));
  await page.goto("/");
  await expect(page.locator("#dialogue-reconnect")).toBeEnabled();
  await expect(page.locator("#voice-input-control")).toHaveAttribute("data-action", "retry");
  await expect(page.locator("#voice-input-status")).toBeHidden();
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-voice").click();
  await page.locator("#voice-tools > summary").press("Enter");
  await expect(page.locator("#voice-input-retry")).toBeHidden();
  await page.locator("#voice-input-core").press("Enter");
  offline = false;
  await page.locator("#settings-connection-reconnect").press("Enter");
  await expect(page.locator("#voice-input-control")).toBeEnabled();
  await page.locator("#settings-back").press("Enter");
  await expect(page.locator("#voice-input-retry")).toBeVisible();
  await expect(page.locator("#voice-input-retry")).toBeEnabled();
  await expect(page.locator("#voice-input-core")).toBeHidden();
  await expect(page.locator("html")).not.toHaveAttribute("data-test-microphone-requests");
});

test("a persistent local outage offers keyboard-accessible recovery at 320px", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.route("**/api/transcription/health", route => route.fulfill({ status: 503, json: { detail: {
    code: "unavailable", message: "音声入力の接続先を確認してください。",
  } } }));
  await page.goto("/");
  const retry = page.getByRole("button", { name: "音声入力に再接続", exact: true });
  await expect(retry).toBeEnabled();
  await retry.focus();
  await expect(retry).toBeFocused();
  await expect(page.locator("#voice-input-status-summary")).toContainText("再接続");
  await expect(retry).toHaveAccessibleDescription(/音声入力に接続できません.*再接続/u);
  expect(await retry.evaluate(button => getComputedStyle(button, "::after").display)).toBe("none");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await page.screenshot({ path: testInfo.outputPath("voice-reconnect-320.png"), fullPage: true });
  const details = page.getByRole("button", { name: "音声入力の詳細" });
  await details.press("Enter");
  await expect(page.locator("#voice-input-status-message")).toBeVisible();
  await expect(page.locator("#voice-auto-stop")).toBeVisible();
  await expect(page.locator("#voice-tuning")).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(details).toBeFocused();
  await expect(page.locator("#dialogue-input")).toBeEnabled();
  await expect(page.locator("html")).not.toHaveAttribute("data-test-microphone-requests");
});
