import { expect, test } from "@playwright/test";

for (const provider of ["mock", "openai"] as const) {
  test(`attached draft: the question waits for the right permission, once (${provider})`, async ({ page }) => {
    await page.setViewportSize(provider === "mock" ? { width: 390, height: 844 } : { width: 1280, height: 720 });
    await page.route("**/models/private/character.vrm", route => route.abort());
    // Exercise the remote-consent UI without sending data to any external service.
    if (provider === "openai") await page.route("**/api/health", async route => {
      const health = await route.fetch();
      await route.fulfill({ json: { ...await health.json(), provider } });
    });
    let local = 0;
    let external = 0;
    let sent = 0;
    const observation = {
      description: "合成の案が二つ", visibility: "visible",
      objects: [{ label: "封筒", color: "青", position: "right" }],
      details: [{ kind: "text", region: "left", detail: "架空の見出し" }],
    };
    await page.route("**/api/vision/observe", route => { local++; return route.fulfill({ json: observation }); });
    await page.route("**/api/vision/observe/external", route => { external++; return route.abort(); });
    await page.route("**/api/dialogue/stream", async route => {
      sent++;
      const headers = { ...route.request().headers(), "x-adaptive-expected-provider": "mock" };
      await route.fulfill({ response: await route.fetch({ headers }) });
    });
    await page.goto("/");
    const input = page.locator("#dialogue-input");
    await input.fill("どっちにしようかな");
    await page.locator("#vision-open").click();
    const data = await page.evaluate(() => document.createElement("canvas").toDataURL("image/png").split(",")[1]!);
    await page.locator("#vision-file").setInputFiles({ name: "sheet.png", mimeType: "image/png", buffer: Buffer.from(data, "base64") });
    await expect(input).toBeFocused();
    await expect(page.locator("[data-reader-manage]")).toHaveText("添付中");
    // Local image preparation can finish before the dialogue connection is ready.
    // Enter during that window must not be queued for automatic submission.
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    expect({ local, external, sent }).toEqual({ local: 0, external: 0, sent: 0 });
    await input.press("Enter");
    await expect(page.locator("#vision-question-confirm")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(input).toHaveValue("どっちにしようかな");
    await input.press("Enter");
    await expect(page.locator("#vision-question-confirm")).toBeVisible();
    expect({ local, external, sent }).toEqual({ local: 0, external: 0, sent: 0 });
    const first = page.waitForRequest("**/api/dialogue/stream");
    await page.locator("#vision-question-confirm").click();
    if (provider === "openai") {
      await page.locator("#vision-scope > summary").click();
      await expect(page.locator("#vision-scope-summary")).toHaveText(observation.description);
      await expect(page.locator("#vision-scope-items")).toContainText("右：封筒（青）");
      await expect(page.locator("#vision-scope-items")).toContainText("架空の見出し");
      await expect(page.locator("#vision-openai-consent")).not.toBeChecked();
      expect({ local, external, sent }).toEqual({ local: 1, external: 0, sent: 0 });
      await page.locator("#vision-decline-use").click();
      await expect(input).toBeFocused();
      await expect(input).toHaveValue("どっちにしようかな");
      await expect(page.locator("#vision-openai-consent")).not.toBeChecked();
      expect({ local, external, sent }).toEqual({ local: 1, external: 0, sent: 0 });
      await input.press("Enter");
      await expect(page.locator("#vision-chat-return")).toHaveText("説明と質問をOpenAIに送る");
      await page.locator("#vision-chat-return").click();
    }
    const payload = (await first).postDataJSON();
    expect(payload.visual_context).toMatchObject({ observation, allow_openai_description: provider === "openai" });
    expect(payload.shared_memory_owner_text_external).toBeUndefined();
    await expect(page.locator("#vision-dialog")).toBeHidden();
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    await page.locator("#shared-reader-fold").click();
    const second = page.waitForRequest("**/api/dialogue/stream");
    await input.fill("この画像について教えて");
    await input.press("Enter");
    expect((await second).postDataJSON().visual_context.target_id).toBe(payload.visual_context.target_id);
    await expect(page.locator("#dialogue-submit[data-mode=send]")).toBeEnabled();
    expect({ local, external, sent }).toEqual({ local: 1, external: 0, sent: 2 });
  });
}

test("the desk can release an image without changing the draft or sending the image", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/models/private/character.vrm", route => route.abort());
  const posts: string[] = [];
  await page.route("**/api/vision/observe**", route => {
    posts.push(route.request().url());
    return route.abort();
  });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "メッセージ" });
  await input.fill("文章を途中まで書いた状態");
  const entry = page.locator("#vision-open");
  await entry.click();
  const data = await page.evaluate(() => document.createElement("canvas").toDataURL("image/png").split(",")[1]!);
  await page.locator("#vision-file").setInputFiles({ name: "sheet.png", mimeType: "image/png", buffer: Buffer.from(data, "base64") });
  await expect(page.locator("#shared-reader")).toBeVisible();
  await expect(input).toBeFocused();
  await page.locator("#shared-reader-fold").click();
  await expect(page.locator("#shared-desk-caption")).toHaveText("添付中");
  await page.locator("#shared-desk-end").click();
  await expect(entry).toBeFocused();
  await expect(entry).toHaveAccessibleName("見せる");
  await expect(page.locator("#shared-desk-open")).toBeHidden();
  await expect(page.locator("#shared-desk-open img")).not.toHaveAttribute("src");
  await expect(page.locator("#vision-options-icon")).toBeHidden();
  await expect(input).toHaveValue("文章を途中まで書いた状態");
  expect(posts).toEqual([]);
});

