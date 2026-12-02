import { describe, expect, it } from "vitest";
import { parseSpeechStageCue, parseStageDirection } from "../dialogue/AdaptiveStage";
import { StageDirector } from "./StageDirector";
import type { StageDeliveryCue } from "./stagecraftTypes";

const STEP = 1 / 60;
function director(): StageDirector {
  const result = new StageDirector();
  result.setEnabled(true);
  return result;
}
function at(director: StageDirector, ticks: number) {
  for (let tick = 1; tick < ticks; tick += 1) director.update(STEP, "explaining");
  return { ...director.update(STEP, "explaining")! };
}
function measure(cue?: StageDeliveryCue) {
  const actor = director();
  actor.setDirection("celebrate", .65, cue);
  let end = 0;
  let armPeak = 0;
  let facePeak = 0;
  for (let tick = 0; tick < 120; tick += 1) {
    const frame = actor.update(STEP, "explaining")!;
    if (actor.motion) end = tick;
    armPeak = Math.max(armPeak, Math.abs(frame.rightLowerRoll));
    facePeak = Math.max(facePeak, frame.cueWeight * frame.expressionGain);
  }
  return { end, armPeak, facePeak };
}

describe("bounded delivery cues", () => {
  it("validates optional fields without weakening the previous direction contract", () => {
    const oldJson = { intent: "explanation", scene: "learning", intensity: .6, policy: null };
    expect(parseStageDirection(oldJson)).toEqual(oldJson);
    expect(parseStageDirection({ ...oldJson, delivery: null, focus: null })).toEqual(oldJson);
    expect(parseStageDirection({ ...oldJson, delivery: "warm", focus: "shared" }))
      .toEqual({ ...oldJson, delivery: "warm", focus: "shared" });
    expect(parseStageDirection({ ...oldJson, delivery: "run-javascript" })).toBeNull();
    expect(parseStageDirection({ ...oldJson, focus: { x: 2500 } })).toBeNull();
    expect(parseStageDirection({ ...oldJson, intensity: .73, delivery: "warm" })).toBeNull();
  });

  it("uses steady and partner as backwards-compatible defaults", () => {
    expect(measure()).toEqual(measure({ delivery: "steady", focus: "partner" }));
  });

  it("varies arm strength, facial accent and pacing without changing the authored motion", () => {
    const animated = measure({ delivery: "animated" });
    const subdued = measure({ delivery: "subdued" });
    expect(animated.armPeak).toBeGreaterThan(subdued.armPeak * 1.55);
    expect(animated.facePeak).toBeGreaterThan(subdued.facePeak * 1.6);
    expect(animated.end).toBeLessThan(subdued.end - 10);
    expect(animated.armPeak).toBeLessThanOrEqual(2.66);
    expect(subdued.armPeak).toBeLessThan(.35);
  });

  it("regards cautious posture and a serious turn as authoritative over animated metadata", () => {
    const calm = director();
    const forced = director();
    calm.setDirection("serious", .65, { delivery: "subdued" });
    forced.setDirection("serious", .65, { delivery: "animated", focus: "reflective" });
    expect(at(calm, 42)).toEqual(at(forced, 42));
    expect(forced.motion).toBe("listen");
    const stance = director();
    stance.setDirection("agreement", .65, { delivery: "animated" });
    for (let tick = 0; tick < 15; tick += 1) stance.update(STEP, "happy");
    expect(stance.motion).toBe("nod");
    stance.update(STEP, "cautious");
    expect(stance.motion).toBeNull();
  });

  it("reflective focus blends out and leaves future previews and cues unmodified", () => {
    const reflector = director();
    const partner = director();
    reflector.setDirection("explanation", .65, { focus: "reflective" });
    partner.setDirection("explanation", .65, { focus: "partner" });
    expect(at(reflector, 32).headYaw).toBeLessThan(at(partner, 32).headYaw - .02);
    const prior = reflector.compositionalGazeX;
    expect(prior).toBeLessThan(-.015);
    reflector.finishTurn();
    reflector.update(STEP, "explaining");
    expect(Math.abs(prior - reflector.compositionalGazeX)).toBeLessThan(.01);
    at(reflector, 18);
    expect(reflector.compositionalGazeX).toBe(0);
    reflector.preview("explain", "explaining");
    expect(at(reflector, 32).headYaw).toBe(0);
  });

  it("never invents a gaze target when the shared focus has no actual target", () => {
    const shared = director();
    shared.setDirection("explanation", .65, { focus: "shared" });
    expect(at(shared, 29).headYaw).toBe(0);
    expect(shared.motion).toBe("explain");
    shared.setAttention({ x: .28, y: .04 });
    expect(at(shared, 36).headYaw).toBeGreaterThan(.13);
    expect(shared.motion).toBe("focus");
    shared.cancel();
    expect(at(shared, 18).headYaw).toBe(0);
    expect(shared.motion).toBeNull();
  });
});

