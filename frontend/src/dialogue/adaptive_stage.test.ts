import { describe, expect, it } from "vitest";
import { parseStageDirection, policyWave, stageFactors } from "./AdaptiveStage";

describe("server-authored turn direction", () => {
  it("maps bounded motion, expression, gaze and backchannel levels", () => {
    const direction = parseStageDirection({
      scene: "consultation", intent: "serious", intensity: 0.34,
      policy: {
        scene: "consultation", wave: "less", motion: "less", frequency: "less", expression: "normal",
        backchannel: "less", gaze: "more", detail: "normal", sources: { wave: "current", motion: "approved" },
      },
    });
    expect(direction?.intent).toBe("serious");
    expect(stageFactors(direction?.policy)).toEqual({
      movement: 0.74, frequency: 0.58, expression: 1, backchannel: 0.56, attention: 1.18,
    });
    expect(policyWave(direction?.policy, 1.2)).toBe(0.72);
  });

  it("rejects unbounded or unrecognized direction and leaves default motion intact", () => {
    expect(parseStageDirection({ scene: "general", intent: "script", intensity: 0.5 })).toBeNull();
    expect(parseStageDirection({ scene: "general", intent: "greeting", intensity: Infinity })).toBeNull();
    expect(stageFactors(null)).toEqual({});
    expect(policyWave(null, 1.2)).toBe(1.2);
  });
});
