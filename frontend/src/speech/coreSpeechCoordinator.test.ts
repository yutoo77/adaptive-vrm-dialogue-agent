import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CoreSpeechCoordinator, SpeechCoordinationError } from "./CoreSpeechCoordinator";

const instance = "a".repeat(32);
const lease = "b".repeat(32);
const status = (capabilities: unknown = ["shared_speech_lease_v1"]) =>
  Response.json({ protocol: 1, client: "web", instance, capabilities });
const standalone = (proxyMode = "standalone") => Response.json({ detail: "shared_core_disabled" },
  { status: 503, headers: { "x-adaptive-proxy-speech-mode": proxyMode } });
const grant = () => Response.json({ lease_id: lease, ttl_ms: 6000 });

class Media {
  public currentTime = 0;
  public playbackRate = 1;
  public duration = 2;
  public readonly play = vi.fn(() => Promise.resolve());
  public readonly pause = vi.fn();
  public readonly addEventListener = vi.fn();
}

const gainAutomation = { value: 0, setValueAtTime: vi.fn(), cancelScheduledValues: vi.fn() };
const disconnect = vi.fn();
class Node extends EventTarget {
  public readonly port = { postMessage: vi.fn(), onmessage: null, close: vi.fn() };
  public readonly gain = gainAutomation;
  public connect(next: Node): Node { return next; }
  public readonly disconnect = disconnect;
}

