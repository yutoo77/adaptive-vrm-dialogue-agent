import gateModule from "./coreSpeechGate.worklet.ts?worker&url";
import type { SpeechAudio } from "./SpeechController";

export type CoreSpeechKind = "manual" | "initiative";
export interface SpeechLeaseTurn {
  play(audio: SpeechAudio): Promise<void>;
  endClip(audio: SpeechAudio): void;
  close(): void;
  interrupt(): void;
}

const CAPABILITY = "shared_speech_lease_v1";
const INSTANCE = /^(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/u;
const TOKEN = /^[a-f0-9]{32}$/u;
const LEASE_PATH = "/api/core/speech/lease";
const MIN_TTL_MS = 2000;
const MAX_TTL_MS = 15_000;
const REQUEST_MS = 1150;
const RENEW_MS = 1250;
const BUFFER_MS = 550;
const RELEASE_DELAY_MS = 360;
const MAX_TURN_MS = 180_000;
const ACTIVITY_INTERVAL_MS = 1200;
const LIMIT_OUTPUT_LATENCY_S = 0.3;

export class SpeechCoordinationError extends Error {
  public constructor(message = "音声の協調を確認できませんでした。文字で続けられます。",
    public readonly reason?: "other-client-speaking") {
    super(message);
  }
}

type CoreMode = { kind: "standalone" } | { kind: "shared"; instance: string };
type Grant = { id: string; expires: number; wallExpires: number };

/** Content never crosses the coordination endpoint: only role-scoped turns and a short-lived activity marker. */
export class CoreSpeechCoordinator {
  private sawSharedCore = false;
  private statusPending: Promise<CoreMode> | null = null;
  private readonly turns = new Set<SpeechLeaseTurn>();
  private activityAt = -Infinity;
  private context: AudioContext | null = null;
  private module: Promise<void> | null = null;
  private disposed = false;

  public constructor(private readonly request: typeof fetch = (input, init) => fetch(input, init)) {}

  /** Invoke inside a trusted UI gesture; AudioContext has the same autoplay boundary as the media element. */
  public prepare(): void {
    if (this.disposed || typeof AudioContext === "undefined") return;
    try {
      if (!this.context || this.context.state === "closed") {
        const context = new AudioContext({ latencyHint: "interactive" });
        this.context = context;
        // A context that is interrupted must not resume a previous graph.
        context.addEventListener("statechange", () => {
          const state: string = context.state;
          if (this.context !== context || state === "running") return;
          this.interrupt();
        });
        this.module = context.audioWorklet?.addModule(gateModule, { credentials: "same-origin" }) ?? null;
        void this.module?.catch(() => {});
      }
      if (this.context.state !== "running") void this.context.resume().catch(() => {});
    } catch { /* When shared, play() detects missing/suspended audio and will never use a direct output route. */ }
  }

  public noteManual(): void {
    if (this.disposed || performance.now() - this.activityAt < ACTIVITY_INTERVAL_MS) return;
    this.activityAt = performance.now();
    void this.mode().then(async (mode) => {
      if (mode.kind === "shared" && !this.disposed && !document.hidden) {
        await this.call("/api/core/speech/activity", mode.instance, "POST");
      }
    }).catch(() => {});
  }

  public turn(kind: CoreSpeechKind, onLost: (error: SpeechCoordinationError) => void, allowed = () => true): SpeechLeaseTurn {
    let closed = this.disposed;
    let mode: CoreMode | null = null;
    let grant: Grant | null = null;
    let clip: { audio: SpeechAudio; graph?: OutputGraph } | null = null;
    let renew: ReturnType<typeof setTimeout> | null = null;
    let watchdog: ReturnType<typeof setTimeout> | null = null;
    const started = performance.now();
    const localDeadline = started + MAX_TURN_MS;
    const millisecondsLeft = (): number => grant ? Math.min(grant.expires - performance.now(), grant.wallExpires - Date.now()) : 0;
    const assertCurrent = (): void => {
      if (closed || this.disposed || document.hidden) throw new DOMException("Speech ended", "AbortError");
      if (!allowed()) throw new SpeechCoordinationError("音声の再生を見送りました。");
      if (performance.now() >= localDeadline) throw new SpeechCoordinationError();
    };
    const detach = (audio: SpeechAudio): void => {
      if (clip?.audio !== audio) return;
      const output = clip;
      clip = null;
      output.graph?.close();
      audio.pause();
    };
    const close = (): void => {
      if (closed) return;
      closed = true;
      this.turns.delete(turn);
      if (renew !== null) clearTimeout(renew);
      if (watchdog !== null) clearTimeout(watchdog);
      if (clip) detach(clip.audio);
      const id = grant?.id;
      const instance = mode?.kind === "shared" ? mode.instance : null;
      grant = null;
      if (id && instance) this.release(instance, id);
    };
    const lost = (): void => {
      if (closed) return;
      close();
      onLost(new SpeechCoordinationError());
    };
    const arm = (): void => {
      if (!grant || mode?.kind !== "shared" || closed) return;
      const ttl = millisecondsLeft();
      if (ttl <= 0) { lost(); return; }
      if (clip?.graph && !clip.graph.limit(grant)) { lost(); return; }
      if (watchdog !== null) clearTimeout(watchdog);
      watchdog = setTimeout(lost, Math.ceil(ttl));
      const instance = mode.instance;
      const id = grant.id;
      if (renew !== null) clearTimeout(renew);
      renew = setTimeout(() => {
        if (closed || !grant || millisecondsLeft() <= 0 || performance.now() >= localDeadline || document.hidden || !allowed()) {
          lost();
          return;
        }
        void this.lease(instance, "PATCH", { lease_id: id }).then((extended) => {
          if (closed || !grant) {
            // A raced renewal cannot reopen a graph. A successful response identifies the exact slot.
            this.release(instance, extended.id);
            return;
          }
          if (extended.id !== id || millisecondsLeft() <= 0 || !allowed()) { lost(); return; }
          grant = extended;
          arm();
        }).catch(lost);
      }, Math.min(RENEW_MS, Math.max(1, ttl - REQUEST_MS)));
    };

    const turn: SpeechLeaseTurn = {
      play: async (audio) => {
        assertCurrent();
        mode ??= await this.mode();
        assertCurrent();
        if (mode.kind === "standalone") {
          clip = { audio };
          await audio.play();
          assertCurrent();
          return;
        }
        if (!this.context || this.context.state !== "running") throw new DOMException("Gesture required", "NotAllowedError");
        if (!this.module || typeof HTMLMediaElement === "undefined" || !(audio instanceof HTMLMediaElement)) {
          throw new SpeechCoordinationError("このブラウザでは協調音声を再生できません。文字で続けられます。");
        }
        const context = this.context;
        await this.module.catch(() => { throw new SpeechCoordinationError(); });
        assertCurrent();
        if (context !== this.context || context.state !== "running"
          || context.baseLatency + (context.outputLatency || 0) > LIMIT_OUTPUT_LATENCY_S) {
          throw new SpeechCoordinationError("音声機器の状態を確認できません。文字で続けられます。");
        }
        if (!grant) {
          const instance = mode.instance;
          const acquired = await this.lease(instance, "POST", { kind });
          try { assertCurrent(); } catch (error: unknown) {
            this.release(instance, acquired.id);
            throw error;
          }
          grant = acquired;
        }
        if (millisecondsLeft() <= 0) { lost(); throw new SpeechCoordinationError(); }
        const graph = makeOutputGraph(context, audio, lost);
        clip = { audio, graph };
        arm();
        assertCurrent();
        await audio.play();
        assertCurrent();
        if (millisecondsLeft() <= 0) { lost(); throw new SpeechCoordinationError(); }
      },
      endClip: detach,
      close,
      interrupt: lost,
    };
    if (!closed) this.turns.add(turn);
    return turn;
  }

  public interrupt(): void {
    for (const turn of this.turns) turn.interrupt();
  }

  public dispose(): void {
    this.disposed = true;
    this.interrupt();
    void this.context?.close().catch(() => {});
    this.context = null;
  }

  private mode(): Promise<CoreMode> {
    if (this.statusPending) return this.statusPending;
    const pending = this.discover().finally(() => {
      if (this.statusPending === pending) this.statusPending = null;
    });
    this.statusPending = pending;
    return pending;
  }

  private async discover(): Promise<CoreMode> {
    const response = await this.call("/api/core/status");
    const value: unknown = await response.json().catch(() => null);
    if (!this.sawSharedCore && response.status === 503 && object(value)?.detail === "shared_core_disabled"
        && response.headers.get("x-adaptive-proxy-speech-mode") === "standalone") {
      return { kind: "standalone" };
    }
    const body = object(value);
    if (!response.ok || body?.client !== "web" || body.protocol !== 1 || typeof body.instance !== "string" || !INSTANCE.test(body.instance)) {
      throw new SpeechCoordinationError();
    }
    this.sawSharedCore = true;
    if (!Array.isArray(body.capabilities) || !body.capabilities.includes(CAPABILITY)) {
      throw new SpeechCoordinationError("このCoreは音声の協調再生に対応していません。文字で続けられます。");
    }
    return { kind: "shared", instance: body.instance };
  }

  private async lease(instance: string, method: "POST" | "PATCH", payload: object): Promise<Grant> {
    const now = performance.now();
    const wall = Date.now();
    const response = await this.call(LEASE_PATH, instance, method, JSON.stringify(payload));
    const body = object(await response.json().catch(() => null));
    if (!response.ok) {
      if (body?.detail === "speech_lease_busy") {
        throw new SpeechCoordinationError("もう一方で音声を再生中です。文字で続けられます。", "other-client-speaking");
      }
      if (body?.detail === "speech_lease_starting") throw new SpeechCoordinationError("Coreの起動直後です。少し待って音声を再生してください。");
      throw new SpeechCoordinationError();
    }
    if (typeof body?.lease_id !== "string" || !TOKEN.test(body.lease_id)
        || typeof body.ttl_ms !== "number" || !Number.isSafeInteger(body.ttl_ms)
        || body.ttl_ms < MIN_TTL_MS || body.ttl_ms > MAX_TTL_MS) throw new SpeechCoordinationError();
    return { id: body.lease_id, expires: now + body.ttl_ms - BUFFER_MS, wallExpires: wall + body.ttl_ms - BUFFER_MS };
  }

  private release(instance: string, id: string): void {
    // Unloading before this reaches Core is fine; no early release, then TTL is the fallback.
    setTimeout(() => { void this.call(LEASE_PATH, instance, "DELETE", undefined, id).catch(() => {}); }, RELEASE_DELAY_MS);
  }

  private async call(path: string, instance?: string, method = "GET", body?: string, id?: string): Promise<Response> {
    try {
      return await this.request(path, {
        method, redirect: "error", credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(REQUEST_MS),
        headers: {
          ...(instance ? { "X-Adaptive-Expected-Instance": instance } : {}),
          ...(id ? { "X-Adaptive-Speech-Lease": id } : {}),
          ...(body ? { "Content-Type": "application/json" } : {}),
        },
        ...(body ? { body } : {}),
      });
    } catch { throw new SpeechCoordinationError(); }
  }
}

function object(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" ? value as Record<string, unknown> : null;
}

interface OutputGraph {
  limit(grant: Grant): boolean;
  close(): void;
}

function makeOutputGraph(context: AudioContext, audio: HTMLMediaElement, lost: () => void): OutputGraph {
  // Taking the MediaElement into the graph removes its direct output path and retains its timing/pitch behavior.
  const gate = context.createGain();
  gate.gain.value = 0;
  const worklet = new AudioWorkletNode(context, "core-speech-gate", { outputChannelCount: [1] });
  const input = context.createMediaElementSource(audio);
  worklet.port.onmessage = lost;
  worklet.addEventListener("processorerror", lost, { once: true });
  input.connect(gate).connect(worklet).connect(context.destination);
  let closed = false;
  return {
    limit(grant) {
      const left = Math.min(grant.expires - performance.now(), grant.wallExpires - Date.now());
      if (closed || left <= 0 || context.state !== "running") return false;
      const now = context.currentTime;
      gate.gain.cancelScheduledValues(now);
      gate.gain.setValueAtTime(1, now);
      gate.gain.setValueAtTime(0, now + left / 1000);
      worklet.port.postMessage(grant.wallExpires);
      return true;
    },
    close() {
      if (closed) return;
      closed = true;
      gate.gain.cancelScheduledValues(context.currentTime);
      gate.gain.setValueAtTime(0, context.currentTime);
      input.disconnect();
      gate.disconnect();
      worklet.disconnect();
      worklet.port.onmessage = null;
      worklet.port.close();
    },
  };
}
