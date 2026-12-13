import { expect, test } from "@playwright/test";

const API = "**/api/dialogue/sessions/*/behavior-reflection";
const evidenceId = "e".repeat(32), hypothesisId = "a".repeat(32), policyId = "b".repeat(32);
const scope = { scene: "learning", facet: "explanation" } as const;
const evidence = { id: evidenceId, ...scope, observed: "具体例から", valuation: "この振る舞いを支持" };
const observation = { ...evidence, quote: "さっきの具体例から入る説明で理解できた。" };
const hypothesis = { id: hypothesisId, ...scope, current: "指定なし", proposed: "具体例から", status: "pending",
  support: ["具体例から：この振る舞いを支持"], opposition: [], uncertainty: "行動が原因かは未確認です。" };
const policy = { id: policyId, ...scope, value: "具体例から", enabled: true, revisable: true, has_previous: true,
  support_count: 1, tentative_support_count: 0 };

for (const available of [true, false]) {
  test(`after rollback read the current adjustment without guessing its lineage (readable: ${available})`, async ({ page }) => {
    const rate = { ...policy, facet: "speech_rate", value: "少しゆっくり",
      ...(available ? { previous_value: "既定" } : {}) };
    let writes = 0;
    let rereads = 0;
    await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
    await page.route(API, async route => {
      const write = route.request().method() === "POST";
      if (write) {
        expect(route.request().postDataJSON()).toEqual({ action: "rollback", target_id: policyId });
        writes++;
      } else if (writes) {
        rereads++;
        if (!available && rereads === 1) return route.fulfill({ status: 503 });
      }
      // Another client can change the same facet between the mutation and the read.
      const current = write ? { ...rate, id: "c".repeat(32), value: "既定" }
        : writes ? { ...rate, id: "d".repeat(32), value: "少し速め" } : rate;
      await route.fulfill({ json: {
        enabled: false, observations: [], evidence: [], hypotheses: [], policies: [current],
      } });
    });

    await page.goto("/");
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await page.getByRole("tab", { name: "接し方", exact: true }).click();
    const policies = page.locator("#behavior-policies");
    const entry = policies.locator("summary").first();
    await expect(entry).toContainText("少しゆっくり話す");
    await entry.press("Enter");
    const open = policies.getByRole("button", { name: available ? "前の速さに戻す" : "この調整を解除" });
    await open.click();
    await expect(page.locator(".policy-cap h3")).toHaveText("勉強のときの話す速さ");
    await expect(page.locator("#policy-learning > summary")).toBeHidden();
    if (available) {
      await expect(policies.locator(".policy-comparison")).toHaveText(["今少しゆっくり", "戻すと設定どおりの速さ"]);
    } else {
      await expect(policies.locator(".policy-comparison")).toHaveCount(0);
      await expect(policies.getByText("解除後の速さはまだ分かりません。")).toBeVisible();
    }
    await page.keyboard.press("Escape");
    await expect(open).toBeFocused();
    expect(writes).toBe(0);
    await open.click();
    await policies.getByRole("button", { name: available ? "元に戻す" : "解除する", exact: true }).click();
    await expect.poll(() => rereads, { timeout: 4000 }).toBe(1);
    const status = page.locator("#behavior-reflection-status");
    await expect(status).toBeVisible();
    if (available) {
      await expect(entry).toContainText("少し速めに話す");
      await expect(status).toHaveText("調整を解除しました。");
    } else {
      await expect(policies).toBeEmpty();
      await expect(status).toHaveText("調整を解除しました。現在の調整を取得できませんでした。");
      await page.getByRole("button", { name: "再確認", exact: true }).click();
      await expect(status).toHaveText("現在の調整を確認しました。");
      await expect(entry).toContainText("少し速めに話す");
      expect(rereads).toBe(2);
    }
    expect(writes).toBe(1);
  });
}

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
      if (body.action === "delete_evidence") saved = false;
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
  const panel = page.locator("#settings-personalization");
  await expect(panel).toBeHidden();
  expect(reads).toBe(0);
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "接し方", exact: true }).click();
  const control = (name: string) => panel.getByRole("button", { name, exact: true });
  await expect(control("この会話で記録する")).toBeHidden();
  await panel.locator("#personalization-manual > summary").click();
  await panel.locator("#manual-behavior-panel > summary").click();
  await expect(control("この会話で記録する")).toBeVisible();
  expect(commands).toEqual([]);

  await control("この会話で記録する").click();
  await expect(panel.getByText(`発言：「${observation.quote}」`)).toBeVisible();
  await expect(control("この方針を承認")).toHaveCount(0);
  await control("この感想を保存").click();
  await expect(panel.getByText(`発言：「${observation.quote}」`)).toHaveCount(0);
  await expect(panel.getByRole("heading", { name: "保存した感想" })).toBeVisible();
  await page.locator("#settings-back").click();
  await control("保存した感想から候補を作る").click();
  await expect(panel.getByText("反対の根拠：なし")).toBeVisible();
  await expect(panel.getByText("まだ分からない点：行動が原因かは未確認です。")).toBeVisible();
  await control("保留する").click();
  await expect(panel.getByText("学習：説明の進め方 ／ 保留中")).toBeVisible();
  const current = panel.locator("#behavior-policies");
  await expect(current).toBeEmpty();
  await control("この方針を承認").click();
  const summary = current.locator(".learned-actions > summary");
  await expect(summary).toHaveCount(1);
  await page.locator("#settings-back").click();
  await page.locator("#settings-back").click();
  await page.locator("#settings-back").click();
  await expect(summary.getByText("勉強のとき")).toBeVisible();
  await expect(summary.getByText("具体例から始める")).toBeVisible();
  await expect(control("この調整を解除")).toBeHidden();
  await expect(panel.locator("#policy-use-status")).toHaveText("会話での利用はオフ");
  await expect(panel.locator("#auto-learn-behavior")).toBeHidden();
  await panel.locator("#policy-learning > summary").click();
  await panel.locator("#auto-learn-behavior").check();
  await expect(panel.locator("#policy-use-status")).toHaveText("場面に応じて参照");
  await panel.locator("[data-grant=auto-adaptation-external]").click();
  await expect(page.locator("#auto-adaptation-external")).toBeDisabled();
  await expect(page.locator("#semantic-adaptation-consent-note")).toContainText("今の接続では");
  await page.locator("#settings-back").click();
  await expect(panel.locator("[data-grant=auto-adaptation-external]")).toBeFocused();
  await page.locator("#settings-back").click();
  await summary.click();
  await current.locator(".policy-source > summary").click();
  await expect(current.getByText("きっかけになった感想 1件")).toBeVisible();
  await page.keyboard.press("Escape");
  await control("この調整を解除").click();
  await expect(current.getByText("解除後の説明の進め方はまだ分かりません。")).toBeVisible();
  await page.locator(".policy-cap button").click();
  await page.locator(".policy-cap button").click();
  await expect(summary).toBeFocused();
  await summary.click();
  await expect(control("解除する")).toBeHidden();
  await control("この調整を解除").click();
  await control("やめる").click();
  expect(commands.some((entry) => "action" in entry && entry.action === "rollback")).toBe(false);
  await control("この調整を解除").click();
  await control("解除する").click();
  await expect(current).toBeEmpty();
  await expect(panel.locator("#behavior-reflection-status")).toHaveText("調整を解除しました。");
  await panel.locator("#behavior-reflection-panel > summary").click();
  const inactive = panel.locator("#behavior-reflection-current section").filter({ hasText: "利用停止中" });
  await expect(inactive.getByText("勉強のときは具体例から始める")).toBeVisible();
  await page.locator("#settings-back").click();
  await panel.locator("#personalization-manual > summary").click();
  await panel.locator("#manual-behavior-panel > summary").click();
  await control("一時記録を停止").click();
  await expect(control("この会話で記録する")).toBeVisible();
  await page.locator("#settings-back").click();
  await page.locator("#settings-back").click();
  await panel.locator("#behavior-reflection-panel > summary").click();
  await expect(panel.getByRole("heading", { name: "保存した感想" })).toBeVisible();
  await expect(control("保存した感想から候補を作る")).toHaveCount(0);
  await control("この感想を削除").click();
  await expect(page.locator(".policy-cap h3")).toHaveText("感想を削除");
  await expect(panel.locator("#policy-learning > summary")).toBeHidden();
  await control("やめる").click();
  await expect(panel.getByRole("heading", { name: "保存した感想" })).toBeVisible();
  await control("この感想を削除").click();
  await control("削除").click();
  await expect(panel.locator("#behavior-reflection-status")).toHaveText("感想を削除しました。");
  await expect(panel.getByRole("heading", { name: "保存した感想" })).toHaveCount(0);
  expect(commands).toEqual([
    { action: "enable" }, { action: "save_evidence", target_id: evidenceId }, { action: "reflect" },
    { action: "hold", target_id: hypothesisId }, { action: "approve", target_id: hypothesisId },
    { action: "rollback", target_id: policyId }, { action: "disable" },
    { action: "delete_evidence", target_id: evidenceId },
  ]);
});

