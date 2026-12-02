import { CAMERA_OBSERVATION_TTL_MS } from "./CameraGestureRouter";
import type { CameraGestureKind } from "./CameraGestureRouter";

const HEAVY_INFERENCE_MS = 150;
const COOL_OFF_MS = [1200, 2400, 3600] as const;

interface Pressure {
  pressure: number;
  recoveryLevel: number;
  nextAtMs: number;
}

/** Stop spending the shared frame slot on repeated late work, without changing recognition gates. */
export class CameraSamplingBudget {
  private readonly models: Record<CameraGestureKind, Pressure> = {
    wave: { pressure: 0, recoveryLevel: 0, nextAtMs: -Infinity },
    nod: { pressure: 0, recoveryLevel: 0, nextAtMs: -Infinity },
  };

  public allows(kind: CameraGestureKind, nowMs: number): boolean {
    return this.models[kind].nextAtMs <= nowMs;
  }

  public retryAt(kind: CameraGestureKind): number {
    return this.models[kind].nextAtMs;
  }

  public observe(kind: CameraGestureKind, capturedAtMs: number, finishedAtMs: number, inferenceMs: number): void {
    if (![capturedAtMs, finishedAtMs, inferenceMs].every(Number.isFinite)
      || finishedAtMs < capturedAtMs || inferenceMs < 0) return;
    const state = this.models[kind];
    const late = finishedAtMs - capturedAtMs > CAMERA_OBSERVATION_TTL_MS;
    if (late || inferenceMs >= HEAVY_INFERENCE_MS) {
      state.pressure += late ? 2 : 1;
      // One cold frame is not enough to suspend an otherwise fast model.
      if (state.pressure >= 3) {
        state.nextAtMs = finishedAtMs + COOL_OFF_MS[state.recoveryLevel]!;
        state.recoveryLevel = Math.min(COOL_OFF_MS.length - 1, state.recoveryLevel + 1);
        state.pressure = 0;
      }
    } else {
      state.pressure = 0;
      state.recoveryLevel = Math.max(0, state.recoveryLevel - 1);
    }
  }

  public reset(kind: CameraGestureKind): void {
    this.models[kind] = { pressure: 0, recoveryLevel: 0, nextAtMs: -Infinity };
  }
}