test("stopping image analysis keeps the preview and gives no permission to use a delayed result", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.abort());
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/vision/observe", async route => {
    await pending;
    await route.fulfill({ json: { description: "古い結果", visibility: "visible" } }).catch(() => {});
  });
  await page.goto("/");
  await page.locator("#vision-open").click();
  const data = await page.evaluate(() => document.createElement("canvas").toDataURL("image/png").split(",")[1]!);
  await page.locator("#vision-file").setInputFiles({ name: "sheet.png", mimeType: "image/png", buffer: Buffer.from(data, "base64") });
  const started = page.waitForRequest("**/api/vision/observe");
  await page.locator("[data-reader-manage]").click();
  await page.locator("#vision-observe").click();
  const request = await started;
  const aborted = page.waitForEvent("requestfailed", item => item === request);
  try {
    await page.locator("#vision-cancel-observe").press("Enter");
  } finally {
    release();
  }
  await aborted;
  await expect(page.locator("#vision-preview")).toBeVisible();
  await expect(page.locator("#vision-status")).toHaveText("画像の確認を中止しました。");
  await expect(page.locator("#vision-observe")).toBeFocused();
  await expect(page.locator("#vision-openai-consent")).not.toBeChecked();
  await expect(page.locator("#vision-chat-return")).toBeHidden();
});

