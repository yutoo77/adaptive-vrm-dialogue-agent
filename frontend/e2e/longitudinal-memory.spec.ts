import { expect, test } from "@playwright/test";
import type { Locator } from "@playwright/test";
import type { PersistentMemoryListResponse, PersistentMemoryMutationResponse } from "../src/dialogue/types";

async function addCondition(panel: Locator, name: string, value: string) {
  await panel.locator(".date-add").click();
  await panel.locator(".date-add-list").getByRole("button", { name, exact: true }).click();
  await panel.getByLabel(name, { exact: true }).fill(value);
  await panel.getByRole("button", { name: "折りたたむ", exact: true }).click();
}

test("a past state remains editable without being treated as a consolidation source", async ({ page }) => {
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
  await page.locator("#memory-organize > summary").click();
  const panel = page.locator("#longitudinal-memory");
  await panel.getByText("日付や条件を編集", { exact: true }).click();
  await panel.locator(".date-new").click();
  await panel.getByLabel("内容", { exact: true }).fill("架空の月環は以前だけ銅色だった。");
  await addCondition(panel, "話題", "月環");
  await addCondition(panel, "変わった項目", "配色");
  await addCondition(panel, "状態の開始", "2025-02-08T12:00");
  await addCondition(panel, "状態の終了", "2025-02-07T12:00");
  const save = panel.getByRole("button", { name: "記憶を保存", exact: true });
  await save.click();
  await expect(panel.getByRole("status")).toContainText("開始より後");
  await panel.locator('[data-key="valid_until"]').click();
  const end = panel.getByLabel("状態の終了", { exact: true });
  await end.fill("2025-02-09T12:00");
  await panel.getByRole("button", { name: "折りたたむ", exact: true }).click();
  const saved = page.waitForResponse((response) => response.url().endsWith("/api/memories") &&
    response.request().method() === "POST");
  await save.click();
  const response = await saved;
  expect(response.ok()).toBe(true);
  const { item } = await response.json() as PersistentMemoryMutationResponse;
  try {
    expect(item.timeline).toMatchObject({ topic: "月環", attribute: "配色" });
    await expect(panel.getByRole("status")).toHaveText("記憶を保存しました。");
    await page.locator("#settings-back").click();
    await panel.locator(`[data-record="${item.id}"]`).click();
    await panel.locator('[data-key="valid_from"]').click();
    await expect(panel.getByLabel("状態の開始", { exact: true })).toHaveValue("2025-02-08T12:00");
    await panel.getByRole("button", { name: "折りたたむ", exact: true }).click();
    await panel.locator('[data-key="valid_until"]').click();
    await expect(end).toHaveValue("2025-02-09T12:00");
    await expect(panel.locator(`[data-memory-source-id="${item.id}"]`)).toHaveCount(0);
  } finally {
    await page.request.delete(`/api/memories/${item.id}`);
  }
});

test("multi-day consolidation is review-only and rejects a stale approval", async ({ page }) => {
  const firstText = "架空の砂時計プロジェクトで、最初の日に目盛りを決めた。";
  const secondText = "架空の砂時計プロジェクトで、次の日に色を選んだ。";
  const summaryText = "砂時計の目盛りと色を二日間で決めた。";
  const ids: string[] = [];
  const memoryItems = async () => {
    const response = await page.request.get("/api/memories");
    expect(response.ok()).toBe(true);
    return (await response.json() as PersistentMemoryListResponse).items;
  };

  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
  await page.locator("#memory-organize > summary").click();
  const panel = page.locator("#longitudinal-memory");
  await panel.getByText("日付や条件を編集", { exact: true }).click();

  try {
    await panel.locator(".date-new").click();
    await panel.getByLabel("内容", { exact: true }).fill(firstText);
    await panel.getByLabel("種類", { exact: true }).selectOption("episode");
    await addCondition(panel, "出来事の日時", "2026-11-29T08:00");
    await addCondition(panel, "話題", "砂時計");
    await panel.getByRole("button", { name: "記憶を保存", exact: true }).click();
    await expect(panel.getByRole("status")).toHaveText("記憶を保存しました。");
    const first = (await memoryItems()).find((row) => row.content === firstText);
    expect(first?.timeline).toMatchObject({ horizon: "episode", topic: "砂時計" });
    if (!first) throw new Error("Timeline memory not saved");
    ids.push(first.id);
    await page.locator("#settings-back").click();

    await page.locator("#settings-back").click();
    const secondResponse = await page.request.post("/api/memories", {
      data: {
        content: secondText, kind: "episodic",
        timeline: { horizon: "episode", occurred_at: "2026-11-30T10:00:00+09:00", topic: "砂時計" },
      },
    });
    expect(secondResponse.ok()).toBe(true);
    const { item: second } = await secondResponse.json() as PersistentMemoryMutationResponse;
    ids.push(second.id);
    await page.locator("#persistent-memory-refresh").click();
    await expect(panel.locator(`[data-memory-source-id="${second.id}"]`)).toHaveCount(1);
    await panel.getByText("記憶をまとめる", { exact: true }).click();
    const suggest = panel.getByLabel("別の日の同じ話題を探す（端末内）");
    await expect(suggest).not.toBeChecked();
    await suggest.check();
    await panel.getByRole("button", { name: "「砂時計」2件を選ぶ" }).click();
    await expect(panel.locator(`[data-memory-source-id="${first.id}"]`)).toBeChecked();
    await expect(panel.locator(`[data-memory-source-id="${second.id}"]`)).toBeChecked();
    await expect(panel.locator("[data-consolidation-remote]")).not.toBeChecked();

    const propose = panel.getByRole("button", { name: "統合の下書きを作る", exact: true });
    const approve = panel.getByRole("button", { name: "確認して保存", exact: true });
    const draft = panel.getByLabel("統合する内容", { exact: true });
    const countBefore = (await memoryItems()).length;
    await propose.click();
    await expect(draft).toBeVisible();
    await panel.getByText("元の記憶と根拠", { exact: true }).click();
    await expect(panel.locator(`[data-evidence-id="${first.id}"]`)).toContainText(firstText);
    expect(await memoryItems()).toHaveLength(countBefore);
    await draft.fill(summaryText);

    const revised = await page.request.patch(`/api/memories/${first.id}`, {
      data: { content: firstText.replace("目盛りを決めた", "試作の目盛りを決めた"), expected_revision: first.revision },
    });
    expect(revised.ok()).toBe(true);
    await approve.click();
    await expect(draft).toBeHidden();
    await expect(panel.getByRole("status")).toContainText("元の記憶が変更");
    expect((await memoryItems()).some((row) => row.content === summaryText)).toBe(false);

    await propose.click();
    await expect(draft).toBeVisible();
    await draft.fill(summaryText);
    await approve.click();
    await expect(panel.getByRole("status")).toHaveText("統合記憶を保存しました。");
    const summary = (await memoryItems()).find((row) => row.content === summaryText);
    expect(summary?.timeline?.horizon).toBe("ongoing");
    expect((summary?.lineage ?? []).map((row) => row.id).sort()).toEqual([...ids].sort());
    const width = await page.locator(".settings-body").evaluate((element) => element.scrollWidth);
    expect(width).toBeLessThanOrEqual(390);

    await page.request.delete(`/api/memories/${first.id}`);
    expect((await memoryItems()).some((row) => row.content === summaryText)).toBe(false);
  } finally {
    for (const id of ids) await page.request.delete(`/api/memories/${id}`);
  }
});

