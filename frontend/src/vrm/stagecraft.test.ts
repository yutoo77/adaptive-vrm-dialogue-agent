import {
  AnimationClip, AnimationMixer, LoopOnce, NumberKeyframeTrack, Object3D,
} from "three";
import type { VRM } from "@pixiv/three-vrm";
import { describe, expect, it } from "vitest";
import type { CharacterState } from "../types/character";
import { CharacterController } from "./CharacterController";
import { StageDirector } from "./StageDirector";
import { createStageFrame, sampleStageMotion, STAGE_CHANNELS, stageDuration } from "./StageMotionLibrary";
import { STAGE_MOTIONS } from "./stagecraftTypes";

const FRAME = 1 / 60;
const advance = (director: StageDirector, seconds: number, state: CharacterState = "idle") => {
  for (let elapsed = FRAME; elapsed < seconds; elapsed += FRAME) director.update(FRAME, state);
  return director.update(FRAME, state)!;
};
const enabled = () => {
  const director = new StageDirector();
  director.setEnabled(true);
  return director;
};

describe("authored movement cards", () => {
  it("offers 15 meaningfully different bounded trajectories that return to rest", () => {
    const signatures = new Set<string>();
    const sampling = { amplitude: 1.25, compact: 0, direction: 1 as const, focusAmount: 1, attentionY: -.15 };
    const frame = createStageFrame();
    for (const motion of STAGE_MOTIONS) {
      const duration = stageDuration(motion);
      expect(duration).toBeGreaterThan(.5);
      expect(duration).toBeLessThan(3);
      const quarterFrames = [];
      for (let time = 0; time < duration; time += FRAME) {
        sampleStageMotion(motion, time, sampling, frame);
        for (const field of STAGE_CHANNELS) {
          expect(Math.abs(frame[field]), motion + "/" + field).toBeLessThanOrEqual(2.72);
        }
      }
      for (const ratio of [.25, .5, .75]) {
        sampleStageMotion(motion, duration * ratio, sampling, frame);
        quarterFrames.push(STAGE_CHANNELS.map((field) => frame[field].toFixed(2)).join(","));
      }
      signatures.add(quarterFrames.join("|"));
      sampleStageMotion(motion, duration, sampling, frame);
      expect(STAGE_CHANNELS.every((field) => frame[field] === 0)).toBe(true);
    }
    expect(signatures.size).toBe(STAGE_MOTIONS.length);
  });

  it("experiments with clips on proxy animation properties, never direct rig overwrites", () => {
    const root = new Object3D();
    const probe = new Object3D();
    probe.name = "headPitch";
    root.add(probe);
    const mixer = new AnimationMixer(root);
    const clip = new AnimationClip("bow-proxy-probe", .78, [
      new NumberKeyframeTrack("headPitch.rotation[x]", [0, .07, .19, .35, .55, .78],
        [0, -1, 12, 5, -1, 0].map((degrees) => degrees * Math.PI / 180)),
    ]);
    mixer.clipAction(clip).setLoop(LoopOnce, 1).play();
    const pose = createStageFrame();
    const sampling = { amplitude: 1, compact: 0, direction: 1 as const, focusAmount: 1, attentionY: 0 };
    for (const time of [.07, .19, .35, .55]) {
      sampleStageMotion("nod", time, sampling, pose);
      mixer.setTime(time);
      expect(probe.rotation.x).toBeCloseTo(pose.headPitch, 5);
    }
    mixer.stopAllAction();
    mixer.uncacheRoot(root);
  });

  it("does not pause a still-rising arm at a waypoint and mirrors it without changing the timing", () => {
    const frame = createStageFrame();
    const params = { amplitude: 1, compact: 0, direction: 1 as const, focusAmount: 1, attentionY: 0 };
    const samples = [.179, .180, .181].map((time) => {
      sampleStageMotion("explain", time, params, frame);
      return frame.rightLowerRoll;
    });
    const before = (samples[1]! - samples[0]!) * 1000;
    const after = (samples[2]! - samples[1]!) * 1000;
    expect(before).toBeLessThan(-1);
    expect(after).toBeCloseTo(before, 1);
    sampleStageMotion("explain", .55, params, frame);
    const peak = frame.rightLowerRoll;
    const lean = frame.chestPitch;
    sampleStageMotion("explain", .55, { ...params, mirror: true }, frame);
    expect(frame.leftLowerRoll).toBe(-peak);
    expect(frame.rightLowerRoll).toBe(0);
    expect(frame.chestPitch).toBe(lean);
  });
});

