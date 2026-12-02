/** Only the head motion features required for temporal recognition leave the worker. */
export interface FacePoseObservation {
  readonly pitch: number;
  readonly yaw: number;
  readonly roll: number;
  readonly x: number;
  readonly y: number;
  readonly size: number;
}

interface Landmark {
  readonly x: number;
  readonly y: number;
}

interface FaceMatrix {
  readonly rows: number;
  readonly columns: number;
  readonly data: readonly number[];
}

const DEGREES = 180 / Math.PI;

export function readFacePose(
  matrix: FaceMatrix | undefined, landmarks: readonly Landmark[],
): FacePoseObservation | null {
  if (!matrix || matrix.rows !== 4 || matrix.columns !== 4 || matrix.data.length !== 16) return null;
  const m = matrix.data;
  if (!m.every(Number.isFinite)) return null;
  // FaceLandmarker exposes canonical-to-observed MatrixData in column-major order.
  const upLength = Math.hypot(m[4]!, m[5]!, m[6]!);
  const frontLength = Math.hypot(m[8]!, m[9]!, m[10]!);
  if (upLength < 1e-5 || frontLength < 1e-5) return null;
  const left = landmarks[33], right = landmarks[263], top = landmarks[10], chin = landmarks[152];
  if (!left || !right || !top || !chin) return null;
  const points = [left, right, top, chin];
  if (points.some(({ x, y }) => !Number.isFinite(x) || !Number.isFinite(y)
    || x < 0.025 || x > 0.975 || y < 0.025 || y > 0.975)) return null;
  return {
    pitch: Math.atan2(m[6]!, m[5]!) * DEGREES,
    yaw: Math.atan2(m[8]!, m[10]!) * DEGREES,
    roll: Math.atan2(m[1]!, m[0]!) * DEGREES,
    x: (left.x + right.x) / 2,
    y: (top.y + chin.y) / 2,
    size: Math.hypot(left.x - right.x, left.y - right.y),
  };
}
