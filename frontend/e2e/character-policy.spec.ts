import { expect, test } from "@playwright/test";

test("approves a scene-specific policy after a finalized turn, not before it", async ({ page }) => {
  const feedback = "普段は身振りを大きくしてほしいけど、真剣な相談のときは静かに聞いてほしい";
  await page.route("**/models/private/character.vrm", (route) => route.abort());
  await page.goto("/");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "接し方", exact: true }).click();
  await page.locator("#personalization-manual > summary").click();
  await page.getByLabel("毎回候補を確認し、保存した好みを使う").check();
  await page.keyboard.press("Escape");
  try {
    await page.getByRole("textbox", { name: "メッセージ" }).fill(feedback);
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await page.getByRole("tab", { name: "接し方", exact: true }).click();
    await page.locator("#personalization-manual > summary").click();
    const approvals = page.getByRole("button", { name: "この候補を承認", exact: true });
    await expect(approvals.first()).toBeVisible();
    const open = await page.request.get("/api/adaptation/policies");
    expect((await open.json()).consultation.motion).toBe("normal");
    for (let remaining = await approvals.count(); remaining > 0; remaining -= 1) {
      await approvals.first().click();
      await expect(approvals).toHaveCount(remaining - 1);
    }
    await page.locator("#settings-back").click();
    await page.locator("#reflection-policy summary").click();
    await expect(page.locator("#reflection-policy li").filter({ hasText: "相談： 動き：控えめ" })).toBeVisible();
    const saved = await page.request.get("/api/adaptation/policies");
    const policies = await saved.json();
    expect(policies.general.motion).toBe("more");
    expect(policies.consultation.motion).toBe("less");
    expect(policies.consultation.backchannel).toBe("less");
  } finally {
    const response = await page.request.get("/api/memories");
    const snapshot = await response.json() as { items: { id: string; content: string }[] };
    for (const item of snapshot.items) {
      if (feedback.includes(item.content)) {
        const deleted = await page.request.delete("/api/memories/" + item.id);
        expect(deleted.ok()).toBe(true);
      }
    }
  }
});