class Context extends EventTarget {
  public readonly destination = new Node();
  public readonly audioWorklet = { addModule: vi.fn(() => Promise.resolve()) };
  public currentTime = 10;
  public baseLatency = 0.02;
  public outputLatency = 0.03;
  public state = "running";
  public createGain(): Node { return new Node(); }
  public createMediaElementSource(): Node { return new Node(); }
  public async close(): Promise<void> { this.state = "closed"; }
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date", "performance"] });
  vi.stubGlobal("document", { hidden: false });
  vi.stubGlobal("AudioContext", Context);
  vi.stubGlobal("AudioWorkletNode", Node);
  vi.stubGlobal("HTMLMediaElement", Media);
  gainAutomation.setValueAtTime.mockClear();
  disconnect.mockClear();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("Core coordination at the Web output", () => {
  it("invokes the native fetch without using the coordinator as its receiver", async () => {
    const native = vi.fn(function (this: unknown) {
      expect(this).toBeUndefined();
      return Promise.resolve(standalone());
    });
    vi.stubGlobal("fetch", native);
    const core = new CoreSpeechCoordinator();
    const turn = core.turn("manual", vi.fn());
    const clip = new Media();
    await turn.play(clip);
    expect(native).toHaveBeenCalledOnce();
    expect(clip.play).toHaveBeenCalledOnce();
    turn.close();
  });

  it("keeps the explicitly standalone HTTP-503 mode, without sending coordination activity", async () => {
    const request = vi.fn<typeof fetch>(async () => standalone());
    const core = new CoreSpeechCoordinator(request);
    const first = new Media();
    const turn = core.turn("manual", vi.fn());
    await turn.play(first);
    expect(first.play).toHaveBeenCalledOnce();
    turn.close();
    expect(first.pause).toHaveBeenCalledOnce();
    expect(request.mock.calls.map(([path]) => path)).toEqual(["/api/core/status"]);
  });

  it("does not silently play when the old configured Core, authentication, or discovery is unavailable", async () => {
    for (const response of [status([]), new Response(null, { status: 404 }), standalone("shared"),
      new Response(null, { status: 401 }), Response.json({ detail: "busy" }, { status: 503 })]) {
      const first = new Media();
      const core = new CoreSpeechCoordinator(async () => response);
      const turn = core.turn("manual", vi.fn());
      await expect(turn.play(first)).rejects.toBeInstanceOf(SpeechCoordinationError);
      expect(first.play).not.toHaveBeenCalled();
      turn.close();
    }
  });

  it("keeps one lease through the gap, pins every request, and releases only after silencing", async () => {
    const request = vi.fn<typeof fetch>(async (path, init) => {
      if (path === "/api/core/status") return status();
      if (init?.method === "DELETE") {
        expect(disconnect).toHaveBeenCalledTimes(6);
        return new Response(null, { status: 204 });
      }
      return grant();
    });
    const core = new CoreSpeechCoordinator(request);
    core.prepare();
    const turn = core.turn("manual", vi.fn());
    const first = new Media();
    const second = new Media();
    await turn.play(first);
    expect(first.play).toHaveBeenCalledOnce();
    expect(gainAutomation.setValueAtTime.mock.calls).toContainEqual([0, 15.45]);
    turn.endClip(first);
    await vi.advanceTimersByTimeAsync(1350);
    await turn.play(second);
    expect(second.play).toHaveBeenCalledOnce();
    expect(request.mock.calls.map(([, init]) => init?.method)).toEqual(["GET", "POST", "PATCH"]);
    turn.close();
    expect(second.pause).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(500);
    for (const [, init] of request.mock.calls.slice(1)) {
      expect(new Headers(init?.headers).get("X-Adaptive-Expected-Instance")).toBe(instance);
    }
    const [, release] = request.mock.calls.at(-1)!;
    expect(release?.method).toBe("DELETE");
    expect(new Headers(release?.headers).get("X-Adaptive-Speech-Lease")).toBe(lease);
  });

  it("silences and stops an initiative when renewal is denied and never switches to legacy output", async () => {
    let discoveries = 0;
    const request = vi.fn<typeof fetch>(async (path, init) => {
      if (path === "/api/core/status") return ++discoveries === 1 ? status() : standalone();
      if (init?.method === "PATCH") return Response.json({ detail: "speech_lease_interrupted" }, { status: 409 });
      return init?.method === "POST" ? grant() : new Response(null, { status: 204 });
    });
    const first = new Media();
    const lost = vi.fn();
    const core = new CoreSpeechCoordinator(request);
    core.prepare();
    const turn = core.turn("initiative", lost);
    await turn.play(first);
    await vi.advanceTimersByTimeAsync(1350);
    expect(first.pause).toHaveBeenCalledOnce();
    expect(lost).toHaveBeenCalledOnce();
    const newer = new Media();
    const afterRestart = core.turn("manual", vi.fn());
    await expect(afterRestart.play(newer)).rejects.toBeInstanceOf(SpeechCoordinationError);
    expect(newer.play).not.toHaveBeenCalled();
    afterRestart.close();
  });

  it("discards the audio and releases the exact lease after a raced pending grant", async () => {
    let releaseAcquire!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { releaseAcquire = resolve; });
    const request = vi.fn<typeof fetch>(async (path, init) => path === "/api/core/status" ? status()
      : init?.method === "POST" ? pending : new Response(null, { status: 204 }));
    const media = new Media();
    const core = new CoreSpeechCoordinator(request);
    core.prepare();
    const turn = core.turn("manual", vi.fn());
    const play = turn.play(media);
    await vi.advanceTimersByTimeAsync(1);
    expect(request.mock.calls.map(([, init]) => init?.method)).toEqual(["GET", "POST"]);
    turn.close();
    releaseAcquire(grant());
    await expect(play).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(450);
    expect(media.play).not.toHaveBeenCalled();
    const [, release] = request.mock.calls.at(-1)!;
    expect(release?.method).toBe("DELETE");
    expect(new Headers(release?.headers).get("X-Adaptive-Speech-Lease")).toBe(lease);
  });

  it("sends a throttled activity marker with an instance pin and no payload", async () => {
    const request = vi.fn<typeof fetch>(async (path) => path === "/api/core/status" ? status()
      : new Response(null, { status: 204 }));
    const core = new CoreSpeechCoordinator(request);
    core.noteManual();
    core.noteManual();
    await vi.advanceTimersByTimeAsync(1);
    expect(request.mock.calls.map(([path]) => path)).toEqual(["/api/core/status", "/api/core/speech/activity"]);
    const [, activity] = request.mock.calls[1]!;
    expect(activity?.method).toBe("POST");
    expect(activity?.body).toBeUndefined();
    expect(new Headers(activity?.headers).get("X-Adaptive-Expected-Instance")).toBe(instance);
  });
});
