import { describe, expect, it } from "vitest";
import type { CharacterState } from "../types/character";
import { EmbodiedPresence, SPEECH_SETTLE_SECONDS } from "./EmbodiedPresence";
import { StageDirector } from "./StageDirector";

const STEP = 1 / 60;

function director(): StageDirector {
  const actor = new StageDirector();
  actor.setEnabled(true);
  return actor;
}

function frameAfter(actor: StageDirector, seconds: number, state: CharacterState) {
  const count = Math.round(seconds / STEP);
  for (let frame = 1; frame < count; frame += 1) actor.update(STEP, state);
  return actor.update(STEP, state)!;
}

describe("turn-taking presence", () => {
  it("keeps the last breathing posture between phrases and unwinds it on completion without a new lean", () => {
    const presence = new EmbodiedPresence();
    const options = { intensity: .63, partnerVisible: true, allowGlance: true, restrained: true };
    let before = 0;
    for (let frame = 0; frame < 42; frame += 1) {
      before = presence.update(STEP, "speaking", options).chestPitch;
    }
    expect(before).toBeGreaterThan(.006);
    let held: number = presence.update(STEP, "between-phrases", options).chestPitch;
    expect(held).toBeCloseTo(before, 5);
    for (let frame = 0; frame < 20; frame += 1) {
      held = presence.update(STEP, "between-phrases", options).chestPitch;
    }
    expect(held / before).toBeGreaterThan(.91);
    for (let frame = 0; frame < Math.round(SPEECH_SETTLE_SECONDS / STEP); frame += 1) {
      const next = presence.update(STEP, "settling", options).chestPitch;
      expect(next).toBeLessThanOrEqual(held);
      held = next;
    }
    expect(held / before).toBeLessThan(.42);
  });

  it("settles after orienting in a long listen, and leaves a short wait facing the partner", () => {
    const actor = director();
    actor.setListening(true);
    const entrance = frameAfter(actor, .75, "listening").chestPitch;
    const listening = frameAfter(actor, 2, "listening");
    expect(entrance - listening.chestPitch).toBeGreaterThan(.008);
    expect(listening.chestPitch).toBeGreaterThan(.026);
    expect(actor.motion).toBeNull();
    actor.setListening(false);
    const quick = frameAfter(actor, .70, "thinking");
    expect(quick.headYaw).toBe(0);
    expect(actor.compositionalGazeX).toBe(0);
    expect(actor.motion).toBeNull();
  });

  it("plays at most one reflection per wait, with left, right, and lowered alternatives", () => {
    const actor = director();
    const glances = [];
    for (let turn = 0; turn < 3; turn += 1) {
      frameAfter(actor, 3.25, "thinking");
      glances.push({ x: actor.compositionalGazeX, y: actor.compositionalGazeY });
      frameAfter(actor, 8, "thinking");
      expect(Math.abs(actor.compositionalGazeX)).toBeLessThan(.001);
      expect(Math.abs(actor.compositionalGazeY)).toBeLessThan(.001);
      expect(actor.motion).toBeNull();
      frameAfter(actor, .2, "idle");
    }
    expect(glances[0]!.x).toBeLessThan(-.045);
    expect(glances[1]!.x).toBeGreaterThan(.040);
    expect(Math.abs(glances[2]!.x)).toBeLessThan(.015);
    expect(glances[2]!.y).toBeLessThan(-.052);
  });

  it("keeps quiet preferences and lets shared attention invalidate a pending glance", () => {
    const quiet = director();
    quiet.setPreferences({ frequency: 0, movement: .58, backchannel: 0 });
    frameAfter(quiet, 3, "thinking");
    expect(quiet.compositionalGazeX).toBe(0);
    expect(quiet.reactToNod("listening")).toBe(false);

    const shared = director();
    frameAfter(shared, 1.2, "thinking");
    shared.setAttention({ x: .25, y: -.12 });
    expect(frameAfter(shared, .65, "thinking").headYaw).toBeGreaterThan(.12);
    expect(shared.motion).toBe("focus");
    shared.setAttention(null);
    expect(Math.abs(frameAfter(shared, 1.3, "thinking").headYaw)).toBeLessThan(.001);
    expect(Math.abs(shared.compositionalGazeX)).toBeLessThan(.001);
  });

  it("crossfades posture weight when a genuine acknowledgement enters over listening", () => {
    const actor = director();
    actor.setListening(true);
    const before = frameAfter(actor, 2, "listening").chestPitch;
    expect(actor.reactToNod("listening")).toBe(true);
    const entering = actor.update(STEP, "listening")!;
    expect(Math.abs(entering.chestPitch - before)).toBeLessThan(.004);
    expect(frameAfter(actor, .14, "listening").headPitch).toBeGreaterThan(.08);
  });

  it("bridges a playback gap without restarting a gesture and clears the bridge on stop", () => {
    const actor = director();
    actor.setSpeaking(true);
    expect(actor.beginSpeechInterval(1, { intent: "empathy", intensity: .5 }, 850, "speaking"))
      .toBe("reassure");
    frameAfter(actor, .72, "speaking");
    actor.endSpeechInterval(1);
    actor.setSpeaking(false);
    frameAfter(actor, .3, "speaking");
    expect(actor.motion).toBeNull();
    expect(actor.ambientGazeScale).toBeLessThan(.77);
    actor.cancel();
    frameAfter(actor, .1, "idle");
    expect(actor.ambientGazeScale).toBe(1);
    expect(actor.motion).toBeNull();
  });

  it("distinguishes quiet input and decoding without inventing a visible backchannel", () => {
    const actor = director();
    actor.setQuietInput("composing");
    const drafting = { ...frameAfter(actor, 14, "idle") };
    expect(drafting.chestPitch).toBeGreaterThan(.009);
    expect(drafting.chestPitch).toBeLessThan(.015);
    expect(actor.motion).toBeNull();
    actor.setQuietInput("recognizing");
    const decoding = frameAfter(actor, 3, "thinking");
    expect(decoding.chestPitch).toBeGreaterThan(drafting.chestPitch + .009);
    expect(actor.compositionalGazeX).toBe(0);
    expect(actor.motion).toBeNull();
    actor.cancel();
    expect(frameAfter(actor, 1, "idle").chestPitch).toBe(0);
  });

  it("lets a new draft supersede a silent reply gesture without replaying it after the draft pause", () => {
    const actor = director();
    actor.setDirection("explanation");
    frameAfter(actor, .1, "explaining");
    expect(actor.motion).toBe("explain");
    actor.setQuietInput("composing");
    frameAfter(actor, .35, "explaining");
    expect(actor.motion).toBeNull();
    expect(actor.update(STEP, "explaining")!.rightLowerRoll).toBeCloseTo(0, 5);
    frameAfter(actor, 1.5, "explaining");
    actor.setDirection("explanation");
    frameAfter(actor, .6, "explaining");
    expect(actor.motion).toBeNull();
    actor.setQuietInput(null);
    frameAfter(actor, .2, "explaining");
    expect(actor.motion).toBeNull();
  });

  it("lets actual speech keep its timed gesture when the user drafts the next message", () => {
    const actor = director();
    actor.setSpeaking(true);
    expect(actor.beginSpeechInterval(1, { intent: "explanation", intensity: .5 }, 1400, "speaking"))
      .toBe("explain");
    actor.setQuietInput("composing");
    frameAfter(actor, .35, "speaking");
    expect(actor.motion).toBe("explain");
    actor.endSpeechInterval(1);
    actor.setSpeaking(false);
    frameAfter(actor, .6, "idle");
    expect(actor.motion).toBeNull();
  });

  it("does not replay a pending greeting over a genuinely uncued spoken interval", () => {
    const actor = director();
    actor.setDirection("greeting");
    actor.setSpeaking(true);
    expect(actor.beginSpeechInterval(1, null, 1200, "speaking")).toBeNull();
    actor.onTimedCue("small_nod", .75, "speaking");
    expect(frameAfter(actor, .55, "speaking").rightLowerRoll).toBe(0);
    expect(actor.motion).toBeNull();
    actor.endSpeechInterval(1);
    frameAfter(actor, .2, "speaking");
    expect(actor.motion).toBeNull();
  });

  it("keeps the same baseline speaking motion small with an approved preference, even with zero timed cues", () => {
    const normal = director(), quiet = director();
    quiet.setPreferences({ movement: .74 });
    const values = [normal, quiet].map((actor) => {
      actor.setSpeaking(true);
      expect(actor.beginSpeechInterval(1, null, 1200, "speaking")).toBeNull();
      return frameAfter(actor, .6, "speaking").chestPitch;
    });
    expect(values[1]).toBeGreaterThan(0);
    expect(values[0]).toBeGreaterThan(values[1]!);
    expect(normal.motion).toBeNull();
    expect(quiet.motion).toBeNull();
  });
});
