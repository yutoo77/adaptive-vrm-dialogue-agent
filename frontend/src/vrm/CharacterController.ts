import { Euler, Quaternion, Vector3, type Object3D, type Object3DEventMap } from "three";
import { VRMHumanBoneName, type VRM, type VRMHumanBoneName as HumanBoneName } from "@pixiv/three-vrm";

import {
  isCharacterState,
  type CharacterState,
  type IdleMotionFrame,
  type PerformanceMotionFrame,
} from "../types/character";
import type { SpeechViseme } from "../speech/types";
import { damp } from "../utils/math";
import { getCharacterStatePreset } from "./CharacterStatePresets";
import type { ExpressiveMotionFrame } from "./ExpressiveMotionController";
import { resolveBlinkExpressions, resolveLipSyncExpressions, resolveStateExpression, type ResolvedExpression } from "./expressionMapping";

interface BoneBinding {
  readonly node: Object3D<Object3DEventMap>;
  readonly restQuaternion: Quaternion;
}

export interface CharacterControllerEvents {
  readonly onStateChange?: (state: CharacterState) => void;
  readonly onExpressionChange?: (expression: string) => void;
  readonly onWarning?: (message: string) => void;
}

// The richer stage already owns partner-to-reflection transitions. Keep the
// legacy thinking pose when that layer is disabled, not on top of it.
const DIRECTED_THINKING_POSTURE = {
  headPitch: .006, headYaw: 0, headRoll: 0, neckPitch: 0, chestPitch: .002, chestRoll: 0,
};
const DIRECTED_THINKING_GAZE = { mode: "center", pointerInfluence: 0, offsetX: 0, offsetY: 0 } as const;

// Normalized fingers, not axes from a particular VRM file. Bind only
// present joints. The index rests more open than the smaller fingers.
const DIGITS = (["right", "left"] as const).flatMap((side) => {
  const sign = side === "right" ? 1 : -1;
  const digit = (name: string, yaw: number, roll: number) => ({
    bone: (side + name) as HumanBoneName, side, yaw: sign * yaw, roll: sign * roll,
  });
  return [
    digit("ThumbMetacarpal", -.5, 0), digit("ThumbProximal", 0, .21),
    ...Object.entries({ Index: .7, Middle: 1, Ring: 1.1, Little: 1.3 }).flatMap(([finger, curl]) => {
      return [
        digit(finger + "Proximal", 0, .21 * curl), digit(finger + "Intermediate", 0, .36 * curl),
        digit(finger + "Distal", 0, .17 * curl),
      ];
    }),
  ];
});

const CONTROLLED_BONES: readonly HumanBoneName[] = [
  ...DIGITS.map(({ bone }) => bone),
  VRMHumanBoneName.Hips,
  VRMHumanBoneName.Spine,
  VRMHumanBoneName.Chest,
  VRMHumanBoneName.UpperChest,
  VRMHumanBoneName.Neck,
  VRMHumanBoneName.Head,
  VRMHumanBoneName.LeftShoulder,
  VRMHumanBoneName.RightShoulder,
  VRMHumanBoneName.LeftUpperArm,
  VRMHumanBoneName.RightUpperArm,
  VRMHumanBoneName.LeftLowerArm,
  VRMHumanBoneName.RightLowerArm,
  VRMHumanBoneName.LeftHand,
  VRMHumanBoneName.RightHand,
];

export const NEUTRAL_UPPER_ARM_ROLLS = {
  [VRMHumanBoneName.LeftUpperArm]: -Math.PI * 0.4,
  [VRMHumanBoneName.RightUpperArm]: Math.PI * 0.4,
} as const;

