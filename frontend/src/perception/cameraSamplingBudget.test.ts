import { expect, it } from "vitest";
import { CameraSamplingBudget } from "./CameraSamplingBudget";
import type { CameraGestureKind } from "./CameraGestureRouter";

it("backs off repeated late frames without blocking the healthy detector", () => {
  const budget = new CameraSamplingBudget();
  budget.observe("wave", 0, 400, 390);
  expect(budget.allows("wave", 400)).toBe(true);
  budget.observe("wave", 500, 901, 390);
  expect(budget.retryAt("wave")).toBe(2101);
  expect(budget.allows("wave", 2100)).toBe(false);
  expect(budget.allows("wave", 2101)).toBe(true);
  expect(budget.allows("nod", 901)).toBe(true);

  budget.observe("wave", 2200, 2600, 394);
  budget.observe("wave", 2700, 3120, 400);
  expect(budget.retryAt("wave")).toBe(5520);
  budget.reset("wave");
  expect(budget.allows("wave", 3120)).toBe(true);
});

it("isolates intermittent cold/heavy frames instead of suspending immediately", () => {
  const budget = new CameraSamplingBudget();
  budget.observe("nod", 0, 300, 290);
  budget.observe("nod", 400, 430, 29);
  budget.observe("nod", 500, 700, 180);
  budget.observe("nod", 800, 1000, 180);
  expect(budget.allows("nod", 1000)).toBe(true);
  budget.observe("nod", 1100, 1300, 180);
  expect(budget.allows("nod", 2499)).toBe(false);
  expect(budget.allows("nod", 2500)).toBe(true);
});

it("preserves more timely face samples in a fake shared serialized frame loop", () => {
  function run(backoff: boolean): { wave: number; nod: number } {
    const budget = new CameraSamplingBudget();
    const kinds = ["wave", "nod"] as const;
    const count = { wave: 0, nod: 0 };
    let now = 0, next = 0;
    while (now < 10_000) {
      let chosen: CameraGestureKind | undefined;
      for (let i = 0; i < kinds.length; i += 1) {
        const index = (next + i) % kinds.length;
        const kind = kinds[index]!;
        if (!backoff || budget.allows(kind, now)) {
          chosen = kind;
          next = (index + 1) % kinds.length;
          break;
        }
      }
      if (!chosen) { now += 125; continue; }
      const workMs = chosen === "wave" ? 425 : 36;
      count[chosen] += 1;
      const finished = now + workMs;
      budget.observe(chosen, now, finished, workMs);
      now = Math.max(now + 125, finished); // no second in-flight job or catch-up queue.
    }
    return count;
  }
  const baseline = run(false);
  const result = run(true);
  expect(result.nod).toBeGreaterThan(baseline.nod * 2);
  expect(result.wave).toBeGreaterThan(2); // retries after cooling off; not a permanent disable.
  expect(result.wave).toBeLessThan(baseline.wave);
});
