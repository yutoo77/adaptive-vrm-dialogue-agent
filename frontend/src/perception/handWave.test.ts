import { expect, it } from "vitest";
import { HandWaveDetector, simulateWave } from "./HandWaveDetector";
import type { WaveObservation } from "./HandWaveDetector";
import { readOpenPalm } from "./PalmObservation";

const lateralWave = [0.41, 0.47, 0.55, 0.50, 0.44, 0.40, 0.46, 0.54];
const palm = (x: number, y = 0.47, side = "Right"): WaveObservation => ({ x, y, side, width: 0.09 });

function move(detector: HandWaveDetector, xs: readonly number[], start = 0): number {
  return xs.filter((x, i) => detector.observe(palm(x), start + 125 * i)).length;
}

it("emits one event after an open palm reverses twice, not on a stationary palm", () => {
  expect(move(new HandWaveDetector(), lateralWave)).toBe(1);
  expect(move(new HandWaveDetector(), [0.401, 0.41, 0.406, 0.39, 0.401, 0.407, 0.40, 0.39])).toBe(0);
  expect(move(new HandWaveDetector(), [0.40, 0.42, 0.44, 0.46, 0.48, 0.50, 0.53, 0.55])).toBe(0);
  expect(simulateWave(1000)).toBe(true);
});

it("does not combine stale timestamps, left/right tracks, or vertical movement into a wave", () => {
  const stale = new HandWaveDetector();
  expect(lateralWave.filter((x) => stale.observe(palm(x), 120)).length).toBe(0);
  const mixed = new HandWaveDetector();
  expect(lateralWave.filter((x, i) => mixed.observe(palm(x, 0.47, i % 2 ? "Left" : "Right"), 125 * i)).length).toBe(0);
  const vertical = new HandWaveDetector();
  expect(lateralWave.filter((x, i) => vertical.observe(palm(x, x), 125 * i)).length).toBe(0);
});

it("does not join separated detections and rejects jumps while tracking", () => {
  const separated = new HandWaveDetector();
  expect(move(separated, lateralWave.slice(0, 5))).toBe(0);
  expect(separated.observe(null, 1250)).toBe(false);
  expect(move(separated, lateralWave.slice(5), 2000)).toBe(0);
  expect(move(new HandWaveDetector(), [0.1, 0.9, 0.1, 0.9, 0.1, 0.9, 0.1, 0.9])).toBe(0);
});

it("rejects sparse palm reacquisitions instead of joining them into a continuous stroke", () => {
  const detector = new HandWaveDetector();
  const results: boolean[] = [];
  for (const [i, x] of lateralWave.entries()) {
    results.push(detector.observe(palm(x), i * 150));
    results.push(detector.observe(null, i * 150 + 75));
  }
  expect(results.some(Boolean)).toBe(false);
});

it("keeps one isolated missed observation within an otherwise continuous wave", () => {
  const detector = new HandWaveDetector();
  const results: boolean[] = [];
  for (const [i, x] of lateralWave.entries()) {
    results.push(detector.observe(palm(x), i * 125));
    if (i === 3) results.push(detector.observe(null, i * 125 + 60));
  }
  expect(results.filter(Boolean)).toHaveLength(1);
});

it("requires rest plus cooldown instead of repeating across one continuous wave", () => {
  const detector = new HandWaveDetector();
  expect(move(detector, Array.from({ length: 6 }, () => lateralWave).flat())).toBe(1);
  expect(move(detector, Array(7).fill(0.46), 6000)).toBe(0);
  expect(move(detector, lateralWave, 6875)).toBe(1);
});

it("uses palm geometry to reject a closed hand while ignoring fingertip jitter", () => {
  const points = Array.from({ length: 21 }, () => ({ x: 0.5, y: 0.6 }));
  for (const [base, joint, tip, x] of [
    [5, 6, 8, 0.44], [9, 10, 12, 0.48], [13, 14, 16, 0.52], [17, 18, 20, 0.56],
  ] as const) {
    points[base] = { x, y: 0.5 };
    points[joint] = { x, y: 0.4 };
    points[tip] = { x, y: 0.3 };
  }
  const open = readOpenPalm(points, "Right", 4 / 3);
  expect(open?.width).toBeCloseTo(0.12);
  expect(open?.x).toBeCloseTo(0.5);
  for (const i of [8, 12, 16, 20]) points[i] = { x: 0.5, y: 0.52 };
  expect(readOpenPalm(points, "Right", 4 / 3)).toBeNull();
});
