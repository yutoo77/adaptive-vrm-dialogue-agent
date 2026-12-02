import { expect, test } from "@playwright/test";

test("connection checks resolve before the optional default model is requested", async ({ page }) => {
  let releaseHealth!: () => void;
  const pendingHealth = new Promise<void>((resolve) => { releaseHealth = resolve; });
  let releaseModel!: () => void;
  const pendingModel = new Promise<void>((resolve) => { releaseModel = resolve; });
  let healthRequested = false;
  let modelRequested = false;
  await page.route("**/api/health", async (route) => {
    healthRequested = true;
    await pendingHealth;
    await route.continue();
  });
  await page.route("**/models/private/character.vrm", async (route) => {
    modelRequested = true;
    await pendingModel;
    await route.fulfill({ status: 404, body: "" });
  });
  try {
    await page.goto("/");
    await expect.poll(() => healthRequested).toBe(true);
    // The user can draft during the probe, but may not send until the Core is ready.
    const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
    await input.fill("こんにちは");
    await expect(page.getByRole("button", { name: "送信", exact: true })).toBeDisabled();
    expect(modelRequested).toBe(false);
    releaseHealth();
    await expect.poll(() => modelRequested).toBe(true);
    await expect(page.locator("#dialogue-provider")).toHaveText("定型応答");
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect(page.locator("#dialogue-log .is-assistant:not(.is-streaming)").last()).toBeAttached();
  } finally {
    releaseHealth();
    releaseModel();
  }
  await expect(page.locator("#model-status")).toContainText("未設定");
});

test("a manual model choice takes precedence over pending automatic loading", async ({ page }) => {
  let releaseHealth!: () => void;
  const pendingHealth = new Promise<void>((resolve) => { releaseHealth = resolve; });
  let defaultRequested = false;
  await page.route("**/api/health", async (route) => {
    await pendingHealth;
    await route.continue();
  });
  await page.route("**/models/private/character.vrm", (route) => {
    defaultRequested = true;
    return route.fulfill({ status: 404, body: "" });
  });
  try {
    await page.goto("/");
    // Test the load generation, not recognition quality. No user model is bundled.
    await page.locator("#model-file").setInputFiles({
      name: "synthetic-invalid.vrm", mimeType: "model/gltf-binary", buffer: Buffer.from("invalid fixture"),
    });
    releaseHealth();
    const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
    await input.fill("こんばんは");
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect(page.locator("#dialogue-log .is-assistant:not(.is-streaming)").last()).toBeAttached();
    expect(defaultRequested).toBe(false);
  } finally {
    releaseHealth();
  }
});
