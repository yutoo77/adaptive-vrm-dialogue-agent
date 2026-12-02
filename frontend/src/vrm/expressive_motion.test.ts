import { Object3D, Quaternion } from "three";
import { VRMHumanBoneName, type VRM } from "@pixiv/three-vrm";
import { describe, expect, it } from "vitest";

import type { CharacterState } from "../types/character";
import { CharacterController } from "./CharacterController";
import { ExpressiveMotionController } from "./ExpressiveMotionController";

const advance = (
  motion: ExpressiveMotionController,
  count: number,
  state: CharacterState = "idle",
) => {
  for (let step = 1; step < count; step += 1) motion.update(0.05, state);
  return motion.update(0.05, state);
};

describe("the optional body channel", () => {
  it("keeps the restrained profile unchanged until enabled", () => {
    const motion = new ExpressiveMotionController();
    expect(motion.reactToWave("idle")).toBe(false);
    expect(motion.update(0.05, "thinking")).toBeNull();
    motion.setEnabled(true);
    expect(motion.update(0.05, "thinking")?.headRoll).toBeLessThan(-0.04);
  });

  it("gives one bounded wave, lowers the arm, and suppresses immediate repeats", () => {
    const motion = new ExpressiveMotionController();
    motion.setEnabled(true);
    expect(motion.reactToWave("idle", 10)).toBe(true);
    expect(motion.reactToWave("idle")).toBe(false);
    expect(advance(motion, 14)?.rightLowerRoll).toBeLessThan(-2);
    for (let index = 0; index < 24; index += 1) {
      expect(Math.abs(motion.update(0.05, "idle")!.rightLowerRoll)).toBeLessThan(2.73);
    }
    expect(advance(motion, 8)?.rightLowerRoll).toBe(0);
    expect(motion.reactToWave("idle")).toBe(false);
    advance(motion, 80);
    expect(motion.reactToWave("idle")).toBe(true);
  });

  it("uses approved strength for amplitude and handles malformed values", () => {
    const weaker = new ExpressiveMotionController();
    const stronger = new ExpressiveMotionController();
    weaker.setEnabled(true);
    stronger.setEnabled(true);
    weaker.setStrength(-42);
    stronger.setStrength(42);
    for (const motion of [weaker, stronger]) expect(motion.reactToWave("idle", Number.NaN)).toBe(true);
    const smallWrist = Math.abs(advance(weaker, 17)!.rightHandRoll);
    const largeWrist = Math.abs(advance(stronger, 17)!.rightHandRoll);
    expect(smallWrist).toBeGreaterThan(0);
    expect(largeWrist).toBeGreaterThan(smallWrist);
    expect(largeWrist).toBeLessThan(0.32);
  });

  it("keeps a compact elbow pose in a tall viewport without changing the animation duration", () => {
    const desktop = new ExpressiveMotionController();
    const mobile = new ExpressiveMotionController();
    mobile.setViewAspect(390 / 700);
    for (const motion of [desktop, mobile]) {
      motion.setEnabled(true);
      expect(motion.reactToWave("idle")).toBe(true);
    }
    const broad = advance(desktop, 17)!;
    const compact = advance(mobile, 17)!;
    expect(compact.rightUpperRoll).toBeGreaterThan(broad.rightUpperRoll);
    expect(compact.rightLowerRoll).toBeLessThan(broad.rightLowerRoll);
    expect(advance(mobile, 26)?.rightLowerRoll).toBe(0);
  });

  it("uses elapsed playback time rather than the number of rendered frames", () => {
    const slow = new ExpressiveMotionController();
    slow.setEnabled(true);
    expect(slow.reactToWave("idle")).toBe(true);
    for (let index = 0; index < 14; index += 1) slow.update(0.15, "idle");
    expect(slow.update(0.15, "idle")?.rightLowerRoll).toBe(0);
  });

  it("interrupts a wave for a turn or microphone and releases all transient poses on stop", () => {
    const motion = new ExpressiveMotionController();
    motion.setEnabled(true);
    expect(motion.reactToWave("idle")).toBe(true);
    expect(advance(motion, 14)!.rightLowerRoll).toBeLessThan(-2);
    const thinking = motion.update(0.05, "thinking")!;
    expect(thinking.rightLowerRoll).toBe(0);
    expect(thinking.headRoll).toBeLessThan(0);
    motion.setListening(true);
    expect(motion.reactToWave("idle")).toBe(false);
    expect(motion.update(0.05, "idle")?.chestPitch).toBeGreaterThan(0.05);
    motion.setSpeaking(true);
    motion.setAttention({ x: -0.33, y: 0.2 });
    motion.emphasize("soft_bounce", 0.8);
    motion.cancel();
    expect(Object.values(motion.update(0.05, "idle")!)).toEqual(Array(16).fill(0));
  });

  it("can wave after a completed neutral text turn, never over actual playback", () => {
    const motion = new ExpressiveMotionController();
    motion.setEnabled(true);
    motion.setSpeaking(true);
    expect(motion.reactToWave("explaining")).toBe(false);
    motion.setSpeaking(false);
    expect(motion.reactToWave("explaining")).toBe(true);
    expect(advance(motion, 17, "explaining")?.rightLowerRoll).toBeLessThan(-2);
  });

  it("does not use arm emphasis in a serious scene or during reduced motion", () => {
    const motion = new ExpressiveMotionController();
    motion.setEnabled(true);
    motion.setSpeaking(true);
    let frame = advance(motion, 12, "happy")!;
    expect(frame.leftUpperRoll).toBeGreaterThan(0.02);
    expect(frame.rightUpperYaw).toBeGreaterThan(0.10);
    frame = motion.update(0.05, "cautious")!;
    expect(frame.rightUpperYaw).toBe(0);
    expect(frame.chestPitch).toBe(0);
    motion.setReducedMotion(true);
    expect(motion.reactToWave("idle")).toBe(false);
    expect(motion.update(0.05, "thinking")).toBeNull();
    motion.setReducedMotion(false);
    expect(motion.update(0.05, "idle")?.rightLowerRoll).toBe(0);
  });

  it("pauses arm emphasis for a bounded approximate glance, then returns", () => {
    const motion = new ExpressiveMotionController();
    motion.setEnabled(true);
    motion.setSpeaking(true);
    motion.setAttention({ x: -20, y: 20 });
    const glance = advance(motion, 12, "happy")!;
    expect(glance.headYaw).toBeCloseTo(-0.35 * 0.31);
    expect(glance.headPitch).toBeCloseTo(-0.25 * 0.16);
    expect(glance.rightUpperYaw).toBe(0);
    expect(advance(motion, 84, "happy")?.headYaw).toBe(0);
  });

  it("chooses the quiet idle option until the cooldown and moves only briefly", () => {
    const motion = new ExpressiveMotionController();
    motion.setEnabled(true);
    expect(advance(motion, 220)?.chestYaw).toBe(0);
    expect(advance(motion, 38)?.chestYaw).toBeGreaterThan(0.02);
    expect(advance(motion, 54)?.chestYaw).toBe(0);
    advance(motion, 250, "thinking");
    expect(advance(motion, 40)?.chestYaw).toBe(0);
  });

  it("returns an attached normalized elbow to rest when the richer layer is disabled", () => {
    const avatar = new CharacterController();
    const elbow = new Object3D();
    const fingerlessAvatar = {
      scene: new Object3D(),
      humanoid: {
        getNormalizedBoneNode: (name: string) => name === VRMHumanBoneName.RightLowerArm ? elbow : null,
      },
    } as unknown as VRM;
    avatar.attachVRM(fingerlessAvatar, new Object3D());
    const motion = new ExpressiveMotionController();
    const baseline = { swayAngle: 0, breathOffset: 0, bounceOffset: 0, blinkWeight: 0 };
    const performance = { headPitchOffset: 0, headRollOffset: 0, rootOffset: 0 };
    motion.setEnabled(true);
    expect(motion.reactToWave("idle")).toBe(true);
    for (let frame = 0; frame < 17; frame += 1) {
      avatar.update(0.05, baseline, performance, motion.update(0.05, "idle"));
    }
    expect(elbow.quaternion.angleTo(new Quaternion())).toBeGreaterThan(1.7);
    motion.setEnabled(false);
    for (let frame = 0; frame < 30; frame += 1) {
      avatar.update(0.05, baseline, performance, motion.update(0.05, "idle"));
    }
    expect(elbow.quaternion.angleTo(new Quaternion())).toBeLessThan(0.003);
  });
});
