import type { FacePoseObservation } from "./FacePoseObservation";
import { HandWaveDetector, simulateWave } from "./HandWaveDetector";
import type { WaveObservation } from "./HandWaveDetector";
import { HeadNodDetector, SYNTHETIC_NOD_PITCH } from "./HeadNodDetector";

export type CameraGestureKind = "wave" | "nod";

export interface CameraGestureEvent {
  readonly kind: CameraGestureKind;
  readonly source: "camera" | "simulation";
  readonly atMs: number;
  /** Temporal evidence score, not a model probability or a psychological inference. */
  readonly confidence: number;
}

export type CameraObservation =
  | { readonly kind: "wave"; readonly sample: WaveObservation | null; readonly atMs: number }
  | { readonly kind: "nod"; readonly sample: FacePoseObservation | null; readonly atMs: number };

export const CAMERA_OBSERVATION_TTL_MS = 340;
const RESPONSE_SPACING_MS = 950;
const GESTURE_COOLDOWN_MS = { wave: 3800, nod: 2300 } as const;

/** Common disposition for both independent recognition models and explicit simulation. */
export class CameraGestureRouter {
  private wave = new HandWaveDetector();
  private nod = new HeadNodDetector();
  private epoch = -1;
  private startMs = 0;
  private lastAt: Record<CameraGestureKind, number> = { wave: -Infinity, nod: -Infinity };
  private lastEmit: Record<CameraGestureKind, number> = { wave: -Infinity, nod: -Infinity };
  private lastAny = -Infinity;

  public begin(epoch: number, now: number): void {
    this.epoch = epoch;
    this.startMs = now;
    this.resetKind("wave");
    this.resetKind("nod");
  }

  public resetKind(kind: CameraGestureKind): void {
    if (kind === "wave") this.wave = new HandWaveDetector();
    else this.nod = new HeadNodDetector();
    this.lastAt[kind] = -Infinity;
  }

  public invalidate(): void {
    this.begin(-1, 0);
  }

  public observe(observation: CameraObservation, epoch: number, now: number): CameraGestureEvent | null {
    const { kind, sample, atMs } = observation;
    if (epoch < 0 || epoch !== this.epoch || !Number.isFinite(now) || !Number.isFinite(atMs)
      || atMs < this.startMs || atMs > now
      || atMs <= this.lastAt[kind]) return null;
    this.lastAt[kind] = atMs;
    if (now - atMs > CAMERA_OBSERVATION_TTL_MS) {
      // Timely, already-observed motion cannot be joined across an expired frame.
      // An out-of-order expired reply above must not reset the newer motion path.
      if (kind === "wave") this.wave.discardEvidence();
      else this.nod.discardEvidence();
      return null;
    }
    const confidence = kind === "wave"
      ? this.wave.observe(sample, atMs) ? 0.8 : null
      : this.nod.observe(sample, atMs);
    return confidence === null ? null : this.emit({ kind, source: "camera", atMs, confidence });
  }

  public simulate(kind: CameraGestureKind, now: number): CameraGestureEvent | null {
    if (!Number.isFinite(now) || this.epoch >= 0) return null;
    // Independent fixtures: demonstration never seeds or reads real tracking state.
    let confidence: number | null = null;
    if (kind === "wave") {
      if (simulateWave(now)) confidence = 0.8;
    } else {
      const detector = new HeadNodDetector();
      SYNTHETIC_NOD_PITCH.forEach((pitch, i, values) => {
        const result = detector.observe(
          { pitch, yaw: 0, roll: 0, x: 0.5, y: 0.5, size: 0.15 }, now - (values.length - 1 - i) * 125,
        );
        if (result !== null) confidence = result;
      });
    }
    return confidence === null ? null : this.emit({ kind, source: "simulation", atMs: now, confidence });
  }

  private emit(event: CameraGestureEvent): CameraGestureEvent | null {
    if (event.confidence < 0.68 || event.atMs - this.lastAny < RESPONSE_SPACING_MS
      || event.atMs - this.lastEmit[event.kind] < GESTURE_COOLDOWN_MS[event.kind]) return null;
    this.lastAny = event.atMs;
    this.lastEmit[event.kind] = event.atMs;
    return event;
  }
}
