import { describe, expect, it } from "vitest";
import { CameraGestureRouter } from "./CameraGestureRouter";
import type { CameraGestureEvent, CameraObservation } from "./CameraGestureRouter";
import { readFacePose } from "./FacePoseObservation";
import type { FacePoseObservation } from "./FacePoseObservation";
import { HeadNodDetector, SYNTHETIC_NOD_PITCH } from "./HeadNodDetector";

const face = (pitch: number, changes: Partial<FacePoseObservation> = {}): FacePoseObservation => ({
  x: 0.5, y: 0.52, size: 0.17, pitch, yaw: -2, roll: 0, ...changes,
});
const negative = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
const motion = [0.41, 0.47, 0.55, 0.50, 0.44, 0.40, 0.46, 0.54];
const sampleFace = (pitch: number, atMs: number): CameraObservation => ({ kind: "nod", atMs, sample: face(pitch) });
const samplePalm = (x: number, atMs: number): CameraObservation => ({
  kind: "wave", atMs, sample: { x, y: 0.47, width: 0.09, side: "Right" },
});

function makeNod(detector: HeadNodDetector, samples: readonly (FacePoseObservation | null)[], start = 0): number[] {
  return samples.flatMap((sample, i) => {
    const evidence = detector.observe(sample, start + i * 125);
    return evidence === null ? [] : [evidence];
  });
}

describe("head-motion measurement, not face identity or facial emotion", () => {
  it("reads column-major orientation and only a small center/scale from the face", () => {
    const points = Array.from({ length: 478 }, () => ({ x: 0, y: 0 }));
    points[33] = { x: 0.41, y: 0.44 };
    points[263] = { x: 0.59, y: 0.44 };
    points[10] = { x: 0.51, y: 0.25 };
    points[152] = { x: 0.49, y: 0.75 };
    const c = Math.cos(Math.PI / 9), s = Math.sin(Math.PI / 9);
    const matrix = { rows: 4, columns: 4, data: [1, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, 4, 5, 6, 1] };
    const observation = readFacePose(matrix, points);
    expect(observation).toEqual({
      pitch: 20, yaw: 0, roll: 0, x: 0.5, y: 0.5, size: expect.closeTo(0.18, 8),
    });
    expect(readFacePose({ ...matrix, rows: 3 }, points)).toBeNull();
    expect(readFacePose(matrix, points.slice(0, 150))).toBeNull();
    points[33] = { x: 0, y: 0.5 };
    expect(readFacePose(matrix, points)).toBeNull();
  });

  it("detects a coherent nod with an offset neutral pose and then settles", () => {
    const detector = new HeadNodDetector();
    const samples = SYNTHETIC_NOD_PITCH.map((sample) => face(sample + 13));
    const score = makeNod(detector, samples);
    expect(score).toHaveLength(1);
    expect(score[0]).toBeGreaterThan(0.7);
    expect(makeNod(detector, samples, 1375)).toEqual([]);
    expect(makeNod(detector, samples, 4200)).toHaveLength(1);
  });

  it("rejects a brief pitch spike even when delayed return frames add elapsed time", () => {
    const detector = new HeadNodDetector();
    const rows: [number, number][] = [
      [0, 0], [125, 0], [250, 0], [375, 0], [500, 0],
      [625, 14], [645, 15], [750, 6], [875, 1], [1000, 0],
    ];
    expect(rows.flatMap(([atMs, pitch]) => {
      const event = detector.observe(face(pitch), atMs);
      return event === null ? [] : [event];
    })).toEqual([]);
  });

  it("keeps a supported dip through threshold noise and requires a stable return", () => {
    const detector = new HeadNodDetector();
    const dip = [0, 0.2, 0, 0.1, 0, 10.6, 8.8, 8.9, 5, 2, 0];
    expect(makeNod(detector, dip.map((pitch) => face(pitch)), 0)).toHaveLength(1);
  });

  it("rejects accumulated pan or zoom even when each step appears continuous", () => {
    const changingFraming = SYNTHETIC_NOD_PITCH.map((pitch, i) => face(pitch, {
      y: 0.5 + (i > 4 ? (i - 4) * 0.028 : 0),
      size: 0.16 + (i > 4 ? (i - 4) * 0.005 : 0),
    }));
    expect(makeNod(new HeadNodDetector(), changingFraming)).toEqual([]);
  });

  it.each([
    ["static", negative.map((pitch) => face(pitch))],
    ["translation", negative.map((pitch, i) => face(pitch, { y: 0.5 + (i % 4) * 0.015 }))],
    ["head shake", negative.map((pitch, i) => face(pitch, { yaw: i > 5 && i < 9 ? 22 : -2 }))],
    ["oblique dip", SYNTHETIC_NOD_PITCH.map((pitch, i) => face(pitch, { roll: i > 5 && i < 9 ? 18 : 0 }))],
    ["zoom jump", SYNTHETIC_NOD_PITCH.map((pitch, i) => face(pitch, { size: i < 6 ? 0.17 : 0.29 }))],
    ["track lost", SYNTHETIC_NOD_PITCH.map((pitch, i) => i === 8 ? null : face(pitch))],
    ["looking up", SYNTHETIC_NOD_PITCH.map((pitch) => face(-pitch))],
    ["one bad frame", negative.map((pitch, i) => face(i === 6 ? 21 : pitch))],
    ["held down", Array(21).fill(face(25)).concat(Array(6).fill(face(0)))],
  ] as const)("does not treat %s as a nod", (_label, samples) => {
    expect(makeNod(new HeadNodDetector(), samples)).toEqual([]);
  });
});