test("semantic discovery sends only the confirmed list and prepares a review-only source selection", async ({ page }) => {
  const data = [
    "宵路の試作で青い経路線を描いた。",
    "夜道案内に曲がり角の目印を足した。",
    "比較対象の紙地図を修理した。",
  ];
  const memories: PersistentMemoryMutationResponse["item"][] = [];
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({ status: 404 }));
  try {
    for (const content of data) {
      const response = await page.request.post("/api/memories", { data: { content } });
      expect(response.ok()).toBe(true);
      memories.push((await response.json() as PersistentMemoryMutationResponse).item);
    }
    const [first, second, excluded] = memories;
    let requests = 0;
    await page.route("**/api/memory-consolidation/discover", async (route) => {
      requests += 1;
      expect(route.request().postDataJSON()).toEqual({
        allow_external: true,
        sources: expect.arrayContaining(
          [first, second].map(({ id, revision }) => ({ id, revision })),
        ),
      });
      expect(route.request().postDataJSON()["sources"]).toHaveLength(2);
      // Real backend fixture controls memory state; never call a paid model in a browser test.
      await route.fulfill({ json: { groups: [{
        topic: "夜の案内図", relation: "related",
        evidence: [first, second].map(({ id, revision, content }) => ({ id, revision, quote: content })),
      }] } });
    });
    await page.goto("/");
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await page.getByRole("tab", { name: "記憶", exact: true }).click();
    await page.locator("#memory-organize > summary").click();
    const panel = page.locator("#longitudinal-memory");
    await expect(panel.locator(`[data-memory-source-id="${excluded.id}"]`)).toHaveCount(1);
    await panel.getByText("記憶をまとめる", { exact: true }).click();
    await panel.getByText("OpenAIで言い換えや変化を探す", { exact: true }).click();
    await panel.locator(`[data-discovery-id="${excluded.id}"]`).uncheck();
    expect(requests).toBe(0);
    await panel.getByRole("button", { name: "選んだ記憶を送って探す", exact: true }).click();
    await panel.getByText("夜の案内図（関連の候補）", { exact: true }).click();
    await expect(panel.locator("[data-discovery-results]")).toContainText(first.content);
    await panel.getByRole("button", { name: "この2件を統合元に選ぶ", exact: true }).click();
    await expect(panel.locator(`[data-memory-source-id="${first.id}"]`)).toBeChecked();
    await expect(panel.locator(`[data-memory-source-id="${second.id}"]`)).toBeChecked();
    await expect(panel.locator(`[data-memory-source-id="${excluded.id}"]`)).not.toBeChecked();
    await expect(panel.locator("[data-consolidation-remote]")).not.toBeChecked();
    await panel.getByRole("button", { name: "統合の下書きを作る", exact: true }).click();
    await expect(panel.getByLabel("統合する内容")).toBeVisible();
    const list = await page.request.get("/api/memories");
    expect((await list.json() as PersistentMemoryListResponse).items).toHaveLength(memories.length);
    expect(requests).toBe(1);
  } finally {
    for (const { id } of memories) await page.request.delete(`/api/memories/${id}`);
  }
});
