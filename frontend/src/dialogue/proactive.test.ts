import { describe, expect, it } from "vitest";
import { parseProactiveUpdate } from "./proactive";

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
});
