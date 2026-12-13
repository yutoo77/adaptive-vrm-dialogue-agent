import { expect, test, type Page } from "@playwright/test";
import type { LearningConsentUpdate } from "../src/dialogue/types";

const PURPOSE = "shared_experience_dialogue";
const OFF = "1".repeat(32);
const ON = "2".repeat(32);
const REVOKED = "3".repeat(32);
const grant = (allowed: boolean, revision: string) => ({ available: true, allowed, revision });
const otherGrants = { memory: grant(false, "a".repeat(32)), adaptation: grant(false, "b".repeat(32)) };

async function openMemorySettings(page: Page): Promise<void> {
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
  await page.locator("[data-grant=shared-experience-dialogue-external]").click();
}

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
});

test("shared experience dialogue permission is a distinct versioned opt-in and can be revoked", async ({ page }) => {
  let shared = grant(false, OFF);
  const changes: LearningConsentUpdate[] = [];
  await page.route("**/api/learning-consents", async route => {
    if (route.request().method() === "PATCH") {
      const change = route.request().postDataJSON() as LearningConsentUpdate;
      changes.push(change);
      expect(change.purpose).toBe(PURPOSE);
      expect(change.expected_revision).toBe(shared.revision);
      shared = grant(change.allowed, change.allowed ? ON : REVOKED);
    }
    await route.fulfill({ json: { ...otherGrants, [PURPOSE]: shared } });
  });
  await page.goto("/");
  await openMemorySettings(page);
  const consent = page.locator("#shared-experience-dialogue-external");
  await expect(consent).toBeEnabled();
  await expect(consent).not.toBeChecked();
  await expect(page.locator("#shared-experience-dialogue-boundary")).toContainText("通常・上位モデル");
  await expect(page.locator("#auto-memory-external")).not.toBeChecked();
  await consent.check();
  await expect(consent).toBeEnabled();
  await expect(consent).toBeChecked();
  await expect(page.locator("#auto-memory-external")).not.toBeChecked();
  expect(changes).toEqual([{ purpose: PURPOSE, allowed: true, expected_revision: OFF }]);

  await page.reload();
  await openMemorySettings(page);
  await expect(consent).toBeChecked();
  await page.locator("#settings-back").click();
  await page.locator("#use-persistent-memory").uncheck();
  await page.locator("[data-grant=shared-experience-dialogue-external]").click();
  await expect(consent).toBeChecked();
  await expect(consent).toBeEnabled();
  await consent.uncheck();
  await expect(consent).not.toBeChecked();
  await expect(consent).toBeDisabled();
  expect(changes).toEqual([
    { purpose: PURPOSE, allowed: true, expected_revision: OFF },
    { purpose: PURPOSE, allowed: false, expected_revision: ON },
  ]);
});

test("a rejected withdrawal excludes memory on new OpenAI-bound turns without changing the saved setting", async ({ page }) => {
  // Display-only provider fixture. No request is sent to OpenAI.
  await page.route("**/api/health", async route => {
    const real = await route.fetch();
    await route.fulfill({ response: real, json: { ...await real.json(), provider: "openai" } });
  });
  await page.route("**/api/dialogue/stream", route => route.fulfill({ status: 503, json: {
    detail: "このテストでは外部へ送信しません。",
  } }));
  let rejectedWrite = false;
  let releaseRead!: () => void;
  const afterConflict = new Promise<void>(resolve => { releaseRead = resolve; });
  await page.route("**/api/learning-consents", async route => {
    if (route.request().method() === "PATCH") {
      rejectedWrite = true;
      return route.fulfill({ status: 409, json: { detail: "learning_consent_changed" } });
    }
    if (rejectedWrite) await afterConflict;
    return route.fulfill({ json: { ...otherGrants, [PURPOSE]: grant(true, ON) } });
  });

  await page.goto("/");
  await openMemorySettings(page);
  const consent = page.locator("#shared-experience-dialogue-external");
  await expect(consent).toBeChecked();
  // An immediate conflict can restore the saved toggle before uncheck() returns.
  // Verify the actual withdrawal request, rejected response and subsequent payload.
  const rejected = page.waitForResponse(response => response.request().method() === "PATCH"
    && response.url().endsWith("/api/learning-consents"));
  await consent.click();
  const conflict = await rejected;
  expect(conflict.request().postDataJSON()).toMatchObject({ purpose: PURPOSE, allowed: false, expected_revision: ON });
  expect(conflict.status()).toBe(409);
  const note = page.locator("#shared-experience-dialogue-consent-note");
  try {
    await expect(note).toHaveText("取り消しを確認できません。 このタブではOpenAIの返答に記憶を使いません。");
  } finally {
    releaseRead();
  }
  await expect(consent).toBeChecked();
  await expect(note).toHaveText("このタブではOpenAIの返答に記憶を使いません。");
  await expect(page.locator("[data-paper-view=shared-experience-dialogue-external] [data-current]"))
    .toHaveText("許可が残っています");
  await expect(page.locator("#use-persistent-memory")).toBeChecked();
  await page.keyboard.press("Escape");
  const dispatched = page.waitForRequest(request => request.url().endsWith("/api/dialogue/stream"));
  await page.getByRole("textbox", { name: "メッセージ", exact: true }).fill("架空の会話を続ける。");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  const payload = (await dispatched).postDataJSON() as Record<string, unknown>;
  expect(payload.use_persistent_memory).toBe(false);
  expect(Object.keys(payload).some(key => key.includes(PURPOSE))).toBe(false);
});

test("older or malformed consent snapshots do not grant shared experience dialogue permission", async ({ page }) => {
  for (const shared of [undefined, { allowed: true, available: true, revision: "invalid" }]) {
    await page.route("**/api/learning-consents", route => route.fulfill({ json: {
      ...otherGrants, memory: grant(true, "a".repeat(32)), [PURPOSE]: shared,
    } }));
    await page.goto("/");
    await openMemorySettings(page);
    await expect(page.locator("#auto-memory-external")).toBeChecked();
    const consent = page.locator("#shared-experience-dialogue-external");
    await expect(consent).not.toBeChecked();
    await expect(consent).toBeDisabled();
    await page.unroute("**/api/learning-consents");
  }
});
