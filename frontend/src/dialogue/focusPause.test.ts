import { describe, expect, it } from "vitest";
import { focusPauseDuration, initiativePauseCommand, initiativeQuietDuration } from "./focusPause";

describe("temporary initiative control", () => {
  it.each([
    ["今は作業に集中したい。次に何をするかは後で。", "focus"],
    ["いまは、作業に集中するから、返信はあとで読むね。", "focus"],
    ["少しの間、静かにしてね。", "quiet"],
    ["10分だけ話しかけないで", "quiet"],
    ["今日は話しかけないで", "quiet"],
    ["もう話しかけていいよ。", "resume"],
    ["提案を再開して", "resume"],
    ["「今は作業に集中したい」と表示して", null],
    ["今は作業に集中したいわけではない。", null],
    ["静かにしてほしいわけじゃないよ", null],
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

  it("keeps unspecified quiet paused and expires only at an explicit time", () => {
    expect(initiativeQuietDuration("今は話しかけないで")).toBeNull();
    expect(initiativeQuietDuration("１０分だけ静かにして")).toBe(600_000);
    expect(initiativeQuietDuration("2時間くらい話しかけないで")).toBe(7_200_000);
    expect(initiativeQuietDuration("今日は静かにして", new Date(2026, 11, 5, 23, 55))).toBe(300_000);
  });
});
