import { expect, test } from "@playwright/test";
import type { PersistentMemoryMutationResponse } from "../src/dialogue/types";

test("a draft's one-shot external grant is bound to the selected memories and revisions", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  const requests: unknown[] = [];
  await page.route("**/api/memory-consolidation/propose", route => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ status: 503 }); // Check the wire without calling any outside provider.
  });
  const items: PersistentMemoryMutationResponse["item"][] = [];
  try {
    for (const content of ["灯台の架空模型を描いた。", "架空の港に橋を架けた。", "架空の岬に道を通した。"]) {
      const response = await page.request.post("/api/memories", { data: { content } });
      expect(response.ok()).toBe(true);
      items.push((await response.json() as PersistentMemoryMutationResponse).item);
    }
    const [first, second, third] = items;
    await page.goto("/");
    await page.locator("#settings-open").click();
    await page.locator("#settings-tab-memory").click();
    await page.locator("#memory-organize > summary").click();
    const panel = page.locator("#longitudinal-memory");
    const open = () => panel.getByText("記憶をまとめる", { exact: true }).click();
    const source = (id: string) => panel.locator(`[data-memory-source-id="${id}"]`);
    const grant = panel.locator("[data-consolidation-remote]");
    const propose = panel.locator("[data-consolidation-propose]");
    await open();
    await source(first.id).check();
    await source(second.id).check();
    await grant.check();
    await source(first.id).uncheck();
    await expect(grant).toBeHidden();
    await source(third.id).check();
    await propose.click();
    await expect(propose).toBeEnabled();
    expect(requests).toEqual([expect.objectContaining({
      source_ids: [second.id, third.id], allow_external: false,
    })]);

    await grant.check();
    await page.locator("#settings-back").click();
    const unrelated = await page.request.patch("/api/memories/" + first.id, {
      data: { content: "灯台の架空模型を作った。", expected_revision: first.revision },
    });
    expect(unrelated.ok()).toBe(true);
    await page.locator("#persistent-memory-refresh").click();
    await open();
    await expect(panel.locator("[data-consolidation-sources]")).toContainText("模型を作った");
    await expect(grant).toBeChecked();
    await page.locator("#settings-back").click();
    const response = await page.request.patch("/api/memories/" + second.id, {
      data: { content: "架空の港に桟橋を架けた。", expected_revision: second.revision },
    });
    expect(response.ok()).toBe(true);
    await page.locator("#persistent-memory-refresh").click();
    await open();
    await expect(panel.locator("[data-consolidation-sources]")).toContainText("桟橋");
    await expect(source(second.id)).toBeChecked();
    await expect(grant).not.toBeChecked();
    await grant.check();
    await propose.click();
    await expect(propose).toBeEnabled();
    expect(requests[1]).toMatchObject({ allow_external: true });
    await expect(grant).not.toBeChecked();
  } finally {
    for (const { id } of items) await page.request.delete("/api/memories/" + id);
  }
});
