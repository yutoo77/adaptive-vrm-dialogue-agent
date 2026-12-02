/** A normalized open-palm observation. No frame or complete landmarks leave the recognizer. */
export interface WaveObservation {
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly side: string;
}

interface TimedObservation extends WaveObservation {
  readonly atMs: number;
}

const SAMPLE_WINDOW_MS = 1550;
const MAX_FRAME_GAP_MS = 360;
const MIN_MOTION_MS = 520;
const COOLDOWN_MS = 3800;
const REARM_REST_MS = 520;

export class HandWaveDetector {
  private samples: TimedObservation[] = [];
  private missingAt: number[] = [];
  private lastAtMs = -Infinity;
  private lastSeenAtMs = -Infinity;
  private nextWaveMs = -Infinity;
  private needsRest = false;

  /** A wave is lateral open-palm movement with two genuine direction reversals. */
  public observe(observation: WaveObservation | null, atMs: number): boolean {
    if (!Number.isFinite(atMs) || atMs <= this.lastAtMs) return false;
    this.lastAtMs = atMs;

    if (atMs - this.lastSeenAtMs > MAX_FRAME_GAP_MS) {
      this.discardEvidence();
      this.needsRest = false;
    }
    this.missingAt = this.missingAt.filter((time) => atMs - time <= SAMPLE_WINDOW_MS);
    if (!observation || !validObservation(observation)) {
      if (this.samples.length) {
        this.missingAt.push(atMs);
        if (this.missingAt.length > 32) this.missingAt.shift();
      }
      return false;
    }
    this.lastSeenAtMs = atMs;

    const current = { ...observation, atMs };
    const last = this.samples.at(-1);
    if (last && (
      current.side !== last.side ||
      Math.hypot(last.x - current.x, last.y - current.y) > Math.max(0.18, 2.6 * current.width) ||
      current.width > 1.7 * last.width || last.width > 1.7 * current.width
    )) {
      // Different hands or a large tracking jump do not connect into one wave.
      this.discardEvidence();
    }
    this.samples.push(current);
    while (this.samples.length > 32 || this.samples[0]!.atMs < atMs - SAMPLE_WINDOW_MS) {
      this.samples.shift();
    }

    if (this.needsRest) {
      const rest = this.samples.filter((sample) => sample.atMs >= atMs - REARM_REST_MS - 150);
      if (rest.length >= 4 && atMs - rest[0]!.atMs >= REARM_REST_MS && span(rest, "x") < 0.025
        && !this.missingAt.some((time) => time >= rest[0]!.atMs)) {
        this.samples = [current];
        this.needsRest = false;
      }
      return false;
    }
    const first = this.samples[0]!;
    if (atMs < this.nextWaveMs || this.samples.length < 7 || atMs - first.atMs < MIN_MOTION_MS) return false;
    const missing = this.missingAt.filter((time) => time >= first.atMs).length;
    // Allow a small number of transient misses, but not sparse reacquisitions.
    if (missing > 2) return false;

    const sizes = this.samples.map((sample) => sample.width).sort((a, b) => a - b);
    const scale = sizes[Math.floor(sizes.length / 2)]!;
    const horizontal = span(this.samples, "x");
    const vertical = span(this.samples, "y");
    const excursion = Math.max(0.035, scale * 0.58);
    if (horizontal < Math.max(0.068, scale * 0.92) || vertical > horizontal * 0.70) return false;
    if (countReversals(this.samples, excursion) < 2) return false;

    this.nextWaveMs = atMs + COOLDOWN_MS;
    this.needsRest = true;
    this.samples = [current];
    this.missingAt = [];
    return true;
  }

  public discardEvidence(): void {
    this.samples = [];
    this.missingAt = [];
  }
}

function validObservation({ x, y, width, side }: WaveObservation): boolean {
  return [x, y, width].every(Number.isFinite) && x >= 0 && x <= 1 && y >= 0 && y <= 1
    && width >= 0.024 && width <= 0.38 && (side === "Left" || side === "Right");
}

function span(samples: readonly TimedObservation[], axis: "x" | "y"): number {
  const values = samples.map((sample) => sample[axis]);
  return Math.max(...values) - Math.min(...values);
}

function countReversals(samples: readonly TimedObservation[], excursion: number): number {
  let extreme = samples[0]!.x;
  let direction = 0;
  let reversals = 0;
  for (const { x } of samples.slice(1)) {
    const delta = x - extreme;
    if (!direction) {
      if (Math.abs(delta) >= excursion) {
        direction = Math.sign(delta);
        extreme = x;
      }
    } else if (delta * direction > 0) {
      extreme = x;
    } else if (Math.abs(delta) >= excursion) {
      direction *= -1;
      extreme = x;
      reversals += 1;
    }
  }
  return reversals;
}

export function simulateWave(atMs: number): boolean {
  const detector = new HandWaveDetector();
  const xs = [0.42, 0.47, 0.56, 0.52, 0.45, 0.40, 0.44, 0.52];
  return xs.some((x, index) => detector.observe(
    { x, y: 0.47, width: 0.085, side: "Right" }, atMs - ((xs.length - index - 1) * 125),
  ));
}