export class CharacterController {
  private state: CharacterState = "idle";
  private vrm: VRM | null = null;
  private readonly bones = new Map<HumanBoneName, BoneBinding>();
  private availableExpressions: readonly string[] = [];
  private expressionBindings: NonNullable<VRM["expressionManager"]>["expressionMap"] = {};
  private readonly stateExpressions = new Map<CharacterState, ResolvedExpression | null>();
  private blinkExpressions: readonly string[] = [];
  private readonly stageFaceNames = new Map<string, string>();
  private lipSyncExpressions: Partial<Record<SpeechViseme, string>> = {};
  private lipSyncViseme: SpeechViseme = "a";
  private lipSyncWeight = 0;
  private speechFaceHold = 0;
  private lipSyncWarningEmitted = false;
  private lipSyncFallbackWarningEmitted = false;
  private readonly expressionValues = new Map<string, number>();
  private activeExpression = "なし";
  private performanceIntensity = 1;
  private manualExpression: { readonly name: string; readonly weight: number } | null = null;
  private pointerX = 0;
  private pointerY = 0;
  private deskGaze = 0;
  private deskActive = false;
  private ambientGazeX = 0;
  private ambientGazeY = 0;
  private presetGazeX = 0;
  private presetGazeY = 0;
  private rootBaseY = 0;
  private lookAtTarget: Object3D<Object3DEventMap> | null = null;
  private gazeFocus: Object3D<Object3DEventMap> | null = null;
  private readonly euler = new Euler(0, 0, 0, "YXZ");
  private readonly poseQuaternion = new Quaternion();
  private readonly targetQuaternion = new Quaternion();
  private readonly gazeOrigin = new Vector3();
  private armRecoverySeconds = 0;

  public constructor(private readonly events: CharacterControllerEvents = {}) {}

  public getState(): CharacterState {
    return this.state;
  }

  public getActiveExpression(): string {
    return this.activeExpression;
  }

  public setState(state: CharacterState): void {
    this.performanceIntensity = 1;
    if (state === this.state) return;
    this.state = state;
    this.manualExpression = null;
    this.events.onStateChange?.(state);
  }

  public setPerformanceIntensity(intensity: number): void {
    this.performanceIntensity = Math.max(0, Math.min(1, intensity));
  }

  public applyPerformance(state: CharacterState, intensity: number): void {
    this.setState(state);
    this.manualExpression = null;
    this.setPerformanceIntensity(intensity);
  }

  public setStateFromUnknown(value: unknown): boolean {
    if (!isCharacterState(value)) return false;
    this.setState(value);
    return true;
  }

  public setPointer(x: number, y: number): void {
    this.pointerX = Math.max(-1, Math.min(1, x));
    this.pointerY = Math.max(-1, Math.min(1, y));
  }

  public setAmbientGaze(x: number, y: number, onDesk = false): void {
    this.deskActive = onDesk;
    this.ambientGazeX = Math.max(-0.35, Math.min(0.35, x));
    this.ambientGazeY = Math.max(-0.25, Math.min(0.25, y));
  }

  public setRootBaseY(y: number): void {
    this.rootBaseY = y;
    if (this.vrm) this.vrm.scene.position.y = y;
  }

  public setGazeFocus(focus: Object3D<Object3DEventMap> | null): void {
    this.gazeFocus = focus;
  }

  public setManualExpression(name: string | null, weight = 0): boolean {
    if (name === null) {
      this.manualExpression = null;
      return true;
    }
    if (!this.availableExpressions.includes(name)) return false;
    this.manualExpression = { name, weight: Math.max(0, Math.min(1, weight)) };
    return true;
  }

  public setLipSyncWeight(weight: number): boolean {
    return this.setLipSyncViseme("a", weight);
  }

  public setLipSyncViseme(viseme: SpeechViseme, weight: number): boolean {
    this.lipSyncViseme = viseme;
    this.lipSyncWeight = Math.max(0, Math.min(1, weight));
    if (this.lipSyncExpressions[viseme]) return true;
    if (this.activeLipSyncExpression()) {
      if (this.lipSyncWeight > 0.01 && !this.lipSyncFallbackWarningEmitted) {
        this.lipSyncFallbackWarningEmitted = true;
        this.events.onWarning?.("このモデルは一部の母音口形がないため、利用可能な口形へFallbackします。");
      }
      return true;
    }
    if (this.lipSyncWeight > 0.01 && !this.lipSyncWarningEmitted) {
      this.lipSyncWarningEmitted = true;
      this.events.onWarning?.("このモデルにはLip Sync用の口形Expressionがありません。");
    }
    return false;
  }

  public resetLipSync(): void {
    this.lipSyncWeight = 0;
    const manager = this.vrm?.expressionManager;
    new Set(Object.values(this.lipSyncExpressions)).forEach((name) => {
      if (!name) return;
      manager?.setValue(name, 0);
      this.expressionValues.set(name, 0);
    });
  }

