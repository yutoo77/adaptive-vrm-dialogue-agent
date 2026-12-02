import { afterEach, beforeEach, expect, it, vi } from "vitest";

class ProcessorHost {
  readonly port = { onmessage: null as ((event: MessageEvent<unknown>) => void) | null, postMessage: vi.fn() };
}

type Gate = ProcessorHost & { process(input: Float32Array[][], output: Float32Array[][]): boolean };
let GateClass: new () => Gate;
const source = [[Float32Array.of(0.2, -0.4)]];

beforeEach(async () => {
  vi.resetModules();
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(10_000);
  vi.stubGlobal("AudioWorkletProcessor", ProcessorHost);
  vi.stubGlobal("registerProcessor", (name: string, implementation: new () => Gate) => {
    expect(name).toBe("core-speech-gate");
    GateClass = implementation;
  });
  await import("./coreSpeechGate.worklet");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function frame(gate: Gate): { active: boolean; samples: Float32Array } {
  const samples = new Float32Array(2);
  return { active: gate.process(source, [[samples]]), samples };
}

it("passes audio only between render-plane permission and its deadline", () => {
  const gate = new GateClass();
  expect(frame(gate)).toEqual({ active: true, samples: new Float32Array(2) });
  gate.port.onmessage?.(new MessageEvent("message", { data: 16_000 }));
  expect(frame(gate)).toEqual({ active: true, samples: source[0]![0] });
  vi.setSystemTime(16_000);
  expect(frame(gate)).toEqual({ active: false, samples: new Float32Array(2) });
  gate.port.onmessage?.(new MessageEvent("message", { data: 17_000 }));
  expect(frame(gate)).toEqual({ active: false, samples: new Float32Array(2) });
  expect(gate.port.postMessage).toHaveBeenCalledExactlyOnceWith("closed");
});

it("retires the playback graph if its local wall clock moves backwards", () => {
  const gate = new GateClass();
  gate.port.onmessage?.(new MessageEvent("message", { data: 16_000 }));
  expect(frame(gate).active).toBe(true);
  vi.setSystemTime(9_200);
  expect(frame(gate)).toEqual({ active: false, samples: new Float32Array(2) });
});
