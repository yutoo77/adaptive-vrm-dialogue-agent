import { expect, it } from "vitest";
import { parseBehaviorReflection } from "./BehaviorReflectionPanel";

const id = "a".repeat(32);
const scope = { id, scene: "development", facet: "motion" };
const observation = { ...scope, observed: "通常", valuation: "控えめな方向", quote: "さっきの身振りは少し大きすぎた。" };
const state = { enabled: true, observations: [observation], evidence: [observation], policies: [], hypotheses: [
  { ...scope, current: "通常", proposed: null, status: "conflict", support: ["通常：控えめな方向"],
    opposition: ["通常：この振る舞いを支持"], uncertainty: "行動の影響かは分かりません。" },
] };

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