describe("one-slot stage director", () => {
  it("is disabled by default and reduced-motion clears any active cue", () => {
    const director = new StageDirector();
    director.setDirection("celebrate");
    expect(director.update(.05, "idle")).toBeNull();
    director.setEnabled(true);
    expect(director.preview("wave", "idle")).toBe(true);
    expect(advance(director, .8).rightLowerRoll).toBeLessThan(-2);
    director.setReducedMotion(true);
    expect(director.motion).toBeNull();
    expect(director.update(.05, "idle")).toBeNull();
    director.setReducedMotion(false);
    expect(advance(director, .3).rightLowerRoll).toBe(0);
  });

  it("can distinguish explanation, turn-taking, empathy and a positive surprise", () => {
    for (const [intent, motion] of [
      ["explanation", "explain"], ["agreement", "nod"], ["empathy", "reassure"],
      ["surprise", "surprise"], ["celebrate", "delight"],
    ] as const) {
      const director = enabled();
      director.setDirection(intent);
      advance(director, .55, "explaining");
      expect(director.motion).toBe(motion);
    }
  });

  it("keeps serious dialogue quiet even when a bright old cue was active", () => {
    const director = enabled();
    director.setDirection("celebrate");
    expect(advance(director, .5, "happy").leftLowerRoll).toBeGreaterThan(.3);
    director.setDirection("serious", .55);
    director.onTimedCue("soft_bounce", 1, "cautious");
    const pose = advance(director, .35, "cautious");
    expect(["listen", "nod"]).toContain(director.motion);
    expect(pose.leftLowerRoll).toBeCloseTo(0, 3);
    expect(director.reactToWave("cautious")).toBe(false);
  });

  it("does not add a cue after a silent timeline marker and varies repetitions", () => {
    const director = enabled();
    director.setDirection("explanation");
    advance(director, .6, "explaining");
    expect(director.motion).toBe("explain");
    advance(director, .9, "explaining");
    expect(director.motion).toBeNull();
    director.onTimedCue("none", 1, "explaining");
    expect(director.motion).toBeNull();
    director.onTimedCue("small_nod", .7, "explaining");
    expect(director.motion).toBe("contrast");
  });

  it("responds to a grounded nod once, suppresses while speaking, and supports zero backchannel", () => {
    const director = enabled();
    expect(director.reactToNod("idle")).toBe(true);
    expect(director.reactToNod("idle")).toBe(false);
    expect(advance(director, .18).headPitch).toBeGreaterThan(.08);
    director.setSpeaking(true);
    expect(director.reactToNod("idle")).toBe(false);
    expect(advance(director, 5).headPitch).toBe(0);
    director.setSpeaking(false);
    director.setPreferences({ backchannel: 0 });
    expect(director.reactToNod("idle")).toBe(false);
  });

  it("blend interruption releases the arm smoothly and cannot replay a stale wave", () => {
    const director = enabled();
    expect(director.reactToWave("idle")).toBe(true);
    const before = advance(director, .8).rightLowerRoll;
    expect(before).toBeLessThan(-2);
    director.setListening(true);
    const first = director.update(FRAME, "listening")!.rightLowerRoll;
    expect(Math.abs(first - before)).toBeLessThan(.15);
    expect(advance(director, .4, "listening").rightLowerRoll).toBe(0);
    director.cancel();
    expect(advance(director, .4).rightLowerRoll).toBe(0);
    expect(director.motion).toBeNull();
  });

  it("focus follows the shared screen side and is released when the target disappears", () => {
    const director = enabled();
    director.setAttention({ x: -.24, y: .2 });
    let pose = advance(director, .61);
    expect(pose.headYaw).toBeLessThan(-.08);
    expect(pose.headPitch).toBeLessThan(0);
    director.setAttention({ x: .24, y: -.2 });
    expect(advance(director, .61).headYaw).toBeGreaterThan(.08);
    director.setAttention(null);
    pose = advance(director, .4);
    expect(pose.headYaw).toBe(0);
    director.setAttention({ x: .24, y: -.2 });
    expect(advance(director, .61).headYaw).toBeGreaterThan(.08);
  });

  it("caps learned axes separately and disables self-initiated idle motion when frequency is zero", () => {
    const director = enabled();
    director.setPreferences({ frequency: 0, movement: -4, expression: 10, attention: Number.NaN });
    expect(advance(director, 20).chestYaw).toBe(0);
    director.setDirection("celebrate");
    advance(director, .6, "happy");
    expect(director.motion).toBeNull();
    expect(director.preview("contrast", "idle")).toBe(true);
    const frame = advance(director, .35);
    expect(Math.abs(frame.chestYaw)).toBeLessThan(.11);
    expect(frame.expressionGain).toBe(1.25);
    expect(director.attentionFactor).toBe(1);
  });
});

