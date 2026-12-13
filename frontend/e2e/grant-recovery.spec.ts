import { expect, test, type Page } from "@playwright/test";
import type { LearningConsentUpdate } from "../src/dialogue/types";
import { chooseMode } from "./learning-consent.fixture";

const snapshot = () => ({
  memory: { available: true, allowed: true, revision: "a".repeat(32) },
  adaptation: { available: true, allowed: true, revision: "b".repeat(32) },
  shared_experience_dialogue: { available: true, allowed: false, revision: "c".repeat(32) },
});

async function openTransfers(page: Page): Promise<void> {
  await page.locator("#settings-open").click();
  await page.locator("#settings-transfers").click();
}

test.beforeEach(async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
});

test("a single standing grant can be withdrawn while the processor is unavailable", async ({ page }) => {
  const grants = snapshot();
  const writes: LearningConsentUpdate[] = [];
  let configured = false;
  await page.route("**/api/health", async route => {
    const real = await route.fetch();
    await route.fulfill({ response: real, json: {
      ...await real.json(), semantic_memory_configured: configured, semantic_adaptation_configured: configured,
    } });
  });
  await page.route("**/api/learning-consents", async route => {
    if (route.request().method() === "PATCH") {
      writes.push(route.request().postDataJSON());
      grants.memory = { ...grants.memory, allowed: false, revision: "d".repeat(32) };
    }
    await route.fulfill({ json: grants });
  });
  const turns: unknown[] = [];
  await page.route("**/api/dialogue/stream", async route => {
    turns.push(route.request().postDataJSON());
    await route.abort("blockedbyclient");
  });
  const memory = page.locator("[data-purpose=auto-memory-external]");
  const other = page.locator("[data-purpose=auto-adaptation-external]");
  const control = page.locator("#auto-memory-external");
  await page.goto("/");
  await openTransfers(page);
  await expect(memory).toHaveAttribute("data-permission", "granted");
  await expect(memory).toHaveAttribute("data-availability", "unconfigured");
  await expect(other).toHaveAttribute("data-permission", "granted");
  await memory.click();
  await expect(control).toBeVisible();
  await expect(control).toBeChecked();
  await expect(control).toBeEnabled();
  await expect(page.locator("#auto-adaptation-external")).toBeHidden();
  await page.locator("#settings-back").click();
  await expect(memory).toBeFocused();
  await page.locator("#settings-close").click();
  expect([writes.length, turns.length]).toEqual([0, 0]);

  await openTransfers(page);
  await memory.click();
  await control.uncheck();
  await expect(memory).toHaveAttribute("data-permission", "denied");
  await expect(control).toBeDisabled();
  await expect(other).toHaveAttribute("data-permission", "granted");
  configured = true;
  await page.reload();
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-memory").click();
  await chooseMode(page, "auto");
  const link = page.locator("[data-grant=auto-memory-external]");
  await expect(link).toHaveAttribute("data-permission", "denied");
  await link.click();
  await expect(control).not.toBeChecked();
  await expect(control).toBeEnabled();
  await page.locator("#settings-back").click();
  await expect(link).toBeFocused();
  await page.locator("#settings-back").click();
  await page.locator("#settings-tab-personalization").click();
  await page.locator("#policy-learning > summary").click();
  await page.locator("#auto-learn-adaptation").check();
  await expect(other).toHaveAttribute("data-availability", "ready");
  await page.locator("#settings-close").click();
  expect(turns).toHaveLength(0);
  await page.locator("#dialogue-input").fill("架空の旅行日記について話そう。");
  await page.locator("#dialogue-submit").click();
  await expect.poll(() => turns.length).toBe(1);
  expect(turns[0]).toMatchObject({
    auto_learn_memory: true, auto_memory_external: false,
    auto_adaptation_external: true, adaptation_consent_revision: snapshot().adaptation.revision,
  });
  expect(turns[0]).not.toHaveProperty("memory_consent_revision");
  expect(writes).toEqual([{ purpose: "memory", allowed: false, expected_revision: snapshot().memory.revision }]);
});

test("a failed read and an unconfirmed write are never shown as a successful withdrawal", async ({ page }) => {
  let reachable = false;
  let writes = 0;
  const memory = page.locator("[data-purpose=auto-memory-external]");
  const control = page.locator("#auto-memory-external");
  await page.route("**/api/learning-consents", async route => {
    if (route.request().method() === "PATCH") {
      writes++;
      reachable = false;
    }
    if (!reachable) return route.fulfill({ status: 503 });
    await route.fulfill({ json: snapshot() });
  });
  await page.goto("/");
  await openTransfers(page);
  await expect(memory).toHaveAttribute("data-permission", "error");
  await expect(memory).toHaveAttribute("data-allowed", "unknown");
  await memory.click();
  await expect(control).toBeDisabled();
  await expect(page.locator("#semantic-memory-consent-note")).toContainText("取得できません");
  expect(writes).toBe(0);

  reachable = true;
  await page.reload();
  await openTransfers(page);
  await expect(memory).toHaveAttribute("data-permission", "granted");
  await memory.click();
  await control.click();
  await expect(page.locator("#semantic-memory-consent-note")).toContainText("取り消しを確認できません");
  await expect(memory).toHaveAttribute("data-permission", "error");
  await expect(control).toBeDisabled();
  expect(writes).toBe(1);
  reachable = true;
  await page.reload();
  await openTransfers(page);
  await expect(memory).toHaveAttribute("data-permission", "granted");
  expect(writes).toBe(1);
});

