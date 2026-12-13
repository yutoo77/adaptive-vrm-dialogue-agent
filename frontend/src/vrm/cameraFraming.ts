import { MathUtils, Vector3 } from "three";
import { VRMHumanBoneName, type VRM } from "@pixiv/three-vrm";
import type { CameraSettings } from "../types/character";

/** Measure once in the grounded rest pose, before breathing or gestures start. */
export function measureNeutralEyeHeight(vrm: VRM, modelHeight: number): number {
  const position = new Vector3();
  const eyeHeights = [VRMHumanBoneName.LeftEye, VRMHumanBoneName.RightEye]
    .map((bone) => vrm.humanoid.getRawBoneNode(bone)?.getWorldPosition(position).y)
    .filter((height): height is number => height !== undefined && Number.isFinite(height));
  if (eyeHeights.length) return eyeHeights.reduce((sum, height) => sum + height, 0) / eyeHeights.length;

  const lookAtHeight = vrm.lookAt?.getLookAtWorldPosition(position).y;
  if (lookAtHeight !== undefined && Number.isFinite(lookAtHeight)) return lookAtHeight;
  return (Number.isFinite(modelHeight) && modelHeight > 0 ? modelHeight : 1.7) * 0.9;
}

export function resolveCameraFraming(
  modelHeight: number,
  neutralEyeHeight: number,
  modelBaseY: number,
  settings: CameraSettings,
  fov: number,
  aspect: number,
): { readonly cameraY: number; readonly targetY: number; readonly distance: number } {
  const height = modelHeight * settings.scale;
  // Seated eye-to-eye, but leave room for a hand raised beside the face.
  // Narrow viewports must fit the gesture horizontally too.
  const targetY = height * 0.77 + settings.lookAtOffset * modelHeight;
  const frameHeight = height * Math.max(0.62, 0.35 / Math.max(0.32, aspect));
  const distance = frameHeight / (2 * Math.tan(MathUtils.degToRad(fov * 0.5))) * settings.distance;
  // Keep composition and eye-level viewpoint independent; modelOffset only moves the avatar.
  const cameraY = (modelBaseY + (neutralEyeHeight - modelBaseY) * settings.scale)
    + settings.heightOffset * modelHeight;
  return { cameraY, targetY, distance };
}

/** Move the lens centre, not the eyes, when the reader takes up part of the room. */
export function readerViewOffset(width: number, height: number, expanded: boolean, wide = false) {
  // The regular sheet shares the wall with the caption. Keep the lens still
  // when folding it; only the full-width inspection view needs another angle.
  if (width <= 860) {
    return { x: -width * .058, y: height * .063, zoom: height > width * 1.6 ? 1.09 : 1 };
  }
  if (expanded && wide) return { x: -width * .29, y: 0, zoom: .81 };
  return { x: width * .12, y: height * .024, zoom: 1 };
}

/** NDC y points up; the DOM points down. Keep a small natural viewing cone. */
export function deskAttention(eye: { x: number; y: number }, client: { clientX: number; clientY: number },
  rect: Pick<DOMRect, "left" | "top" | "width" | "height">) {
  if (!rect.width || !rect.height) return null;
  const x = (client.clientX - rect.left) / rect.width - (1 + eye.x) / 2;
  const y = (1 - eye.y) / 2 - (client.clientY - rect.top) / rect.height;
  return Number.isFinite(x + y)
    ? { x: MathUtils.clamp(x * 1.15, -.35, .35), y: MathUtils.clamp(y * .78, -.25, .25) }
    : null;
}