describe("common camera event router", () => {
  function run(router: CameraGestureRouter, records: readonly CameraObservation[], epoch: number): CameraGestureEvent[] {
    return records.flatMap((sample) => {
      const event = router.observe(sample, epoch, sample.atMs + 50);
      return event ? [event] : [];
    });
  }

  it("keeps wave and nod independent with a common short reaction gap", () => {
    const router = new CameraGestureRouter();
    router.begin(1, 0);
    // Wave is recognized shortly before the nod. The nod's valid evidence is suppressed, not queued.
    const waves = motion.map((x, i) => samplePalm(x, 250 + i * 125));
    const nods = SYNTHETIC_NOD_PITCH.map((pitch, i) => sampleFace(pitch, i * 125));
    expect(run(router, [...waves, ...nods].sort((a, b) => a.atMs - b.atMs), 1)).toEqual([
      { kind: "wave", source: "camera", atMs: 1000, confidence: 0.8 },
    ]);
    const later = SYNTHETIC_NOD_PITCH.map((pitch, i) => sampleFace(pitch, 5000 + i * 125));
    expect(run(router, later, 1)).toMatchObject([{ kind: "nod", source: "camera", atMs: 6250 }]);
  });

  it("discards stale, future, before-start, repeated and stopped results", () => {
    const router = new CameraGestureRouter();
    router.begin(4, 1000);
    for (let i = 0; i < motion.length; i += 1) {
      const atMs = i * 125;
      expect(router.observe(samplePalm(motion[i]!, atMs), 4, atMs + 1)).toBeNull();
      expect(router.observe(samplePalm(motion[i]!, atMs + 1000), 4, atMs + 1500)).toBeNull();
      expect(router.observe(samplePalm(motion[i]!, atMs + 1000), 4, atMs + 950)).toBeNull();
    }
    const warm = motion.map((x, i) => samplePalm(x, 2500 + i * 125));
    expect(run(router, warm, 4)).toHaveLength(1);
    expect(run(router, warm, 4)).toEqual([]);
    router.invalidate();
    expect(run(router, warm, 4)).toEqual([]);
    router.begin(5, 10_000);
    expect(run(router, warm.map((s) => ({ ...s, atMs: s.atMs + 10_000 })), 4)).toEqual([]);
  });

  it("rejects slightly future timestamps without poisoning the real frame at the same timestamp", () => {
    const router = new CameraGestureRouter();
    router.begin(1, 100);
    const records = motion.map((x, i) => samplePalm(x, 100 + i * 125));
    for (const sample of records) expect(router.observe(sample, 1, sample.atMs - 1)).toBeNull();
    expect(run(router, records, 1)).toHaveLength(1);
  });

  it("does not bridge expired evidence into a nod after an interrupted dip", () => {
    const router = new CameraGestureRouter();
    router.begin(1, 0);
    const dip = SYNTHETIC_NOD_PITCH.slice(0, 8).map((pitch, i) => sampleFace(pitch, i * 125));
    expect(run(router, dip, 1)).toEqual([]);
    expect(router.observe(sampleFace(14, 876), 1, 1217)).toBeNull();
    expect(run(router, [sampleFace(0, 1217), sampleFace(0, 1342)], 1)).toEqual([]);
  });

  it("reports simulation honestly and prevents overlap with an active camera", () => {
    const router = new CameraGestureRouter();
    expect(router.simulate("wave", 0)).toMatchObject({ kind: "wave", source: "simulation" });
    expect(router.simulate("nod", 500)).toBeNull();
    expect(router.simulate("nod", 1000)).toMatchObject({ kind: "nod", source: "simulation", atMs: 1000 });
    expect(router.simulate("wave", 2000)).toBeNull();
    router.begin(2, 2000);
    expect(router.simulate("nod", 4000)).toBeNull();
  });
});
