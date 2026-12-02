import { describe, expect, it } from "vitest";

import { decisionPrefill, decisionQuote, isHistoricalStillComparison } from "./sharedDecision";

describe("shared decision drafting", () => {
  it("copies the user's explicit choice and reason, never inventing a topic", () => {
    expect(decisionPrefill("この画像について、夜の机に合うから、青いランプにする。")).toEqual({
      choice: "青いランプ", reason: "夜の机に合う",
    });
    expect(decisionPrefill("白い図に決めた。理由は数字が読みやすいから。")).toEqual({
      choice: "白い図", reason: "数字が読みやすい",
    });
  });

  it.each([
    "この画像について、一緒に考えて",
    "夜の机に合うそうだから、青いランプにする？",
    "もし買うなら、夜の机に合うから、青いランプにする。",
    "「夜の机に合うから、青いランプにする」と言った。",
    "夜の机に合うから、青いランプじゃなく白いランプにする。",
  ])("does not prefill ambiguous or quoted evidence: %s", (message) => {
    expect(decisionPrefill(message)).toEqual({});
  });

  it("does not copy a long transcript into the review", () => {
    expect(decisionQuote(" 選んだよ。 ")).toBe("選んだよ。");
    expect(decisionQuote("あ".repeat(181))).toBe("");
  });
});

describe("historical comparisons", () => {
  it.each([
    "昨日のとどっちがよさそう？",
    "昨日選んだのと、いま見せてるのを比べて",
    "昨日の読書灯の決め手を思い出して、いまの候補と比べて",
    "前回一緒に選んだのと、今のどっち？",
  ])("allows an explicit current-versus-past comparison: %s", (message) => {
    expect(isHistoricalStillComparison(message)).toBe(true);
  });

  it.each([
    "昨日の照明を選んだ理由は？",
    "昨日はどっちを選んだっけ？",
    "前回は何が違った？",
    "昨日と今の天気はどう違う？",
    "昨日のと今日の天気どっちがよさそう？",
    "二つを比べて",
    "『昨日のとどっちがよさそう？』って言った",
    "前回のものと今のものは比べないで",
  ])("does not mark a history-only or absent comparison as current: %s", (message) => {
    expect(isHistoricalStillComparison(message)).toBe(false);
  });
});
