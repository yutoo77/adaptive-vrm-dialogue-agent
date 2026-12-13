import { expect, test, type Page } from "@playwright/test";
import type { PersistentMemoryMutationResponse } from "../src/dialogue/types";

const ownedMemory = new WeakMap<Page, string>();
test.afterEach(async ({ page }) => {
  const id = ownedMemory.get(page);
  if (!id) return;
  const result = await page.request.delete(`/api/memories/${id}`, { timeout: 6_000 });
  expect([200, 404]).toContain(result.status());
});

test.beforeEach(async ({ page }) => {
  // UI controls should work identically on CI without a private VRM asset.
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
});

test("settings preserve the draft, contain focus and return it on Escape", async ({ page }) => {
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await input.fill("まだ送っていない下書き");
  await expect(page.locator("#speech-status")).toHaveAttribute("data-speech-state", "unavailable");
  const before = await page.locator("#dialogue-form").boundingBox();
  const opener = page.getByRole("button", { name: "設定", exact: true });
  await opener.click();
  const dialog = page.getByRole("dialog", { name: "設定", exact: true });
  await expect(dialog).toBeVisible();
  await expect(page.locator("#voice-tuning")).not.toHaveAttribute("open", "");
  await expect(page.locator("#voice-speed")).toBeHidden();
  await expect(page.getByRole("button", { name: "設定を閉じる" })).toBeFocused();
  const voice = page.getByRole("tab", { name: "音声", exact: true });
  await voice.focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: "記憶", exact: true })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tabpanel", { name: "記憶", exact: true })).toBeFocused();
  await page.locator("#settings-back").press("Enter");
  await expect(page.locator("#settings-tab-memory")).toBeFocused();
  await page.keyboard.press("End");
  await expect(page.getByRole("tab", { name: "接続", exact: true })).toBeFocused();
  await page.keyboard.press("ArrowUp");
  await expect(page.getByRole("tab", { name: "キャラクター", exact: true })).toBeFocused();
  await page.keyboard.press("Enter");
  await dialog.locator("summary").filter({ hasText: /^カメラ$/ }).click();
  await expect(page.getByRole("slider", { name: "上下の向き", exact: true })).toHaveValue("0");
  await page.locator("#settings-back").press("Enter");
  await expect(dialog.locator("summary").filter({ hasText: /^カメラ$/ })).toBeFocused();
  await page.locator("#settings-back").press("Enter");
  await expect(page.getByRole("tab", { name: "キャラクター", exact: true })).toBeFocused();
  await page.keyboard.press("Home");
  await expect(voice).toBeFocused();
  for (const key of ["Tab", "Shift+Tab"]) {
    for (let index = 0; index < 12; index += 1) {
      await page.keyboard.press(key);
      expect(await dialog.evaluate(element => element.contains(document.activeElement))).toBe(true);
    }
  }
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(opener).toBeFocused();
  await expect(input).toHaveValue("まだ送っていない下書き");
  expect(await page.locator("#dialogue-form").boundingBox()).toEqual(before);
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(1);
});

test("phone settings open on the category list and retain focus between pages", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await input.fill("スマホ設定を開く前の下書き");
  const opener = page.getByRole("button", { name: "設定", exact: true });
  await expect(page.locator("#dialogue-provider")).toHaveText("定型応答");
  await opener.click();
  const dialog = page.getByRole("dialog", { name: "設定", exact: true });
  const tabs = dialog.getByRole("tab");
  await expect(tabs).toHaveCount(6);
  await expect(dialog.getByRole("tabpanel")).toHaveCount(0);
  await expect(dialog.getByRole("tab", { name: "接続", exact: true })).toHaveAccessibleDescription("定型応答");
  await expect(page.locator("#settings-summary-connection")).toHaveText("定型応答");
  await expect(dialog.getByRole("tab", { name: "声かけ" })).toHaveAccessibleDescription("オフ");

  const personalization = dialog.getByRole("tab", { name: "接し方", exact: true });
  await personalization.click();
  const panel = dialog.getByRole("tabpanel", { name: "接し方", exact: true });
  await expect(panel).toBeFocused();
  await panel.locator("#policy-learning > summary").click();
  await expect(panel.locator("#adaptive-context")).toBeVisible();
  await expect(tabs).toHaveCount(0);
  await page.locator("#settings-back").click();
  await expect(panel.locator("#policy-learning > summary")).toBeFocused();
  await dialog.getByRole("button", { name: "設定一覧に戻る" }).click();
  await expect(personalization).toBeFocused();
  await dialog.getByRole("tab", { name: "接続", exact: true }).click();
  await expect(dialog.locator("#dialogue-provider")).toBeVisible();
  await expect(dialog.locator("#dialogue-provider")).toHaveText("定型応答");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(opener).toBeFocused();
  await expect(input).toHaveValue("スマホ設定を開く前の下書き");
});