test("on a phone, a saved wish links directly to its own editor without opening evidence or changing it", async ({ page }) => {
  const id = "2".repeat(32);
  const text = "接し方：学習では身近な具体例から入り、必要なら短く原則につなげる。";
  const stamp = "2026-10-03T09:30:00Z";
  let writes = 0;
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.route("**/api/memories", route => route.fulfill({ json: {
    items: [{ id, content: text, revision: 3, enabled: true, kind: "semantic", facet: "preference", source: "manual",
      created_at: stamp, updated_at: stamp, use_count: 0, automatic_evidence: {
        origin: "owner_adaptation", signals: [{ quote: "勉強の説明は先に例から入ってほしい", recorded_at: stamp }],
      } }], total: 1,
  } }));
  page.on("request", req => {
    if (req.url().endsWith("/api/memories/" + id) && req.method() !== "GET") writes++;
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "接し方", exact: true }).click();
  const summary = page.locator("#owner-preferences .wish-actions > summary");
  await expect(summary.getByText("身近な例から始める")).toBeVisible();
  const quote = page.locator("#owner-preferences blockquote");
  await expect(quote).toBeHidden();
  await summary.click();
  await page.locator("#owner-preferences .policy-source > summary").click();
  await expect(quote).toHaveText("勉強の説明は先に例から入ってほしい");
  await expect(quote).toBeVisible();
  await expect(page.locator("#owner-preferences .policy-source p")).toContainText("学習では身近な具体例から");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "会話で希望を変えるには" }).click();
  await expect(page.locator("#auto-learn-adaptation")).toBeFocused();
  await page.locator("#auto-learn-adaptation").check();
  await page.locator("#settings-back").click();
  await summary.click();
  await expect(page.locator(".wish-hint")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.locator("#policy-learning > summary").click();
  await page.locator("#auto-learn-adaptation").uncheck();
  await page.locator("#settings-back").click();
  await summary.click();
  await expect(page.locator(".wish-hint")).toBeHidden();
  await expect(page.locator("#persistent-memory-list")).toHaveAttribute("aria-busy", "false");
  await page.locator("#owner-preferences").getByRole("button", { name: /記憶を編集/u }).click();
  const item = page.locator(`#persistent-memory-list [data-memory-id="${id}"]`);
  await expect(item.locator("textarea")).toHaveValue(text);
  await expect(item.locator("textarea")).toBeFocused();
  await expect(item.locator(".memory-source[open]")).toHaveCount(0);
  await item.getByRole("button", { name: "やめる" }).click();
  await page.getByRole("button", { name: "その他の操作" }).click();
  await expect(item.getByRole("button", { name: "利用停止" })).toBeVisible();
  expect(writes).toBe(0);
});
