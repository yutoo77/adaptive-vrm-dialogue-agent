import { describe, expect, it } from "vitest";
import { captionBreaks, createCaptionFlow } from "./captionFlow";

function wrap(copy: string, width: number) {
  const points = [0, ...captionBreaks(copy, width, 4, part => part === " " ? 0.5 : 1)];
  return points.map((start, i) => copy.slice(start, points[i + 1]));
}

describe("wall typography", () => {
  it("keeps words together without inserting punctuation into delivery text", () => {
    const original = "よかったら、今日ちょっと心に残ったこと、ひとつ聞かせてくれる？";
    for (const width of [10, 11, 12, 13, 14, 15]) {
      const lines = wrap(original, width);
      expect(lines.join("")).toBe(original);
      expect(lines.join("/")).not.toMatch(/ちょっ\/と|ひ\/とつ|\/[、。？]/u);
      expect(lines.length).toBeLessThanOrEqual(4);
    }
  });
  it("leaves room for an ellipsis at the end of the visible prefix only", () => {
    const text = "開場前の会場には、色とりどりの看板が並んでいた。";
    const [cut] = captionBreaks(text, 12, 1, () => 1);
    expect(text.slice(0, cut)).toBe("開場前の会場には、");
    expect(captionBreaks(text, text.length, 1, () => 1)).toEqual([]);
  });
  it("keeps already-read lines in place and starts afresh at a new width", () => {
    const flow = createCaptionFlow();
    const sample = "朝のうちに、みんなで考えていた展示のことだけど、落ち着いた空間が広がるよ。";
    const first = flow(sample.slice(0, 15), 11, 2, () => 1, "a");
    expect(first).toHaveLength(1);
    expect(flow(sample, 11, 2, () => 1, "a")[0]).toBe(first[0]);
    expect(flow(sample, 20, 2, () => 1, "a")).toEqual(captionBreaks(sample, 20, 2, () => 1));
    expect(flow("うん。", 20, 2, () => 1, "a")).toEqual([]);
  });
  it("preserves explicit breaks, emoji, punctuation and the tail for reading", () => {
    for (const copy of ["うん", "「春だね」\nそう、散歩しよう。", "ねぇ、👩‍💻のしごととOpenAIのAPIについて教えて", "緑のそよ風".repeat(900)]) {
      const lines = wrap(copy, 9);
      expect(lines.join("")).toBe(copy);
      expect(lines.length).toBeLessThanOrEqual(5);
      expect(lines.join("/")).not.toMatch(/👩\/|\u200d\/|\/[」？、。]/u);
    }
  });
});
