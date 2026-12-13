import { describe, expect, it } from "vitest";
import { Object3D } from "three";
import type { VRM } from "@pixiv/three-vrm";
import { CharacterController } from "./CharacterController";
import { RoomPosture } from "./RoomPosture";
import { createStageFrame, sampleStageMotion } from "./StageMotionLibrary";

function advance(room: RoomPosture, seconds: number) {
  let frame = room.update(0, "idle", null);
  for (let i = 0; i < seconds * 20; i++) frame = room.update(.05, "idle", null);
  return frame;
}

describe("shared room posture", () => {
  it("holds, transfers without a jump, then holds a different pose; reset clears offsets", () => {
    const room = new RoomPosture(() => 0);
    const rest = advance(room, 0);
    expect(advance(room, 12)).toEqual(rest);
    let prior = rest;
    for (let step = 0; step < 70; step++) {
      const next = advance(room, .05);
      expect(Math.abs(next.rightLowerYaw - prior.rightLowerYaw)).toBeLessThan(.06);
      prior = next;
    }
    expect(prior.rightLowerYaw).toBeLessThan(rest.rightLowerYaw);
    expect(prior.chestYaw * rest.chestYaw).toBeLessThan(0);
    room.cancel();
    expect(advance(room, 8)).toEqual(prior);
    room.reset();
    expect(advance(room, 0)).toEqual(rest);
  });

  it.each(["attending", "listening", "speaking", "composing", "reduced"] as const)(
    "does not schedule a new transfer while %s, even after a suspension", (flag) => {
      const room = new RoomPosture(() => 0);
      const rest = advance(room, 0);
      room[flag] = true;
      expect(advance(room, 40).chestYaw).toBe(rest.chestYaw);
      room[flag] = false;
      expect(room.update(180, "idle", null).chestYaw).toBe(rest.chestYaw);
      expect(advance(room, 18).chestYaw).not.toBe(rest.chestYaw);
    },
  );

  it("keeps authored gesture side, timing and face without accumulating rest in the director", () => {
    const room = new RoomPosture();
    const motion = createStageFrame();
    const rest = advance(room, 0);
    sampleStageMotion("welcome", .4, { compact: 0, amplitude: 1, direction: 1, focusAmount: 0, attentionY: 0 }, motion);
    const original = { ...motion };
    const pose = room.update(.05, "idle", motion, "welcome");
    expect(motion).toEqual(original);
    expect(pose.rightLowerYaw).toBeGreaterThan(rest.rightLowerYaw);
    expect(pose.leftLowerYaw).toBe(rest.leftLowerYaw);
    expect(pose.cueWeight).toBe(motion.cueWeight);
    room.cancel();
    const release = room.update(.01, "idle", motion, null);
    expect(release.rightLowerRoll).toBe(pose.rightLowerRoll);
    expect(release.rightLowerYaw).toBe(pose.rightLowerYaw);
    sampleStageMotion("wave", .7, { compact: 0, amplitude: 1, direction: 1, focusAmount: 0, attentionY: 0 }, motion);
    const wave = room.update(.05, "idle", motion, "wave");
    expect(wave.rightLowerRoll).toBe(motion.rightLowerRoll);
    expect(wave.rightHandPitch).toBe(motion.rightHandPitch);
    expect(advance(room, 1)).toEqual(rest);
  });

  it("binds partial finger rigs, with a softer index and no accumulated rotation", () => {
    const index = new Object3D(), little = new Object3D();
    const hand: Record<string, Object3D> = { rightIndexProximal: index, rightLittleProximal: little };
    const controller = new CharacterController();
    controller.attachVRM({
      scene: new Object3D(), humanoid: { getNormalizedBoneNode: (key: string) => hand[key] ?? null },
    } as unknown as VRM, new Object3D());
    const frame = advance(new RoomPosture(), 0);
    const render = () => controller.update(1, { breathOffset: 0, swayAngle: 0, bounceOffset: 0, blinkWeight: 0 },
      { rootOffset: 0, headPitchOffset: 0, headRollOffset: 0 }, frame);
    render();
    const angle = little.rotation.z;
    expect(angle).toBeGreaterThan(index.rotation.z);
    for (let i = 0; i < 20; i++) render();
    expect(little.rotation.z).toBeCloseTo(angle, 3);
  });
});