describe("actual speech interval stage", () => {
  const celebrate = { intent: "celebrate", intensity: .55, delivery: "animated" } as const;

  it("does not jump from a peak smile to a surprise expression between spoken cues", () => {
    const actor = director();
    actor.setDirection("celebrate", .65, { delivery: "animated" });
    const smile = at(actor, 30);
    expect(smile.cueFace).toBe("happy");
    expect(smile.cueWeight).toBeGreaterThan(.3);
    expect(actor.beginSpeechInterval(1,
      { intent: "surprise", intensity: .55, delivery: "warm" }, 1300, "speaking")).toBe("surprise");
    const first = actor.update(STEP, "speaking")!;
    expect(Math.abs(first.expressionGain - smile.expressionGain)).toBeLessThan(.01);
    const blend = Array.from({ length: 25 }, () => ({ ...actor.update(STEP, "speaking")! }));
    const boundary = blend.find(({ cueFace }) => cueFace === "surprised");
    expect(boundary?.cueWeight).toBeLessThan(.06);
    expect(blend.at(-1)).toMatchObject({ cueFace: "surprised" });
    expect(blend.at(-1)?.cueWeight).toBeGreaterThan(.2);
  });

  it("hands a shared aim from the initial glance to the audible phrase and releases it", () => {
    const towardLeft = director();
    const towardRight = director();
    const direction = { intent: "curiosity", intensity: .45, focus: "shared" } as const;
    for (const [actor, x] of [[towardLeft, -.24], [towardRight, -.10]] as const) {
      actor.setAttention({ x, y: 0 });
      expect(actor.motion).toBe("focus");
      actor.setAttention({ x, y: 0 }, true);
      expect(actor.motion).toBeNull();
      expect(actor.beginSpeechInterval(1, direction, 1200, "speaking")).toBe("focus");
    }
    expect(at(towardLeft, 25).headYaw).toBeLessThan(at(towardRight, 25).headYaw - .02);
    towardLeft.endSpeechInterval(1);
    towardLeft.setAttention(null);
    expect(at(towardLeft, 20).headYaw).toBe(0);
  });

  it("validates only a bounded typed interval packet", () => {
    const event = { type: "stage_cue", segment_index: 2, text: "やったね。", direction: celebrate };
    expect(parseSpeechStageCue(event)).toEqual(event);
    expect(parseSpeechStageCue({ ...event, segment_index: 3 })).toBeNull();
    expect(parseSpeechStageCue({ ...event, direction: { ...celebrate, intensity: .56 } })).toBeNull();
    expect(parseSpeechStageCue({ ...event, text: "🍵".repeat(110) })).not.toBeNull();
    expect(parseSpeechStageCue({ ...event, text: "🍵".repeat(111) })).toBeNull();
    expect(parseSpeechStageCue({ ...event, text: " やったね。 " })).toBeNull();
    expect(parseSpeechStageCue({ ...event, direction: { intent: "wave", intensity: .45 } })).toBeNull();
    expect(parseSpeechStageCue({ ...event, type: "text_delta" })).toBeNull();
  });

  it("arbitrates actual sequential clips, releasing early on stop and ignoring an old end", () => {
    const actor = director();
    expect(actor.beginSpeechInterval(1, celebrate, 1000, "thinking")).toBeNull();
    expect(actor.beginSpeechInterval(1, celebrate, 1000, "speaking")).toBe("delight");
    expect(Math.abs(at(actor, 36).rightLowerRoll)).toBeGreaterThan(.1);
    actor.endSpeechInterval(1);
    expect(actor.motion).toBeNull();
    expect(actor.beginSpeechInterval(2, { intent: "empathy", intensity: .5 }, 950, "speaking")).toBe("reassure");
    actor.endSpeechInterval(1);
    expect(actor.motion).toBe("reassure");
    actor.endSpeechInterval(2);
    expect(actor.motion).toBeNull();
    const resting = at(actor, 18);
    expect(resting.rightLowerRoll).toBe(0);
    expect(resting.headYaw).toBe(0);
  });

  it("allows neither timeline fallback during a cue nor visible animation in reduced/cautious states", () => {
    const actor = director();
    actor.setReducedMotion(true);
    expect(actor.beginSpeechInterval(1, celebrate, 2000, "speaking")).toBeNull();
    actor.setReducedMotion(false);
    expect(actor.beginSpeechInterval(2, celebrate, 2000, "cautious")).toBeNull();
    actor.onTimedCue("soft_bounce", .6, "happy");
    expect(actor.motion).toBeNull();
    actor.endSpeechInterval(2);
    expect(actor.beginSpeechInterval(3, celebrate, 130, "speaking")).toBeNull();
    actor.endSpeechInterval(3);
    expect(actor.beginSpeechInterval(4, { intent: "serious", intensity: .55, delivery: "animated" }, 800, "speaking"))
      .toBe("listen");
    at(actor, 50);
    expect(actor.motion).toBeNull();
  });

  it("holds the authored pose before the media clock advances, and retimes a nearby measured phrase", () => {
    const aligned = director();
    const reference = director();
    let audioMs = 0;
    const direction = { intent: "explanation", intensity: .5 } as const;
    expect(aligned.beginSpeechInterval(1, direction, 1800, "speaking", {
      nowMs: () => audioMs, phraseBoundariesMs: [560, 1120],
    })).toBe("explain");
    expect(reference.beginSpeechInterval(1, direction, 1800, "speaking", {
      nowMs: () => 460, phraseBoundariesMs: [1120],
    })).toBe("explain");
    expect(at(aligned, 72).rightLowerRoll).toBe(0);
    expect(aligned.motion).toBe("explain");
    audioMs = 560;
    expect(at(aligned, 1).rightLowerRoll).toBeCloseTo(at(reference, 72).rightLowerRoll, 5);
    aligned.endSpeechInterval(1);
    expect(aligned.motion).toBeNull();
  });

  it("sustains low-amplitude listening/thinking posture and releases it without adding repeated gestures", () => {
    const actor = director();
    actor.setListening(true);
    const listening = at(actor, 175);
    expect(actor.motion).toBeNull();
    expect(listening.chestPitch).toBeGreaterThan(.027);
    expect(actor.ambientGazeScale).toBeLessThan(.45);
    actor.setListening(false);
    let thinking = actor.update(STEP, "thinking")!;
    for (let tick = 0; tick < 250; tick += 1) thinking = actor.update(STEP, "thinking")!;
    expect(actor.motion).toBeNull();
    expect(Math.abs(thinking.headYaw)).toBeGreaterThan(.02);
    expect(Math.abs(thinking.headYaw)).toBeLessThan(.07);
    expect(actor.compositionalGazeY).toBeLessThan(-.015);
    actor.cancel();
    actor.update(STEP, "error");
    expect(actor.compositionalGazeY).toBe(0);
    expect(actor.ambientGazeScale).toBe(1);
    // Completion without an actual speaking pose must not invent a lean.
    actor.settleSpeech();
    expect(at(actor, 24).chestPitch).toBe(0);
    actor.setSpeaking(true);
    const spoken = at(actor, 24).chestPitch;
    actor.setSpeaking(false);
    actor.settleSpeech();
    const releasing = at(actor, 24).chestPitch;
    expect(releasing).toBeGreaterThan(0);
    expect(releasing).toBeLessThan(spoken);
    actor.finishTurn();
    expect(Math.abs(at(actor, 150).chestPitch)).toBeLessThan(.001);
  });
});