test("speech failure has a readable summary, details and a usable text fallback", async ({ page }) => {
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await input.fill("こんにちは");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect(page.locator("#speech-status-summary")).toContainText("文字で会話できます");
  const details = page.getByRole("button", { name: "音声出力の詳細", exact: true });
  await details.click();
  await expect(page.locator("#settings-tab-voice")).toHaveAttribute("aria-selected", "true");
  await expect(page.locator("#paper-title")).toHaveText("音声");
  await expect(page.locator("#speech-status-message")).toBeVisible();
  await expect(page.locator("#speech-status-message")).toContainText("VOICEVOX");
  await page.getByRole("button", { name: "設定を閉じる" }).click();
  await expect(details).toBeFocused();
  await expect(input).toBeEnabled();
  await input.fill("文字で続けます");
  await input.press("Enter");
  await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(2);
});

test("explicit memories remain editable inside settings without resetting the conversation", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("textbox", { name: "メッセージ", exact: true }).fill("こんにちは");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(1);
  await page.getByRole("button", { name: "設定", exact: true }).click();
  await page.getByRole("tab", { name: "記憶", exact: true }).click();
  await page.locator("#memory-open-book").click();
  const cap = page.locator(".memory-cap");
  await cap.getByRole("button", { name: "記憶を追加" }).click();
  const count = page.locator("#persistent-memory-count");
  const originalCount = Number.parseInt((await count.textContent()) ?? "0", 10);
  const settingsCount = page.locator("#settings-summary-memory");
  await page.getByRole("textbox", { name: "記憶へ追加する内容" }).fill("UIテスト専用の架空設定：青が好き");
  const [created] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/memories") && r.request().method() === "POST" && r.ok()),
    page.getByRole("button", { name: "追加", exact: true }).click(),
  ]);
  const result = await created.json() as PersistentMemoryMutationResponse;
  expect(result.created).toBe(true);
  expect(result.item.content).toBe("UIテスト専用の架空設定：青が好き");
  expect(result.item.id).toMatch(/^[a-f0-9]{32}$/);
  ownedMemory.set(page, result.item.id);
  const item = page.locator(`[data-memory-id="${result.item.id}"]`);
  await expect(item).toContainText("UIテスト専用の架空設定：青が好き");
  await expect(count).toHaveText(`${originalCount + 1}件`);
  await expect(settingsCount).toHaveText(`${originalCount + 1}件`);
  await cap.getByRole("button", { name: "戻る" }).click();
  await page.locator("#memory-organize > summary").click();
  await page.locator("#persistent-memory-clear").click();
  await expect(page.locator("#memory-clear-check")).toContainText("学習した調整");
  await expect(page.locator("#memory-clear-cancel")).toBeFocused();
  await expect(page.locator("#memory-open-book")).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(page.locator("#memory-clear-check")).toBeHidden();
  await expect(page.locator("#persistent-memory-clear")).toBeFocused();
  await page.locator("#settings-back").click();
  await expect(page.locator("#memory-organize > summary")).toBeFocused();
  await page.locator("#memory-open-book").click();
  await expect(item.locator("textarea")).toBeHidden();
  await item.click();
  await expect(item.locator("textarea")).toBeHidden();
  await cap.getByRole("button", { name: "編集", exact: true }).click();
  await item.locator("textarea").fill("UIテスト専用の架空設定：白が好き");
  await item.getByRole("button", { name: "保存", exact: true }).click();
  await expect(item.locator(".paper-lead")).toContainText("UIテスト専用の架空設定：白が好き");
  await expect(page.locator("#toast")).toBeVisible();
  await expect(page.locator("#settings-dialog #toast")).toHaveCount(1);
  await cap.getByRole("button", { name: "編集", exact: true }).click();
  await item.locator("textarea").fill("まだ承認していない下書き");
  const editedElsewhere = await page.request.patch(`/api/memories/${result.item.id}`, {
    data: { content: "別画面で訂正した架空設定" },
  });
  expect(editedElsewhere.ok()).toBe(true);
  await item.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.locator("#memory-operation-error")).toContainText("記憶が変更されています");
  await expect(item.locator("textarea")).toHaveValue("まだ承認していない下書き");
  await expect(item.locator("textarea")).toBeFocused();
  await expect(item.getByRole("button", { name: "保存", exact: true })).toBeDisabled();
  await expect(page.locator("#memory-operation-error")).toContainText("下書きは残っています");
  await page.getByRole("button", { name: "変更を見比べる" }).click();
  await expect(item.locator(".paper-lead")).toHaveText("別画面で訂正した架空設定");
  await expect(item.locator("textarea")).toHaveValue("まだ承認していない下書き");
  await expect(item.locator("textarea")).toBeFocused();
  const latest = item.locator(".paper-current");
  await expect(latest).toContainText("現在の記憶");
  await expect(item.locator(".paper-draft-head")).toContainText("下書き");
  const before = await latest.boundingBox();
  expect(before!.y + before!.height).toBeLessThan((await item.locator("textarea").boundingBox())!.y);
  await item.getByRole("button", { name: "現在の文を使う" }).click();
  await expect(item.locator("textarea")).toHaveValue("別画面で訂正した架空設定");
  await expect(item.getByRole("button", { name: "この文で保存" })).toBeDisabled();
  await item.getByRole("button", { name: "下書きに戻す" }).click();
  await expect(item.locator("textarea")).toHaveValue("まだ承認していない下書き");
  await expect(latest).toContainText("別画面で訂正した架空設定");
  expect(await latest.boundingBox()).toEqual(before);
  await cap.getByRole("button", { name: "戻る" }).click();
  await page.getByRole("button", { name: "破棄", exact: true }).click();
  await expect(item.locator(".paper-lead")).toHaveText("別画面で訂正した架空設定");
  await cap.getByRole("button", { name: "その他の操作" }).click();
  await item.getByRole("button", { name: "この記憶を削除", exact: true }).click();
  await item.getByRole("button", { name: "残す", exact: true }).click();
  await expect(item).toBeVisible();
  await cap.getByRole("button", { name: "その他の操作" }).click();
  await item.getByRole("button", { name: "この記憶を削除", exact: true }).click();
  const editedWhileConfirming = await page.request.patch(`/api/memories/${result.item.id}`, {
    data: { content: "削除の確認中に訂正した架空設定" },
  });
  expect(editedWhileConfirming.ok()).toBe(true);
  const [stale] = await Promise.all([
    page.waitForResponse(r => r.url().includes(`/api/memories/${result.item.id}?`)
      && r.request().method() === "DELETE"),
    item.getByRole("button", { name: "削除する", exact: true }).click(),
  ]);
  expect(stale.status()).toBe(409);
  await expect(page.locator("#memory-operation-error")).toContainText("記憶が変更されています");
  await page.locator("#memory-retry").click();
  await expect(item.locator(".paper-lead")).toContainText("削除の確認中に訂正した架空設定");
  await expect(item.getByRole("button", { name: "削除する", exact: true })).toBeHidden();
  await cap.getByRole("button", { name: "その他の操作" }).click();
  await item.getByRole("button", { name: "この記憶を削除", exact: true }).click();
  await item.getByRole("button", { name: "削除する", exact: true }).click();
  await expect(item).toHaveCount(0);
  await expect(settingsCount).toHaveText(`${originalCount}件`);
  ownedMemory.delete(page);
  await page.keyboard.press("Escape");
  await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(1);
});

