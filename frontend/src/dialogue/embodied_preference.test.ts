import { describe, expect, it } from "vitest";
import { ExpressiveMotionController } from "../vrm/ExpressiveMotionController";
import { isWaveRequest, resolveEmbodiedPreference, resolveWaveRequest } from "./EmbodiedPreference";
import type { PersistentMemoryItem } from "./types";

const BIG = "もう少し大きく手を振ってくれる方が好き";
const SMALL = "手を振るときは控えめにしてほしい";
function record(id: string, content: string, overrides: Partial<PersistentMemoryItem> = {}): PersistentMemoryItem {
  return {
    id, content, source: "manual", created_at: "fixture", updated_at: "fixture", use_count: 0,
    kind: "semantic", facet: "preference", enabled: true, revision: 1, ...overrides,
  };
}

describe("explicit embodied preferences", () => {
  it.each([
    [BIG, 1.2],
    ["私は、ちょっと大きめに手を振ってもらうほうが好きです！", 1.2],
    [SMALL, 0.72],
    ["手振りは小さめの方が好み。", 0.72],
    ["手を振る時は控えめな方が好き", 0.72],
  ])("projects an approved cue preference: %s", (content, waveScale) => {
    expect(resolveEmbodiedPreference([record("fixture", content)]))
      .toEqual({ waveScale, waveSource: "approved", memoryIds: ["fixture"] });
    expect(isWaveRequest(content)).toBe(false);
  });

  it("defaults after disabling, deleting or recategorizing a preference", () => {
    const disabled = record("off", BIG, { enabled: false });
    const general = record("general", SMALL, { facet: "general" });
    const episode = record("episode", BIG, { kind: "episodic" });
    const before = [disabled, general, episode, record("on", SMALL)];
    expect(resolveEmbodiedPreference(before).waveScale).toBe(0.72);
    expect(resolveEmbodiedPreference(before.slice(0, -1)))
      .toEqual({ waveScale: 1, waveSource: "default", memoryIds: [] });
  });

  it("does not treat contradictory approval as a winner", () => {
    const items = [record("big", BIG), record("small", SMALL)];
    expect(resolveEmbodiedPreference(items))
      .toEqual({ waveScale: 1, waveSource: "conflict", memoryIds: ["big", "small"] });
    expect(resolveEmbodiedPreference(items, "今だけ、大きく手を振って"))
      .toEqual({ waveScale: 1.2, waveSource: "current", memoryIds: [] });
  });

  it("lets the present command override saved feedback without changing it", () => {
    const approved = [record("big", BIG)];
    expect(isWaveRequest("今回は小さく手を振って。")).toBe(true);
    expect(resolveEmbodiedPreference(approved, "今回は小さく手を振って。").waveScale).toBe(0.72);
    expect(isWaveRequest("手を振ってください！")).toBe(true);
    expect(resolveEmbodiedPreference(approved, "手を振ってください！").waveScale).toBe(1.2);
  });

  it.each([
    "今回は小さく手を振って",
    "私は大きく手を振ってくれる方が好きじゃない",
    "大きく手を振ってくれる方が好き？",
    "「大きく手を振ってくれる方が好き」",
  ])("does not learn non-preferences from stored rows: %s", (content) => {
    expect(resolveEmbodiedPreference([record("unknown", content)]).waveSource).toBe("default");
  });

  it("does not execute quoted or hypothetical commands", () => {
    expect(isWaveRequest("「小さく手を振って」")).toBe(false);
    expect(resolveWaveRequest("もし小さく手を振って")).toBeNull();
  });

  it("measurably changes the same wave movement on the next occurrence", () => {
    const peak = (items: readonly PersistentMemoryItem[], message = ""): number => {
      const animation = new ExpressiveMotionController();
      animation.setEnabled(true);
      const { waveScale } = resolveEmbodiedPreference(items, message);
      expect(animation.reactToWave("idle", waveScale)).toBe(true);
      let maximum = 0;
      for (let i = 0; i < 120; i += 1) {
        const pose = animation.update(1 / 60, "idle");
        maximum = Math.max(maximum, Math.abs(pose?.rightHandRoll ?? 0));
      }
      return maximum;
    };
    const approved = [record("approved", BIG)];
    const baseline = peak([]);
    expect(baseline).toBeGreaterThan(0);
    expect(peak(approved) / baseline).toBeCloseTo(1.2);
    expect(peak(approved, "今回は小さく手を振って") / baseline).toBeCloseTo(0.72);
    expect(peak([record("approved", BIG, { enabled: false })])).toBeCloseTo(baseline);
  });
});
