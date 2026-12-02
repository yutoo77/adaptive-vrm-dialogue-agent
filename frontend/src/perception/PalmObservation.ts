import type { WaveObservation } from "./HandWaveDetector";

interface Landmark {
  readonly x: number;
  readonly y: number;
}

const PALM_INDICES = [0, 5, 9, 13, 17] as const;
const FINGERS = [[5, 6, 8], [9, 10, 12], [13, 14, 16], [17, 18, 20]] as const;

export function readOpenPalm(
  landmarks: readonly Landmark[],
  side: string,
  aspectRatio: number,
): WaveObservation | null {
  if (landmarks.length !== 21 || !(aspectRatio >= 0.25 && aspectRatio <= 4)) return null;
  if (side !== "Left" && side !== "Right") return null;
  if (landmarks.some(({ x, y }) => !Number.isFinite(x) || !Number.isFinite(y))) return null;
  const palm = PALM_INDICES.map((index) => landmarks[index]!);
  const wrist = palm[0]!;
  // Use the frame aspect ratio for geometric checks, not a distorted square.
  const distance = (a: Landmark, b: Landmark) => Math.hypot(a.x - b.x, (a.y - b.y) / aspectRatio);
  const palmWidth = distance(palm[1]!, palm[4]!);
  const bone = distance(wrist, palm[2]!);
  if (palmWidth <= 0 || bone <= 0) return null;
  let extended = 0;
  for (const [baseIndex, jointIndex, tipIndex] of FINGERS) {
    const base = landmarks[baseIndex]!;
    const joint = landmarks[jointIndex]!;
    const tip = landmarks[tipIndex]!;
    const chain = distance(base, joint) + distance(joint, tip);
    if (chain > 0 &&
      distance(base, tip) / chain >= 0.84 &&
      distance(wrist, tip) - distance(wrist, joint) >= 0.18 * bone
    ) extended += 1;
  }
  if (extended < 3) return null;
  return {
    x: palm.reduce((sum, point) => sum + point.x, 0) / palm.length,
    y: palm.reduce((sum, point) => sum + point.y, 0) / palm.length,
    width: palmWidth,
    side,
  };
}
