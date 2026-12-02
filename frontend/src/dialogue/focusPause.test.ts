import { describe, expect, it } from "vitest";
import { focusPauseDuration, initiativePauseCommand } from "./focusPause";

describe("temporary initiative control", () => {
  it.each([
    ["今は作業に集中したい。次に何をするかは後で。", "focus"],
    ["いまは、作業に集中するから、返信はあとで読むね。", "focus"],
    ["少しの間、静かにしてね。", "quiet"],
    ["もう話しかけていいよ。", "resume"],
    ["提案を再開して", "resume"],
    ["「今は作業に集中したい」と表示して", null],
    ["今は作業に集中したいわけではない。", null],
    ["明日は作業に集中したい", null],
    ["もう話しかけていいよ、と表示して", null],
  ])("reads explicit and current intent: %s", (text, expected) => {
    expect(initiativePauseCommand(text)).toBe(expected);
  });

  it("bounds owner-selected durations", () => {
    expect(["5", "15", "30", "0", "Infinity"].map(focusPauseDuration)).toEqual(
      [300_000, 900_000, 1_800_000, 900_000, 900_000],
    );
  });
});
