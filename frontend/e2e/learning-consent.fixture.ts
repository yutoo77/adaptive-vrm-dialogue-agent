import { randomUUID } from "node:crypto";
import type { Page } from "@playwright/test";
import type { LearningConsent, LearningConsentUpdate, LearningPurpose } from "../src/dialogue/types";

export async function chooseMode(page: Page, mode: "auto" | "manual"): Promise<void> {
  await page.locator("[data-paper-go=mode]").click();
  await page.locator(`[data-memory-mode=${mode}]`).click();
  await page.locator("#settings-back").click();
}

export async function stubLearningConsentStore(page: Page): Promise<void> {
  const revision = () => randomUUID().replaceAll("-", "");
  const initial = () => ({ available: true, allowed: false, revision: revision() });
  const grants: Record<LearningPurpose, LearningConsent> = {
    memory: initial(), adaptation: initial(), shared_experience_dialogue: initial(),
  };
  await page.route("**/api/learning-consents", async route => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: grants });
      return;
    }
    const update = route.request().postDataJSON() as LearningConsentUpdate;
    const current = grants[update.purpose];
    if (route.request().method() !== "PATCH" || !current || update.expected_revision !== current.revision) {
      await route.fulfill({ status: 409, json: { detail: "learning_consent_changed" } });
      return;
    }
    grants[update.purpose] = { ...current, allowed: update.allowed, revision: revision() };
    await route.fulfill({ json: grants });
  });
}