test("phone: correct just the reason, preserve the choice and date, cancel then delete and resume writing", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const seed = await page.request.post("/api/memories/shared-decision", {
    data: { topic: "朝の読書席", choice: "北側の机", reason: "窓に近い", approved: true },
  });
  expect(seed.ok()).toBe(true);
  const { item } = await seed.json() as PersistentMemoryMutationResponse;
  ownedMemory.set(page, item.id);
  await page.goto("/");
  const draft = page.locator("#dialogue-input");
  await draft.fill("もう一度あの場所で");
  await page.locator("#settings-open").click();
  await page.locator("#settings-tab-memory").click();
  await page.locator("#memory-open-book").click();
  const cap = page.locator(".memory-cap");
  const row = page.locator(`[data-memory-id="${item.id}"]`);
  await row.click();
  await expect(row.locator(".decision-detail")).toContainText("窓に近い");
  await expect(row.locator("textarea").first()).toBeHidden();
  await cap.getByRole("button", { name: "編集", exact: true }).click();
  await expect(row.getByRole("textbox", { name: "選択", exact: true })).toHaveValue("北側の机");
  await expect(row.getByRole("textbox", { name: "理由", exact: true })).toHaveValue("窓に近い");
  await cap.getByRole("button", { name: "戻る" }).click();
  await row.getByRole("button", { name: /選んだ理由/u }).click();
  await expect(row.getByRole("textbox", { name: "選択", exact: true })).toBeHidden();
  await row.getByRole("textbox", { name: "理由", exact: true }).fill("朝もまぶしくない");
  const updated = page.waitForResponse(response => response.url().endsWith("/api/memories/" + item.id)
    && response.request().method() === "PATCH");
  await row.getByRole("button", { name: "保存", exact: true }).click();
  const { item: next } = await (await updated).json() as PersistentMemoryMutationResponse;
  expect(next.content).toBe(item.content.replace("窓に近い", "朝もまぶしくない"));
  expect(item.timeline?.occurred_at).toBeTruthy();
  expect(next.timeline).toEqual(item.timeline);
  expect(next.revision).not.toEqual(item.revision);
  await expect(row.locator(".decision-detail")).toContainText("朝もまぶしくない");
  const remove = row.getByRole("button", { name: "この記憶を削除", exact: true });
  const more = cap.getByRole("button", { name: "その他の操作" });
  await more.click();
  await remove.click();
  await expect(page.locator("#persistent-memory-clear")).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(row.getByRole("button", { name: "削除する" })).toBeHidden();
  await remove.click();
  await row.getByRole("button", { name: "残す" }).click();
  await more.click();
  await remove.click();
  await row.getByRole("button", { name: "削除する" }).click();
  await expect(row).toHaveCount(0);
  await page.locator("#settings-close").click();
  await expect(draft).toHaveValue("もう一度あの場所で");
  await expect(draft).toBeVisible();
});