  public attachVRM(vrm: VRM, lookAtTarget: Object3D<Object3DEventMap>): void {
    this.detachVRM();
    this.vrm = vrm;
    this.lookAtTarget = lookAtTarget;
    this.rootBaseY = vrm.scene.position.y;
    this.expressionBindings = vrm.expressionManager?.expressionMap ?? {};
    this.availableExpressions = Object.keys(this.expressionBindings).sort();
    this.availableExpressions.forEach((name) => this.stageFaceNames.set(name.toLowerCase(), name));
    this.blinkExpressions = resolveBlinkExpressions(this.availableExpressions);
    this.lipSyncExpressions = resolveLipSyncExpressions(this.availableExpressions);
    this.lipSyncViseme = "a";
    this.lipSyncWeight = 0;
    this.speechFaceHold = 0;
    this.lipSyncWarningEmitted = false;
    this.lipSyncFallbackWarningEmitted = false;
    this.expressionValues.clear();
    this.availableExpressions.forEach((name) => this.expressionValues.set(name, 0));

    for (const boneName of CONTROLLED_BONES) {
      const node = vrm.humanoid.getNormalizedBoneNode(boneName);
      if (node) this.bones.set(boneName, { node, restQuaternion: node.quaternion.clone() });
    }

    if (vrm.lookAt) vrm.lookAt.target = lookAtTarget;
  }

  public detachVRM(): void {
    if (this.vrm?.expressionManager) this.vrm.expressionManager.resetValues();
    if (this.vrm?.lookAt) this.vrm.lookAt.target = null;
    this.vrm = null;
    this.armRecoverySeconds = 0;
    this.lookAtTarget = null;
    this.gazeFocus = null;
    this.deskActive = false;
    this.deskGaze = 0;
    this.presetGazeX = 0;
    this.presetGazeY = 0;
    this.bones.clear();
    this.availableExpressions = [];
    this.expressionBindings = {};
    this.stateExpressions.clear();
    this.blinkExpressions = [];
    this.stageFaceNames.clear();
    this.lipSyncExpressions = {};
    this.lipSyncViseme = "a";
    this.lipSyncWeight = 0;
    this.speechFaceHold = 0;
    this.lipSyncWarningEmitted = false;
    this.lipSyncFallbackWarningEmitted = false;
    this.expressionValues.clear();
    this.manualExpression = null;
    this.activeExpression = "なし";
  }

  public update(
    delta: number,
    motion: IdleMotionFrame,
    performance: PerformanceMotionFrame,
    expressive: Readonly<ExpressiveMotionFrame> | null = null,
    directedPresence = false,
  ): void {
    if (!this.vrm) return;

    this.vrm.scene.position.y = this.rootBaseY + motion.breathOffset + motion.bounceOffset + performance.rootOffset;
    this.updateExpressions(delta, motion.blinkWeight, expressive);
    this.updatePose(delta, motion.swayAngle, performance, expressive, directedPresence);
    this.deskGaze = damp(this.deskGaze, this.deskActive ? 1 : 0, 11, delta);
    this.updateLookAt(delta, directedPresence);
  }

