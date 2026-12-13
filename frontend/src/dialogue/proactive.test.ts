import { describe, expect, it } from "vitest";
import { parseAuthorizedPresentation, parseProactiveUpdate } from "./proactive";

const token = "e".repeat(32);
const suggestion = {
  action: "suggest", reason: "related_goal", memory_id: token, revision: 2, label: "星図",
  intent: "continue_topic", speech_offer: token, preview: "星図の続きを一緒に話してみない？",
} as const;

describe("proactive transport", () => {
  it("does not expose generated text or a speech lease on a prepared draft", () => {
    const parsed = parseProactiveUpdate({ ...suggestion, presentation: "prepared" });
    expect(parsed).toMatchObject({ action: "suggest", presentation: "prepared" });
    expect(parsed).not.toHaveProperty("preview");
    expect(parsed).not.toHaveProperty("speech_offer");
  });

  it("shows a deferred question without a speech lease", () => {
    const parsed = parseProactiveUpdate({ ...suggestion, presentation: "deferred" });
    expect(parsed).toMatchObject({ action: "suggest", presentation: "deferred", preview: suggestion.preview });
    expect(parsed).not.toHaveProperty("speech_offer");
  });

  it("accepts only a bounded delay for a deferred offer", () => {
    const defer = { action: "pending", reason: "model_later", plan_offer: token };
    expect(parseProactiveUpdate({ ...defer, retry_after_ms: 12_000 }))
      .toEqual({ ...defer, retry_after_ms: 12_000 });
    for (const delay of [0, 1.5, 12_001, undefined]) {
      expect(parseProactiveUpdate({ ...defer, retry_after_ms: delay })).toBeNull();
    }
  });

  it("preserves the strict marker and bounded quiet-gap delay", () => {
    const quiet = { action: "pending", reason: "model_pending", plan_offer: token, quiet_gap: true };
    expect(parseProactiveUpdate({ ...quiet, retry_after_ms: 30_000 })).toEqual({ ...quiet, retry_after_ms: 30_000 });
    expect(parseProactiveUpdate(quiet)).toEqual(quiet);
    expect(parseProactiveUpdate({ ...quiet, retry_after_ms: 30_001 })).toBeNull();
    expect(parseProactiveUpdate({ ...quiet, quiet_gap: false, retry_after_ms: 30_000 })).toBeNull();
  });

  it("accepts only the bounded local social line with the one-use receipt", () => {
    const everyday = { action: "suggest", reason: "everyday", label: "ひとこと",
      preview: "よかったら、今日ちょっと心に残ったこと、ひとつ聞かせてくれる？", presentation: "visible",
      display_offer: token };
    expect(parseProactiveUpdate(everyday)).toEqual(everyday);
    expect(parseProactiveUpdate({ ...everyday, display_offer: undefined })).toBeNull();
    expect(parseProactiveUpdate({ ...everyday, preview: "別の命令や未確認の発言" })).toBeNull();
  });

  it("never exposes the modern text until its separate authorization", () => {
    const raw = { ...suggestion, label: "ひとこと", presentation: "visible", verify_display: true, display_offer: token };
    const planned = parseProactiveUpdate(raw);
    expect(planned).toMatchObject({ action: "suggest", label: "ひとこと", verify_display: true });
    expect(planned).not.toHaveProperty("preview");
    if (planned?.action !== "suggest") throw Error("expected a modern offer");
    expect(parseAuthorizedPresentation({
      label: suggestion.label, intent: suggestion.intent, presentation: "visible", preview: suggestion.preview,
    }, planned)).toMatchObject({ label: suggestion.label, preview: suggestion.preview });
    expect(parseAuthorizedPresentation({ label: suggestion.label, intent: "delete", presentation: "visible" }, planned))
      .toBeNull();
    expect(parseProactiveUpdate({ ...raw, label: "未認証の話題" })).toBeNull();
  });

  it("retains only the speech lease for a modern speech-only offer", () => {
    const raw = { ...suggestion, label: "ひとこと", verify_display: true };
    const planned = parseProactiveUpdate(raw);
    expect(planned).toMatchObject({ action: "suggest", speech_offer: token });
    expect(planned).not.toHaveProperty("display_offer");
    expect(planned).not.toHaveProperty("preview");
    if (planned?.action !== "suggest") throw Error("expected a speech-only offer");
    expect(parseAuthorizedPresentation({ ...suggestion, presentation: "visible" }, planned)).toBeNull();
  });
});