for (const width of [1440, 390]) {
  test(`daylight: shared still clears a long caption and a growing draft (${width})`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    await page.route("**/models/private/character.vrm", route => route.abort());
    await page.goto("/");
    await page.locator("#vision-open").click();
    const data = await page.evaluate(() => {
      const canvas = document.createElement("canvas"); canvas.width = 800; canvas.height = 450;
      return canvas.toDataURL("image/png").split(",")[1]!;
    });
    await page.locator("#vision-file").setInputFiles({ name: "sample.png", mimeType: "image/png", buffer: Buffer.from(data, "base64") });
    await page.locator("#shared-reader-fold").click();
    const draft = page.getByRole("textbox", { name: "メッセージ" });
    if (width === 390) {
      // Opening the keyboard moves a new button underneath the parked cursor.
      const keyboard = page.locator("#keyboard-toggle");
      if (await keyboard.getAttribute("aria-expanded") === "true") await keyboard.click();
      await keyboard.click();
      await draft.pressSequentially("文字");
      const mic = page.locator("#voice-input-control");
      const hint = () => mic.evaluate(button => getComputedStyle(button, "::after").visibility);
      await expect.poll(hint).toBe("hidden");
      await mic.hover();
      await expect.poll(hint).toBe("visible");
      await draft.press("End");
      await expect.poll(hint).toBe("hidden");
    }
    await draft.fill("朝の広場と夕暮れの広場を描いた短い物語について感想を聞かせて。".repeat(3));
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await page.locator("#vision-question-skip").click();
    await expect(page.locator("#read-reply")).toBeVisible(); // Actual wrapped Mock answer, not a test-only overlay.

    const clearance = (id: string) => page.locator(id).evaluate(surface => {
      const rect = surface.getBoundingClientRect();
      // Material must stay between the whole caption (including playback)
      // and the draft, not just avoid intersecting two individual rectangles.
      const caption = document.querySelector(".caption-line")!.getBoundingClientRect();
      const composer = document.querySelector(".composer")!.getBoundingClientRect();
      return Math.min(rect.top - caption.bottom, composer.top - rect.bottom);
    });
    await expect.poll(() => clearance("#shared-desk-open")).toBeGreaterThanOrEqual(7);
    await page.locator("#shared-desk-open").click();
    await expect.poll(() => clearance("#shared-reader")).toBeGreaterThanOrEqual(7);
    if (width === 390) {
      await draft.fill("あしたの待ち合わせ");
      await draft.evaluate((input: HTMLTextAreaElement) => {
        input.setSelectionRange(2, 4);
        input.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
      });
      for (const size of [{ width: 320, height: 400 }, { width, height: 480 }]) {
        await page.setViewportSize(size);
        await expect(page.locator("#shared-reader")).toBeHidden();
        await expect(page.locator("#shared-desk-end")).toBeInViewport({ ratio: 1 });
        await expect.poll(() => clearance("#shared-desk-open")).toBeGreaterThanOrEqual(7);
        await expect(draft).toBeFocused();
        expect(await draft.evaluate((input: HTMLTextAreaElement) =>
          [input.value, input.selectionStart, input.selectionEnd])).toEqual(["あしたの待ち合わせ", 2, 4]);
      }
      await draft.evaluate(input => input.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true })));
      await expect(page.locator("#read-reply")).toBeInViewport({ ratio: 1 });
      await expect(page.locator("#shared-reader")).toBeHidden();
      await expect(page.locator("#shared-desk-open")).toBeVisible();
      await expect.poll(() => clearance("#shared-desk-open")).toBeGreaterThanOrEqual(7);
      await expect(page.locator("#shared-desk-end")).toBeInViewport({ ratio: 1 });
      await page.locator("#shared-desk-open").click();
      await expect(page.locator("#shared-reader")).toBeVisible();
      await expect.poll(() => clearance("#shared-reader")).toBeGreaterThanOrEqual(7);
      const textTop = () => page.locator("#current-utterance p").evaluate(p => p.getBoundingClientRect().top);
      const expandedTop = await textTop();
      await page.locator("#shared-reader-fold").click();
      await expect.poll(() => clearance("#shared-desk-open")).toBeGreaterThanOrEqual(7);
      expect(await textTop()).toBeCloseTo(expandedTop);
      await page.setViewportSize({ width, height: 844 });
      await expect(page.locator("#shared-reader")).toBeHidden(); // The last fold was manual.
      await page.locator("#shared-desk-open").click();
    }
    await draft.fill("青いインクで\n描きたいところを\n少しずつ\nまとめて\nもう一度");
    await expect.poll(() => draft.evaluate(e => e.clientHeight)).toBeGreaterThan(90);
    await expect.poll(() => clearance("#shared-reader")).toBeGreaterThanOrEqual(7);
    expect(await page.locator("#shared-reader .reader-scroll").evaluate(e => e.clientHeight)).toBeGreaterThan(40);
    if (width === 1440) {
      // A long answer beside the enlarged document does not need vertical space below it.
      await page.locator("#shared-reader-zoom").click();
      await draft.focus();
      await expect(page.locator("#shared-reader-zoom")).toHaveAttribute("aria-pressed", "true");
      const spaceToText = await page.locator("#shared-reader").evaluate(reader =>
        document.querySelector(".caption-line")!.getBoundingClientRect().left - reader.getBoundingClientRect().right);
      expect(spaceToText).toBeGreaterThan(0);
    }
    await page.locator("#shared-reader-fold").click();
    await expect.poll(() => clearance("#shared-desk-open")).toBeGreaterThanOrEqual(7);
    await page.locator("#shared-desk-open").click(); // Actual pointer hit on both sizes of the input.
    await page.getByRole("button", { name: "外す" }).click();
    await expect(draft).toHaveValue(/もう一度$/);
  });

  test(`daylight: read a local document while talking, independently grant / withdraw its use (${width})`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    await page.route("**/models/private/character.vrm", route => route.abort());
    let observed = 0;
    await page.route("**/api/vision/observe", async route => {
      observed += 1;
      const bytes = route.request().postDataBuffer()!;
      const dimensions = await page.evaluate(async (data) => {
        const blob = new Blob([Uint8Array.from(atob(data), c => c.charCodeAt(0))], { type: "image/jpeg" });
        const bitmap = await createImageBitmap(blob);
        const result = [bitmap.width, bitmap.height]; bitmap.close(); return result;
      }, bytes.toString("base64"));
      expect(dimensions).toEqual([640, 320]); // A zoomed-in local view may never upgrade the sent resolution.
      await route.fulfill({ json: { visibility: "visible", description: "架空の資料の見出し" } });
    });
    let external = 0;
    await page.route("**/api/vision/observe/external", route => { external++; return route.abort(); });
    await page.goto("/");
    const open = page.locator("#vision-open");
    const manage = page.locator("[data-reader-manage]");
    const consent = page.getByLabel("確認した説明をこの会話に使う");
    const desk = page.locator("#shared-desk-open");
    const reader = page.locator("#shared-reader");
    const data = await page.evaluate(() => {
      const canvas = document.createElement("canvas"); canvas.width = 1600; canvas.height = 800;
      const ctx = canvas.getContext("2d")!; ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, 1600, 800);
      ctx.fillStyle = "#315873"; ctx.font = "32px sans-serif"; ctx.fillText("SAMPLE  08 : 20", 55, 80);
      return canvas.toDataURL("image/png").split(",")[1]!;
    });
    await open.click();
    await page.locator("#vision-file").setInputFiles({ name: "synthetic.png", mimeType: "image/png", buffer: Buffer.from(data, "base64") });
    await page.locator("#shared-reader-fold").click();
    await desk.click(); // Hit-test with the real composer on top of the room.
    await expect(reader).toBeVisible();
    await expect(reader.locator("img")).toHaveJSProperty("naturalWidth", 1600);
    await page.locator("#shared-reader-zoom").click();
    await page.locator("#shared-reader-magnify").click();
    expect(await reader.locator(".reader-scroll").evaluate(e => e.scrollWidth > e.clientWidth)).toBe(true);
    const input = page.getByRole("textbox", { name: "メッセージ" });
    await input.fill("下書き");
    expect(observed + external).toBe(0);
    async function submit(attached = false) {
      const request = page.waitForRequest("**/api/dialogue/stream");
      await input.fill("この画像について教えて"); await page.getByRole("button", { name: "送信", exact: true }).click();
      if (attached) await page.locator("#vision-question-skip").click();
      const payload = (await request).postDataJSON();
      await expect(page.locator("#dialogue-submit")).toHaveAttribute("data-mode", "send");
      return payload;
    }
    const unexamined = await submit(true);
    expect(unexamined.unavailable_visual_reference).toBe(true);
    expect(unexamined.visual_context).toBeUndefined();
    await manage.click();
    await page.locator("#vision-observe").click();
    await page.locator("#vision-permissions > summary").click();
    await expect(consent).toBeVisible();
    await expect(consent).not.toBeChecked();
    await page.locator("#vision-close").click();
    expect((await submit()).visual_context).toBeUndefined();
    await manage.click();
    await page.getByRole("button", { name: "この画像で話す" }).click();
    await expect(consent).toBeChecked();
    await expect(open).toHaveAccessibleName("画像の共有設定");
    await expect(input).toBeFocused();
    await expect(page.locator("#shared-reader-title")).toContainText("説明を会話で使えます");
    expect((await submit()).visual_context.observation.description).toBe("架空の資料の見出し");
    await manage.click(); await consent.uncheck(); await page.locator("#vision-close").click();
    expect((await submit()).visual_context).toBeUndefined();
    await page.locator("#shared-reader-fold").click();
    await expect(desk).toBeFocused();
    await desk.press("Enter");
    await reader.getByRole("button", { name: "共有を終了" }).click();
    await expect(reader).toBeHidden();
    await expect(desk).toBeHidden();
    await expect(reader.locator("img")).not.toHaveAttribute("src");
    expect({ observed, external }).toEqual({ observed: 1, external: 0 });
  });
}