  private updateExpressions(delta: number, blinkWeight: number, expressive: Readonly<ExpressiveMotionFrame> | null): void {
    const manager = this.vrm?.expressionManager;
    if (!manager) {
      this.setActiveExpression("姿勢のみ");
      return;
    }

    if (!this.stateExpressions.has(this.state)) {
      this.stateExpressions.set(this.state, resolveStateExpression(this.availableExpressions, getCharacterStatePreset(this.state)));
    }
    const resolved = this.stateExpressions.get(this.state);
    const targetName = this.manualExpression?.name ?? resolved?.name ?? null;
    const baseTargetWeight = this.manualExpression?.weight ?? resolved?.weight ?? 0;
    const emotionalScale = targetName?.toLowerCase() === "neutral" ? 1 : 0.35 + this.performanceIntensity * 0.65;
    const gain = targetName?.toLowerCase() === "neutral" ? 1 : (expressive?.expressionGain ?? 1);
    const targetWeight = this.manualExpression ? baseTargetWeight : Math.min(1, baseTargetWeight * emotionalScale * gain);
    const lipSyncExpression = this.activeLipSyncExpression();
    const cueFace = !this.manualExpression && expressive?.cueFace
      ? this.stageFaceNames.get(expressive.cueFace) : undefined;
    const cueWeight = cueFace ? Math.min(.8, (expressive?.cueWeight ?? 0) * (expressive?.expressionGain ?? 1)) : 0;
    const stageFace = expressive?.expressionGain !== undefined;
    this.speechFaceHold = lipSyncExpression && this.lipSyncWeight > .035 ? .24 : Math.max(0, this.speechFaceHold - delta);
    const speechMouth = this.speechFaceHold > 0;
    const hasCueRelief = cueFace && (cueFace.toLowerCase() === "happy" || cueFace.toLowerCase() === "surprised");
    const binaryMouth = lipSyncExpression && this.expressionBindings[lipSyncExpression]?.isBinary;
    const binaryBlink = this.blinkExpressions.some((id) => this.expressionBindings[id]?.isBinary);

    for (const name of this.availableExpressions) {
      let target = name === targetName ? targetWeight : 0;
      if (cueFace && name === targetName && name !== cueFace) target *= 1 - cueWeight;
      if (name === cueFace) target = Math.max(target, cueWeight);
      const current = this.expressionValues.get(name) ?? 0;
      const isBlink = this.blinkExpressions.includes(name);
      const isMouth = name === lipSyncExpression;
      const expression = this.expressionBindings[name];
      const blockMouth = !isBlink && !isMouth && speechMouth
        && (expression?.overrideMouth === "block" || binaryMouth && expression?.overrideMouth === "blend");
      const blockBlink = !isBlink && !isMouth && blinkWeight > .08
        && (expression?.overrideBlink === "block" || binaryBlink && expression?.overrideBlink === "blend");
      // VRM applies overrides after these weights are set. A blocker at even
      // a tiny non-zero weight nulls the corresponding speech/eyelid morph.
      if (!isBlink && !isMouth && speechMouth && expression?.overrideMouth === "blend") target *= .12;
      if (!isBlink && !isMouth && blinkWeight > .08 && expression?.overrideBlink === "blend") target *= .18;
      if (isBlink) target = Math.max(target, blinkWeight);
      if (isMouth) target = Math.max(target, this.lipSyncWeight);
      if (stageFace && !this.manualExpression && speechMouth && !isBlink && !isMouth) {
        // Leave mouth-deforming smiles/surprise visible without making the
        // open mouth an addition to every vowel and intervening consonant.
        const profile = name.toLowerCase();
        if (profile === "happy" || profile === "surprised") target *= profile === "happy" ? .82 : .64;
      }
      const ease = isBlink ? 38 : isMouth ? 8.5
        : stageFace && target < current ? 5.8 : stageFace && hasCueRelief ? 12 : 8.5;
      const next = blockMouth || blockBlink ? 0 : damp(current, target, ease, delta);
      this.expressionValues.set(name, next);
      manager.setValue(name, next);
    }

    const active = cueFace && cueWeight > .18 ? cueFace : targetName ?? "姿勢のみ";
    const lipSyncActive = lipSyncExpression && this.lipSyncWeight > 0.02;
    this.setActiveExpression(
      lipSyncActive ? `${active} + ${lipSyncExpression}` : active,
    );
  }

  private activeLipSyncExpression(): string | null {
    return this.lipSyncExpressions[this.lipSyncViseme] ?? this.lipSyncExpressions.a ?? null;
  }