it("stage face accent does not own visemes or blinks", () => {
  const state = new Map<string, number>();
  const avatar = {
    scene: new Object3D(),
    humanoid: { getNormalizedBoneNode: () => null },
    expressionManager: {
      expressionMap: { neutral: {}, blink: {}, surprised: {}, aa: {} },
      setValue: (name: string, weight: number) => state.set(name, weight),
    },
  } as unknown as VRM;
  const stage = enabled();
  const output = new CharacterController();
  output.attachVRM(avatar, new Object3D());
  output.setLipSyncViseme("a", .76);
  stage.preview("surprise", "idle");
  const performance = { rootOffset: 0, headPitchOffset: 0, headRollOffset: 0 };
  const baseline = { swayAngle: 0, breathOffset: 0, bounceOffset: 0, blinkWeight: .81 };
  for (let i = 0; i < 27; i += 1) output.update(FRAME, baseline, performance, stage.update(FRAME, "idle"));
  expect(state.get("aa")).toBeGreaterThan(.65);
  expect(state.get("blink")).toBeGreaterThan(.69);
  expect(state.get("surprised")).toBeGreaterThan(.24);
});

it("lets lips and eyelids move even when an optional model expression blocks them", () => {
  const weights = new Map<string, number>();
  const avatar = {
    scene: new Object3D(),
    humanoid: { getNormalizedBoneNode: () => null },
    expressionManager: {
      expressionMap: { neutral: {}, happy: { overrideMouth: "block", overrideBlink: "block" }, blink: {}, aa: {} },
      setValue: (name: string, weight: number) => weights.set(name, weight),
    },
  } as unknown as VRM;
  const controller = new CharacterController();
  controller.attachVRM(avatar, new Object3D());
  controller.setState("happy");
  const performance = { rootOffset: 0, headPitchOffset: 0, headRollOffset: 0 };
  const idle = { swayAngle: 0, breathOffset: 0, bounceOffset: 0, blinkWeight: 0 };
  controller.update(.5, idle, performance);
  expect(weights.get("happy")).toBeGreaterThan(.7);
  controller.setLipSyncViseme("a", .85);
  controller.update(.14, idle, performance);
  expect(weights.get("happy")).toBe(0);
  expect(weights.get("aa")).toBeGreaterThan(.56);
  controller.setLipSyncViseme("a", 0);
  controller.update(.36, { ...idle, blinkWeight: .92 }, performance);
  expect(weights.get("happy")).toBe(0);
  expect(weights.get("blink")).toBeGreaterThan(.9);
  controller.update(.4, idle, performance);
  expect(weights.get("happy")).toBeGreaterThan(.7);
});

it("shares an authored pose along the neck, upper body and shoulder when those bones exist", () => {
  const bones = {
    head: new Object3D(), neck: new Object3D(), spine: new Object3D(), chest: new Object3D(),
    upperChest: new Object3D(), rightShoulder: new Object3D(), rightUpperArm: new Object3D(),
  };
  const headOnly = new Object3D();
  function actor(nodes: Record<string, Object3D>) {
    const result = new CharacterController();
    result.attachVRM({
      scene: new Object3D(),
      humanoid: { getNormalizedBoneNode: (name: string) => nodes[name] ?? null },
    } as unknown as VRM, new Object3D());
    return result;
  }
  const frame = { ...createStageFrame(), chestPitch: .10, headRoll: .20, rightUpperYaw: .4 };
  const idle = { swayAngle: 0, breathOffset: 0, bounceOffset: 0, blinkWeight: 0 };
  const performance = { rootOffset: 0, headPitchOffset: 0, headRollOffset: 0 };
  actor(bones).update(1, idle, performance, frame, true);
  actor({ head: headOnly }).update(1, idle, performance, frame, true);
  expect(bones.neck.rotation.z).toBeCloseTo(.034, 2);
  expect(bones.head.rotation.z + bones.neck.rotation.z).toBeCloseTo(headOnly.rotation.z, 3);
  expect(bones.spine.rotation.x).toBeGreaterThan(.014);
  expect(bones.chest.rotation.x).toBeGreaterThan(bones.spine.rotation.x);
  expect(bones.upperChest.rotation.x).toBeGreaterThan(bones.chest.rotation.x);
  expect(bones.rightShoulder.rotation.y).toBeCloseTo(.052, 2);
});