test("memory search survives navigating back, editing a draft and cancelling IME", async ({ page }) => {
  const seed = await page.request.post("/api/memories", { data: { content: "山小屋の架空の蔵書" } });
  const { item } = await seed.json() as PersistentMemoryMutationResponse;
  ownedMemory.set(page, item.id);
  await page.goto("/");
  await page.locator("#room-bookmark").click();
  const cap = page.locator(".memory-cap");
  const book = page.locator("#persistent-memory-list");
  const row = book.locator(`[data-memory-id="${item.id}"]`);
  await cap.getByRole("button", { name: "記憶を探す" }).click();
  const search = book.getByRole("searchbox");
  await search.fill("該当しない架空のキーワード");
  await expect(row).toHaveCount(0);
  await search.fill("山小屋 蔵書");
  await row.click();
  const before = await row.locator(".paper-lead").boundingBox();
  await cap.getByRole("button", { name: "編集" }).click();
  const editor = row.locator("textarea");
  const after = await editor.boundingBox();
  expect(before && after && Math.abs(before.y - after.y)).toBeLessThan(3);
  await editor.fill("未確定の言葉");
  let writes = 0;
  page.on("request", request => {
    if (request.method() === "PATCH" && request.url().endsWith(item.id)) writes++;
  });
  await editor.dispatchEvent("compositionstart");
  await editor.press("Enter");
  await editor.dispatchEvent("compositionend");
  await page.locator("#settings-close").click();
  await book.getByRole("button", { name: "編集を続ける" }).click();
  await expect(editor).toHaveValue(/未確定の言葉/u);
  await expect(editor).toBeFocused();
  await page.keyboard.press("Escape");
  await book.getByRole("button", { name: "破棄" }).click();
  await expect(row.locator(".paper-lead")).toHaveText(item.content);
  await cap.getByRole("button", { name: "戻る" }).click();
  await expect(search).toHaveValue("山小屋 蔵書");
  await expect(row).toBeFocused();
  await search.fill("該当しない架空のキーワード");
  await cap.getByRole("button", { name: "戻る" }).click();
  await expect(row).toBeVisible();
  expect(writes).toBe(0);
});