  private updatePose(
    delta: number,
    swayAngle: number,
    performance: PerformanceMotionFrame,
    expressive: Readonly<ExpressiveMotionFrame> | null,
    directedPresence: boolean,
  ): void {
    const preset = getCharacterStatePreset(this.state);
    const directedThinking = directedPresence && this.state === "thinking";
    const posture = directedThinking ? DIRECTED_THINKING_POSTURE : preset.posture;
    const gaze = directedThinking ? DIRECTED_THINKING_GAZE : preset.gaze;
    const emotionalScale = 0.45 + this.performanceIntensity * 0.55;
    const hasLookAt = Boolean(this.vrm?.lookAt);
    const pointerYaw = hasLookAt
      ? 0
      : (this.pointerX * gaze.pointerInfluence + this.ambientGazeX) * 0.09;
    const pointerPitch = hasLookAt
      ? 0
      : -(this.pointerY * gaze.pointerInfluence + this.ambientGazeY) * 0.055;
    // Authored stage keys and layer crossfades are already eased. Tighter arm
    // tracking avoids stretching a partial elbow fold over the whole beat.
    const armResponse = expressive?.expressionGain === undefined ? 6.5 : 11;
    const leftPitch = expressive?.leftUpperPitch ?? 0;
    const leftYaw = expressive?.leftUpperYaw ?? 0;
    const leftRoll = expressive?.leftUpperRoll ?? 0;
    const rightPitch = expressive?.rightUpperPitch ?? 0;
    const rightYaw = expressive?.rightUpperYaw ?? 0;
    const rightRoll = expressive?.rightUpperRoll ?? 0;
    // Recruit the optional collarbone first, conserve the total arm angle.
    // Small shoulder offsets are local rig handling, never model commands.
    const shoulderLead = directedPresence || expressive?.leftCurl !== undefined;
    const leftLead = shoulderLead && this.bones.has(VRMHumanBoneName.LeftShoulder) ? .13 : 0;
    const rightLead = shoulderLead && this.bones.has(VRMHumanBoneName.RightShoulder) ? .13 : 0;
    this.applyBoneRotation(VRMHumanBoneName.LeftShoulder, leftPitch * leftLead, leftYaw * leftLead, leftRoll * leftLead, delta, armResponse + 3);
    this.applyBoneRotation(VRMHumanBoneName.RightShoulder, rightPitch * rightLead, rightYaw * rightLead, rightRoll * rightLead, delta, armResponse + 3);

    this.applyBoneRotation(
      VRMHumanBoneName.LeftUpperArm,
      leftPitch * (1 - leftLead),
      leftYaw * (1 - leftLead),
      NEUTRAL_UPPER_ARM_ROLLS[VRMHumanBoneName.LeftUpperArm] + leftRoll * (1 - leftLead),
      delta, armResponse,
    );
    this.applyBoneRotation(
      VRMHumanBoneName.RightUpperArm,
      rightPitch * (1 - rightLead),
      rightYaw * (1 - rightLead),
      NEUTRAL_UPPER_ARM_ROLLS[VRMHumanBoneName.RightUpperArm] + rightRoll * (1 - rightLead),
      delta, armResponse,
    );
    if (expressive) this.armRecoverySeconds = 1.2;
    if (this.armRecoverySeconds > 0) {
      this.applyBoneRotation(
        VRMHumanBoneName.LeftLowerArm, expressive?.leftLowerPitch ?? 0,
        expressive?.leftLowerYaw ?? 0, expressive?.leftLowerRoll ?? 0, delta, armResponse,
      );
      this.applyBoneRotation(
        VRMHumanBoneName.RightLowerArm,
        expressive?.rightLowerPitch ?? 0,
        expressive?.rightLowerYaw ?? 0,
        expressive?.rightLowerRoll ?? 0,
        delta, armResponse,
      );
      this.applyBoneRotation(
        VRMHumanBoneName.LeftHand,
        expressive?.leftHandPitch ?? 0,
        expressive?.leftHandYaw ?? 0,
        expressive?.leftHandRoll ?? 0,
        delta, armResponse,
      );
      this.applyBoneRotation(
        VRMHumanBoneName.RightHand,
        expressive?.rightHandPitch ?? 0,
        expressive?.rightHandYaw ?? 0,
        expressive?.rightHandRoll ?? 0,
        delta, armResponse,
      );
      for (const digit of DIGITS) {
        const curl = (digit.side === "right" ? expressive?.rightCurl : expressive?.leftCurl) ?? 0;
        this.applyBoneRotation(digit.bone, 0, digit.yaw * curl, digit.roll * curl, delta, armResponse);
      }
      this.armRecoverySeconds = Math.max(0, this.armRecoverySeconds - delta);
    }

    const neckShare = directedPresence && this.bones.has(VRMHumanBoneName.Neck) ? .17 : 0;
    // Eyes lead; bone damping follows. Do not add a second head turn when
    // a stage cue already owns the gaze, or when there is no eye rig.
    const follow = hasLookAt && !directedPresence ? this.deskGaze : 0;
    const headPitch = (expressive?.headPitch ?? 0) - follow * this.ambientGazeY * .24;
    const headYaw = (expressive?.headYaw ?? 0) + follow * this.ambientGazeX * .25;
    const headRoll = expressive?.headRoll ?? 0;
    this.applyBoneRotation(
      VRMHumanBoneName.Head,
      posture.headPitch * emotionalScale + pointerPitch + performance.headPitchOffset + headPitch * (1 - neckShare),
      posture.headYaw * emotionalScale + pointerYaw + headYaw * (1 - neckShare),
      posture.headRoll * emotionalScale + performance.headRollOffset + headRoll * (1 - neckShare),
      delta,
    );
    this.applyBoneRotation(VRMHumanBoneName.Neck, posture.neckPitch * emotionalScale + headPitch * neckShare,
      headYaw * neckShare, swayAngle * 0.25 + headRoll * neckShare, delta, directedPresence ? 5.4 : 6.5);
    const chestPitch = expressive?.chestPitch ?? 0;
    const chestYaw = expressive?.chestYaw ?? 0;
    const chestRoll = expressive?.chestRoll ?? 0;
    const hasUpper = this.bones.has(VRMHumanBoneName.UpperChest);
    const hasChest = this.bones.has(VRMHumanBoneName.Chest);
    const spineShare = directedPresence ? !hasUpper && !hasChest ? 1 : .18 : 0;
    const chestShare = directedPresence ? hasUpper ? .36 : .82 : .45;
    const upperShare = directedPresence ? hasChest ? .61 : .97 : 1;
    this.applyBoneRotation(
      VRMHumanBoneName.UpperChest,
      posture.chestPitch * emotionalScale + chestPitch * upperShare,
      chestYaw * upperShare,
      posture.chestRoll * emotionalScale + swayAngle + chestRoll * upperShare,
      delta,
    );
    this.applyBoneRotation(
      VRMHumanBoneName.Chest,
      posture.chestPitch * emotionalScale * 0.55 + chestPitch * chestShare,
      chestYaw * chestShare,
      posture.chestRoll * emotionalScale * 0.45 + swayAngle * 0.5 + chestRoll * chestShare,
      delta,
    );
    this.applyBoneRotation(VRMHumanBoneName.Spine, chestPitch * spineShare, chestYaw * spineShare,
      swayAngle * 0.2 + chestRoll * spineShare, delta, directedPresence ? 5.2 : 6.5);
  }