for (const committed of [true, false]) {
  test(`recover a withdrawal on the same paper when ${committed ? "only the response was lost" : "the request never reached Core"}`, async ({ page }) => {
    const grants = snapshot();
    const other = { ...grants.adaptation };
    const writes: LearningConsentUpdate[] = [];
    const turns: Record<string, unknown>[] = [];
    const control = page.locator("#auto-memory-external");
    const entry = page.locator("[data-purpose=auto-memory-external]");
    const leaf = page.locator("[data-paper-view=auto-memory-external]");
    const retry = leaf.locator("[data-recovery]");
    const status = leaf.locator("#semantic-memory-consent-note");
    let online = true;
    let attempts = 0;
    await page.setViewportSize(committed ? { width: 390, height: 480 } : { width: 320, height: 375 });
    await page.addInitScript(() => {
      localStorage.setItem("adaptive.everyday-settings.v1", JSON.stringify({
        "#auto-learn-memory": true, "#auto-learn-adaptation": true, "#use-persistent-memory": true,
      }));
    });
    await page.route("**/api/health", async route => {
      const real = await route.fetch();
      await route.fulfill({ response: real, json: {
        ...await real.json(), semantic_memory_configured: true, semantic_adaptation_configured: true,
      } });
    });
    await page.route("**/api/learning-consents", async route => {
      if (route.request().method() === "PATCH") {
        writes.push(route.request().postDataJSON());
        if (committed) grants.memory = { allowed: false, available: true, revision: "d".repeat(32) };
        online = false;
        return route.abort("connectionreset");
      }
      attempts++;
      if (!online) return route.fulfill({ status: 503 });
      return route.fulfill({ json: grants });
    });
    await page.route("**/api/dialogue/stream", route => {
      turns.push(route.request().postDataJSON());
      return route.abort("blockedbyclient");
    });

    await page.goto("/");
    if (!await page.locator("#settings-open").isVisible()) await page.locator("#room-menu").click();
    await openTransfers(page);
    await expect(page.locator("[data-purpose=dialogue-provider] small")).toHaveText("端末内");
    await expect(page.locator(".purpose-destination")).toContainText("OpenAI");
    await entry.click();
    await expect(control).toBeChecked();
    await control.click();
    await expect(entry).toHaveAttribute("data-allowed", "unknown");
    await expect(status).toContainText("取り消しを確認できません");
    await expect(status).toHaveText("取り消しを確認できません。 このタブではこの送信を停止中です。");
    await expect(status).toHaveAttribute("role", "status");
    await expect(retry).toHaveText("許可状況を確認");
    await expect(leaf.locator(".grant-destination")).toBeInViewport({ ratio: 1 });
    await expect(retry).toBeInViewport({ ratio: 1 });
    expect(await leaf.evaluate(view => {
      const y = (selector: string) => view.querySelector(selector)!.getBoundingClientRect().top;
      return y("[role=status]") < y("[data-recovery]") && y("[data-recovery]") < y(".grant-info");
    })).toBe(true);
    await expect(control).toBeDisabled();
    await expect(control).toBeHidden();
    await expect.poll(() => attempts).toBeGreaterThanOrEqual(2);
    const previous = attempts;
    online = true;
    await retry.press("Enter");
    await expect.poll(() => attempts).toBe(previous + 1);
    await expect(leaf).toBeVisible();
    await expect(retry).toBeHidden();
    await expect(entry).toHaveAttribute("data-allowed", String(!committed));
    await expect(control).toBeChecked({ checked: !committed });
    await expect(control).toBeEnabled();
    await expect(leaf.locator(".grant-destination")).toBeFocused();
    await expect(status).not.toContainText("取り消しを確認できません");
    await expect(leaf.locator(".grant-info")).toContainText("ここで取り消すまで有効（従量課金）");
    if (committed) {
      await expect(entry).toHaveAttribute("data-permission", "denied");
      await expect(leaf.locator("[data-current]")).toHaveText("未許可");
      await expect(status).not.toContainText("停止中");
    } else {
      await expect(leaf.locator("[data-current]")).toHaveText("許可が残っています");
      await expect(status).toHaveText("このタブではこの送信を停止中です。");
      await expect(leaf.locator(".grant-action")).toHaveText("もう一度取り消す");
    }
    await page.locator("#settings-back").click();
    await expect(entry).toBeFocused();
    await expect(page.locator("[data-purpose=auto-adaptation-external]")).toHaveAttribute("data-permission", "granted");
    await page.locator("#settings-close").click();
    await page.setViewportSize({ width: 1280, height: 800 });
    if (!await page.locator("#dialogue-input").isVisible()) await page.locator("#keyboard-toggle").click();
    await page.locator("#dialogue-input").fill("架空の旅について");
    await page.locator("#dialogue-submit").click();
    await expect.poll(() => turns.length).toBe(1);
    expect(turns[0]).toMatchObject({
      auto_memory_external: false, auto_adaptation_external: true, adaptation_consent_revision: other.revision,
    });
    expect(turns[0]).not.toHaveProperty("memory_consent_revision");

    await page.reload();
    await openTransfers(page);
    await expect(entry).toHaveAttribute("data-permission", committed ? "denied" : "granted");
    await expect(page.locator("[data-purpose=auto-adaptation-external]")).toHaveAttribute("data-permission", "granted");
    expect(grants.adaptation).toEqual(other);
    expect(writes).toEqual([{ purpose: "memory", allowed: false, expected_revision: snapshot().memory.revision }]);
  });
}
