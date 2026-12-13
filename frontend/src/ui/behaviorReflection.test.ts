import { expect, it } from "vitest";
import { adjustmentPresentation, learnedAdjustment, parseBehaviorReflection, rollbackPresentation } from "./BehaviorReflectionPanel";
import { ownerWishes, policyUse } from "./ReflectionPanel";
import { wishPresentation } from "./notebookPresentation";

it("describes eligibility, not a promise to apply a policy on every turn", () => {
  expect(policyUse(false, true, true)).toMatchObject({ state: "off", label: "記憶の利用停止中" });
  expect(policyUse(true, false, false).state).toBe("off");
  expect(policyUse(true, false, true)).toEqual({ state: "limited", label: "話す速さを除き参照" });
  expect(policyUse(true, true, false)).toEqual({ state: "eligible", label: "場面に応じて参照" });
});

const id = "a".repeat(32);
const scope = { id, scene: "development", facet: "motion" };
const observation = { ...scope, observed: "通常", valuation: "控えめな方向", quote: "さっきの身振りは少し大きすぎた。" };
const state = { enabled: true, observations: [observation], evidence: [observation], policies: [], hypotheses: [
  { ...scope, current: "通常", proposed: null, status: "conflict", support: ["通常：控えめな方向"],
    opposition: ["通常：この振る舞いを支持"], uncertainty: "行動の影響かは分かりません。" },
] };

it("separates stored owner requests, paused requests and hypotheses using provenance rather than wording", () => {
  const row = {
    id, content: "接し方：相談では最後まで話を聞く。", source: "manual", created_at: "", updated_at: "",
    use_count: 0, facet: "preference", kind: "semantic",
  } as const;
  const wish = { ...row, automatic_evidence: { origin: "owner_adaptation", signals: [] } };
  expect(ownerWishes([row, { ...row, automatic_evidence: { origin: "owner_hypothesis", signals: [] } },
    wish, { ...wish, id: "paused", enabled: false }])).toEqual([
    { id, content: "相談では最後まで話を聞く。", enabled: true },
    { id: "paused", content: "相談では最後まで話を聞く。", enabled: false },
  ]);
});

it("describes the learned change without presenting a rating as an owner instruction", () => {
  const row = { id, scene: "learning", enabled: true, revisable: true };
  expect(adjustmentPresentation({ ...row, facet: "explanation", value: "具体例から" }))
    .toEqual({ when: "勉強のとき", text: "具体例から始める" });
  expect(learnedAdjustment({ ...row, facet: "speech_rate", value: "0" })).toBe("勉強のときは少しゆっくり話す");
  expect(learnedAdjustment({ ...row, facet: "speech_rate", value: "既定" })).toBe("勉強のときは設定どおりの速さで話す");
  expect(learnedAdjustment({ ...row, scene: "general", facet: "speech_rate", value: "slower_speech" })).toBe("普段は少しゆっくり話す");
});

it("abbreviates only known wish descriptions and separates the occasion from the change", () => {
  expect(wishPresentation("学習ではこの場面では普段の声より少しゆっくり話す。"))
    .toEqual({ when: "勉強のとき", text: "少しゆっくり話す" });
  const custom = "いつもより少しゆっくり話すのは、今日はやめてね。";
  expect(wishPresentation(custom)).toEqual({ when: "伝えた希望", text: custom });
  const row = { id, scene: "learning", enabled: true, revisable: true };
  expect(adjustmentPresentation({ ...row, facet: "speech_rate", value: "少しゆっくり" }))
    .toEqual({ when: "勉強のとき", text: "少しゆっくり話す" });
});

it("keeps observed quotation separate from saved categorical evidence and retains conflicting assessment", () => {
  const result = parseBehaviorReflection(state);
  expect(result?.observations[0]?.quote).toBe(observation.quote);
  expect(result?.evidence[0]).not.toHaveProperty("quote");
  expect(result?.hypotheses[0]).toMatchObject({
    status: "conflict", proposed: null, support: state.hypotheses[0]!.support, opposition: state.hypotheses[0]!.opposition,
  });
});

it("rejects malformed snapshots and ignores invalid per-row identifiers rather than constructing an action", () => {
  expect(parseBehaviorReflection({ ...state, enabled: "true" })).toBeNull();
  expect(parseBehaviorReflection({ ...state, evidence: {} })).toBeNull();
  expect(parseBehaviorReflection({ ...state, observations: [...new Array(97).fill(observation)] })).toBeNull();
  const result = parseBehaviorReflection({
    ...state, observations: [{ ...observation, id: "../memory" }, { ...observation, scene: "__proto__" }],
    hypotheses: [{ ...state.hypotheses[0], support: [false] }],
    policies: [{ ...scope, value: "通常", enabled: true, revisable: true, has_previous: true }],
  });
  expect(result?.observations).toEqual([]);
  expect(result?.hypotheses).toEqual([]);
  expect(result?.policies[0]?.has_previous).toBe(true);
});

it("previews only an eligible previous value supplied for this adjustment", () => {
  const row = { id, scene: "learning", facet: "speech_rate", value: "少しゆっくり", enabled: true, revisable: true };
  const preview = (fields: object) => {
    const policies = [{ ...row, ...fields }, { ...row, id: "b".repeat(32), enabled: false, value: "少し速め" }];
    return rollbackPresentation(parseBehaviorReflection({ ...state, policies })!.policies[0]!);
  };
  expect(preview({ has_previous: true }).previous).toBeNull();
  expect(preview({ has_previous: true, previous_value: null }).previous).toBeNull();
  expect(preview({ has_previous: false, previous_value: "既定" }).previous).toBeNull();
  expect(preview({ has_previous: true, previous_value: "既定" })).toMatchObject({
    previous: "設定どおりの速さ", current: "少しゆっくり", open: "前の速さに戻す",
  });
});
