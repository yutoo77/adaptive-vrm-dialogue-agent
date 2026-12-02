import { describe, expect, it } from "vitest";
import type { TurnVisualContext } from "../dialogue/types";
import {
  guardSharedFocus, isColorQuestion, isCurrentObservation, isEllipticalRegionQuestion, isVisualTopicEnd,
  observedObjectLabels, observedRegion, projectedAttention, uniqueRegionalFocus, visualRegionReference,
} from "./sharedFocus";

const context: TurnVisualContext = {
  target_id: "original", allow_openai_description: false, focus_index: 0,
  observation: {
    description: "青いコップと緑のノート", visibility: "visible",
    objects: [
      { label: "コップ", color: "青", position: "left" },
      { label: "ノート", color: "緑", position: "right" },
      { label: "不明なもの", color: null, position: "unknown" },
    ],
  },
};

describe("grounded visual focus", () => {
  it("does not let a prior target, revised observation or revoked permission direct a new stage", () => {
    const { observation } = context;
    const direction = { intent: "curiosity", intensity: .4, focus: "shared" } as const;
    for (const valid of [
      isCurrentObservation(context, "replacement", observation, 0, true),
      isCurrentObservation(context, "original", { ...observation }, 0, true),
      isCurrentObservation(context, "original", observation, 1, true),
      isCurrentObservation(context, "original", observation, 0, false),
    ]) {
      expect(valid).toBe(false);
      expect(guardSharedFocus(direction, valid)).toEqual({ ...direction, focus: "partner" });
    }
    expect(guardSharedFocus(direction, isCurrentObservation(context, "original", observation, 0, true))).toBe(direction);
  });

  it("looks farther right for a right-hand selection and does not invent a region", () => {
    const image = { left: 80, top: 270, width: 150, height: 90 };
    const viewport = { left: 30, top: 20, width: 720, height: 540 };
    const left = projectedAttention(image, viewport, observedRegion(context))!;
    const right = projectedAttention(image, viewport, observedRegion({ ...context, focus_index: 1 }))!;
    const center = projectedAttention(image, viewport, null)!;
    expect(left.x).toBeLessThan(center.x);
    expect(right.x).toBeGreaterThan(center.x);
    expect(left.y).toBeCloseTo(right.y);
    expect(observedRegion({ ...context, focus_index: 2 })).toBeNull();
    expect(observedRegion({ ...context, focus_index: 9 })).toBeNull();
    expect(projectedAttention(image, { ...viewport, width: 0 }, null)).toBeNull();
    expect(projectedAttention({ ...image, left: Number.NaN }, viewport, null)).toBeNull();
    expect(projectedAttention({ ...image, top: 999 }, viewport, null)).toBeNull();
  });

  it("distinguishes explicit shared regions from conversation-only bare regions and refuses multiple matches", () => {
    expect(visualRegionReference("  この画像の右端にあるものは？")).toEqual({ region: "right", qualified: true });
    expect(visualRegionReference("左のカップは？")).toEqual({ region: "left", qualified: false });
    expect(visualRegionReference("図の真ん中を見て")).toEqual({ region: "center", qualified: true });
    expect(visualRegionReference("昨日、右のものを読みました。")).toBeNull();
    const objects = context.observation.objects!;
    expect(uniqueRegionalFocus(objects, "right")).toBe(1);
    expect(uniqueRegionalFocus([...objects, { ...objects[1]! }], "right")).toBeNull();
    expect(uniqueRegionalFocus(objects, "center")).toBeNull();
  });

  it("names repeated observations without inventing an additional coordinate", () => {
    const mug = { label: "カップ", color: "青", position: "left" } as const;
    expect(observedObjectLabels([mug, mug, { ...mug, position: "right" }])).toEqual([
      "カップ（左・青）の候補1", "カップ（左・青）の候補2", "カップ（右・青）",
    ]);
  });

  it("picks naturally phrased directions but only carries colour for bare continuations", () => {
    expect(visualRegionReference("右のほうは何色？")).toEqual({ region: "right", qualified: false });
    expect(visualRegionReference("じゃあ左は？")).toEqual({ region: "left", qualified: false });
    expect(visualRegionReference("今の写真の右端も？")).toEqual({ region: "right", qualified: true });
    expect(visualRegionReference("「じゃあ左は？」と書いて")).toBeNull();
    expect(visualRegionReference("「この画像の左は？")).toBeNull();
    expect(visualRegionReference("`左のカップは？`と書いて")).toBeNull();
    expect(visualRegionReference("右手を上げる")).toBeNull();
    expect(isColorQuestion("右のほうは何色？")).toBe(true);
    expect(isEllipticalRegionQuestion("では左側も？")).toBe(true);
    expect(isEllipticalRegionQuestion("じゃあ左の形は？")).toBe(false);
    expect(isVisualTopicEnd("ところで明日の予定なんだけど")).toBe(true);
    expect(isVisualTopicEnd("「ところで」と言った")).toBe(false);
  });
});