test("small screens keep the whole composer reachable without horizontal scrolling", async ({ page }) => {
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 1024, height: 768 },
    { width: 390, height: 844 },
    { width: 320, height: 740 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto("/");
    const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
    await input.fill("こんにちは");
    await input.press("Enter");
    await expect(page.locator("#dialogue-log .is-assistant")).toHaveCount(1);
    await expect(page.locator("#speech-status-summary")).toContainText("文字で会話できます");
    const bounds = await page.locator("#dialogue-form").boundingBox();
    expect(bounds).not.toBeNull();
    expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(viewport.height);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
    if (viewport.width === 320) {
      const menu = page.getByRole("button", { name: "メニュー", exact: true });
      await expect(menu).toHaveAttribute("aria-expanded", "false");
      await menu.click();
      await expect(menu).toHaveAttribute("aria-expanded", "true");
    }
    await page.getByRole("button", { name: "設定", exact: true }).click();
    await page.getByRole("tab", { name: "キャラクター", exact: true }).click();
    expect(await page.locator(".settings-body").evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
    await page.getByRole("button", { name: "設定を閉じる" }).click();
  }
});

test("multiline drafts grow without submitting during IME composition", async ({ page }) => {
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "メッセージ", exact: true });
  await input.fill("日本語の入力");
  await input.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await expect(page.locator("#dialogue-log .is-user")).toHaveCount(0);
  await input.press("Shift+Enter");
  await input.press("End");
  await input.fill("一行目\n二行目\n三行目\n四行目\n五行目");
  expect((await input.boundingBox())!.height).toBeGreaterThan(44);
  expect((await input.boundingBox())!.height).toBeLessThanOrEqual(128);
  await input.press("Enter");
  await expect(page.locator("#dialogue-log .is-user p")).toContainText("五行目");
  await expect(input).toHaveValue("");
  await page.locator("#history-open").click();
  await page.getByRole("button", { name: "新しい会話", exact: true }).click();
  await expect(page.locator("#current-utterance")).toBeEmpty();
  expect((await input.boundingBox())!.height).toBe(44);
});

test("missing VRM offers a keyboard-accessible file picker while text remains usable", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.fulfill({ status: 404 }));
  await page.goto("/");
  const picker = page.locator("#empty-guide").getByRole("button", { name: "VRMファイルを選ぶ" });
  await expect(picker).toBeVisible();
  await picker.focus();
  const chooserEvent = page.waitForEvent("filechooser");
  await page.keyboard.press("Enter");
  const chooser = await chooserEvent;
  expect(chooser.isMultiple()).toBe(false);
  await expect(page.getByRole("textbox", { name: "メッセージ", exact: true })).toBeEnabled();
});
