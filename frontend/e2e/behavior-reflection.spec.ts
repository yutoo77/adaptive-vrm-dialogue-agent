import { expect, test } from "@playwright/test";

const API = "**/api/dialogue/sessions/*/behavior-reflection";
const evidenceId = "e".repeat(32), hypothesisId = "a".repeat(32), policyId = "b".repeat(32);
const scope = { scene: "learning", facet: "explanation" } as const;
const evidence = { id: evidenceId, ...scope, observed: "具体例から", valuation: "この振る舞いを支持" };
const observation = { ...evidence, quote: "さっきの具体例から入る説明で理解できた。" };
const hypothesis = { id: hypothesisId, ...scope, current: "指定なし", proposed: "具体例から", status: "pending",
  support: ["具体例から：この振る舞いを支持"], opposition: [], uncertainty: "行動が原因かは未確認です。" };
const policy = { id: policyId, ...scope, value: "具体例から", enabled: true, revisable: true, has_previous: true };

test("changes behavior only through deliberate review in settings and can roll it back", async ({ page }) => {
  const commands: object[] = [];
  let reads = 0;
  let enabled = false, saved = false, rolledBack = false;
  let review: "pending" | "held" | "approved" | null = null;
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
  await page.route(API, async (route) => {
    if (route.request().method() === "GET") reads += 1;
    else {
      const body = route.request().postDataJSON() as { action: string };
      commands.push(body);
      if (body.action === "enable") enabled = true;
      if (body.action === "disable") enabled = false;
      if (body.action === "save_evidence") saved = true;
      if (body.action === "reflect") review = "pending";
      if (body.action === "hold") review = "held";
      if (body.action === "approve") review = "approved";
      if (body.action === "rollback") rolledBack = true;
    }
    await route.fulfill({ json: {
      enabled,
      observations: enabled && !saved ? [observation] : [],
      evidence: saved ? [evidence] : [],
      hypotheses: review && enabled ? [{ ...hypothesis, status: review }] : [],
      policies: review === "approved" ? [{ ...policy, enabled: !rolledBack, revisable: !rolledBack }] : [],
    } });
  });

  await page.goto("/");
  const panel = page.locator("#behavior-reflection-panel");
  await expect(panel).toBeHidden();
  expect(reads).toBe(0);
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
  await panel.locator(":scope > summary").click();
  const control = (name: string) => panel.getByRole("button", { name, exact: true });
  await expect(control("この会話で記録する")).toBeVisible();
  expect(commands).toEqual([]);

  await control("この会話で記録する").click();
  await expect(panel.getByText(`発言：「${observation.quote}」`)).toBeVisible();
  await expect(control("この方針を承認")).toHaveCount(0);
  await control("根拠を保存").click();
  await expect(panel.getByText(`発言：「${observation.quote}」`)).toHaveCount(0);
  await expect(panel.getByRole("heading", { name: "保存した根拠" })).toBeVisible();
  await control("保存した根拠を振り返る").click();
  await expect(panel.getByText("反対の根拠：なし")).toBeVisible();
  await expect(panel.getByText("まだ分からない点：行動が原因かは未確認です。")).toBeVisible();
  await control("保留する").click();
  await expect(panel.getByText("学習：説明の進め方 ／ 保留中")).toBeVisible();
  await expect(panel.getByRole("heading", { name: "承認した方針" })).toHaveCount(0);
  await control("この方針を承認").click();
  await expect(panel.getByRole("heading", { name: "承認した方針" })).toBeVisible();
  await control("この方針を取り消す").click();
  await expect(panel.getByText("学習：説明の進め方 ／ 具体例から（使用停止）")).toBeVisible();
  await control("一時記録を停止").click();
  await expect(panel.getByRole("heading", { name: "保存した根拠" })).toBeVisible();
  await expect(control("保存した根拠を振り返る")).toHaveCount(0);
  expect(commands).toEqual([
    { action: "enable" }, { action: "save_evidence", target_id: evidenceId }, { action: "reflect" },
    { action: "hold", target_id: hypothesisId }, { action: "approve", target_id: hypothesisId },
    { action: "rollback", target_id: policyId }, { action: "disable" },
  ]);
});