  private applyBoneRotation(
    boneName: HumanBoneName,
    pitch: number,
    yaw: number,
    roll: number,
    delta: number,
    response = 6.5,
  ): void {
    const binding = this.bones.get(boneName);
    if (!binding) return;

    this.euler.set(pitch, yaw, roll, "YXZ");
    this.poseQuaternion.setFromEuler(this.euler);
    this.targetQuaternion.copy(binding.restQuaternion).multiply(this.poseQuaternion);
    binding.node.quaternion.slerp(this.targetQuaternion, 1 - Math.exp(-response * Math.max(0, delta)));
  }

  private updateLookAt(delta: number, directedPresence: boolean): void {
    if (!this.vrm?.lookAt || !this.lookAtTarget) return;
    const gaze = directedPresence && this.state === "thinking"
      ? DIRECTED_THINKING_GAZE : getCharacterStatePreset(this.state).gaze;
    if (this.gazeFocus) {
      this.gazeFocus.getWorldPosition(this.gazeOrigin);
    } else {
      const head = this.bones.get(VRMHumanBoneName.Head)?.node;
      if (!head) return;
      head.getWorldPosition(this.gazeOrigin);
      this.gazeOrigin.z += 1.7;
    }
    const pointerX = gaze.mode === "center" ? 0 : this.pointerX * gaze.pointerInfluence;
    const pointerY = gaze.mode === "center" ? 0 : this.pointerY * gaze.pointerInfluence;
    // A thought normally drifts up/left. It must not cancel a real target
    // below the eyes (phone) or to the right within an expanded sheet.
    const nextX = (gaze.offsetX + pointerX * .28) * (1 - this.deskGaze);
    const nextY = (gaze.offsetY + pointerY * .16) * (1 - this.deskGaze);
    // Keep the camera and the already-shaped shared gaze live; only smooth
    // the discrete state/pointer offset, without changing experience framing.
    this.presetGazeX = this.gazeFocus ? damp(this.presetGazeX, nextX, 12.5, delta) : nextX;
    this.presetGazeY = this.gazeFocus ? damp(this.presetGazeY, nextY, 12.5, delta) : nextY;
    this.lookAtTarget.position.set(
      this.gazeOrigin.x + this.presetGazeX + this.ambientGazeX * (.28 + this.deskGaze * .46),
      this.gazeOrigin.y + this.presetGazeY + this.ambientGazeY * (.16 + this.deskGaze * .54),
      this.gazeOrigin.z,
    );
  }

  private setActiveExpression(value: string): void {
    if (value === this.activeExpression) return;
    this.activeExpression = value;
    this.events.onExpressionChange?.(value);
  }
}
