import type { CharacterState, PerformanceGesture } from "../types/character";
import { EmbodiedPresence, SPEECH_SETTLE_SECONDS, type PresenceFrame, type PresencePhase, type QuietInput } from "./EmbodiedPresence";
import {
  clearStageFrame, createStageFrame, sampleStageMotion, STAGE_CHANNELS, stageDuration, type StageFrame,
} from "./StageMotionLibrary";
import {
  MAX_SPEECH_STAGE_INTENSITY, STAGE_DELIVERIES, STAGE_FOCUSES, STAGE_INTENTS, STAGE_MOTIONS,
  type StageDelivery, type StageDeliveryCue,
  type StageFocus, type StageIntent, type StageMotionName, type StagePerformanceDirection, type StagePreferences,
  type StageSpeechClock,
} from "./stagecraftTypes";

type Source = "idle" | "turn" | "cue" | "state" | "interval" | "visual" | "attention" | "preview";
type Cue = {
  readonly motion: StageMotionName;
  readonly source: Source;
  readonly at: number;
  readonly strength: number;
  readonly direction: -1 | 1;
  readonly focusAmount: number;
  readonly attentionY: number;
  readonly delivery: StageDelivery;
  readonly focus: StageFocus;
  readonly mirror?: boolean;
  readonly intervalSeconds?: number;
  readonly clock?: StageSpeechClock;
  readonly phrasing?: PhraseAccent | null;
};
type PhraseAccent = { readonly speechAt: number; readonly poseAt: number };
type Rank = readonly [StageMotionName, number];
type DeliveryProfile = {
  readonly amplitude: number;
  readonly armWeight: number;
  readonly speed: number;
  readonly face: number;
  readonly spacing: number;
};
const DELIVERY: Readonly<Record<StageDelivery, DeliveryProfile>> = {
  steady: { amplitude: 1, armWeight: 1, speed: 1, face: 1, spacing: 1 },
  warm: { amplitude: .91, armWeight: 1, speed: .93, face: 1.08, spacing: 1.12 },
  subdued: { amplitude: .68, armWeight: .19, speed: .86, face: .78, spacing: 1.36 },
  animated: { amplitude: 1.16, armWeight: 1, speed: 1.09, face: 1.12, spacing: .91 },
};

const PRIORITY: Readonly<Record<Source, number>> = {
  idle: 10, turn: 40, cue: 40, state: 66, interval: 68, attention: 70, visual: 74, preview: 82,
};
const INTENT_PALETTES: Readonly<Record<StageIntent, readonly Rank[]>> = {
  neutral: [], greeting: [["welcome", 1], ["nod", .42]],
  celebrate: [["delight", 1], ["welcome", .7]], surprise: [["surprise", 1], ["lean", .66]],
  reflection: [["ponder", 1], ["aside", .78]], empathy: [["reassure", 1], ["listen", .77]],
  serious: [["listen", 1], ["nod", .64]], agreement: [["nod", 1], ["welcome", .54]],
  explanation: [["explain", 1], ["contrast", .87]], curiosity: [["lean", 1], ["puzzle", .85]],
  humor: [["puzzle", 1], ["delight", .88]],
};
const CUE_MOTION: Partial<Record<PerformanceGesture, StageMotionName>> = {
  small_nod: "nod", head_tilt: "puzzle", soft_bounce: "delight",
};
const IDLE_PALETTE: readonly Rank[] = [["idleShift", 1], ["aside", .88]];
const QUIET = new Set<StageMotionName>(["listen", "nod", "reassure"]);
const ARM_CHANNELS = STAGE_CHANNELS.filter((channel) => channel.startsWith("left") || channel.startsWith("right"));
const BLEND_SECONDS = .22;
const PHRASE_BRIDGE_SECONDS = .46;
const NATURAL_ACCENTS: Partial<Record<StageMotionName, number>> = {
  nod: .19, welcome: .47, delight: .46, reassure: .48, explain: .46, contrast: .35,
  surprise: .25, listen: .45, ponder: .45, lean: .48, puzzle: .43, aside: .46, focus: .52,
};
// Alternate hand/weight for a repeated, direction-free explanation. Avoid
// mirroring the established greeting, interface focus, or camera response.
const MIRRORABLE = new Set<StageMotionName>(["explain", "contrast", "idleShift", "puzzle"]);

function bounded(value: unknown, min: number, max: number, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : fallback;
}
function ready(state: CharacterState): boolean {
  return state === "idle" || state === "explaining" || state === "happy" || state === "gentle" || state === "curious";
}
function semanticCue(source: Source): boolean {
  return source === "turn" || source === "cue" || source === "interval";
}

/**
 * A small local arbiter. It consumes short signals; it never queues commands
 * for later playback, reads message text, or writes VRM bone transforms.
 */
export class StageDirector {
  private enabled = false;
  private reduced = false;
  private elapsed = 0;
  private blendAt = -BLEND_SECONDS;
  private listening = false;
  private speaking = false;
  private quietInput: QuietInput | null = null;
  private compact = 0;
  private previousState: CharacterState = "idle";
  private intent: StageIntent = "neutral";
  private delivery: StageDelivery = "steady";
  private focus: StageFocus = "partner";
  private pending: { readonly at: number; readonly strength: number } | null = null;
  private attention: { readonly x: number; readonly y: number } | null = null;
  private current: Cue | null = null;
  private gazeX = 0;
  private fromGazeX = 0;
  private nextSpeechCue = 0;
  private nextIntervalCue = 0;
  private speechIntervalId: number | null = null;
  private playbackIntervalId: number | null = null;
  private observesIntervals = false;
  private settleUntil = 0;
  private nextTurnCue = 0;
  private nextWave = 0;
  private nextNod = 0;
  private nextIdle = 12;
  private memory: Partial<Record<StageMotionName, number>> = {};
  private mirrored: Partial<Record<StageMotionName, boolean>> = {};
  private readonly output = createStageFrame();
  private readonly from = createStageFrame();
  private readonly target = createStageFrame();
  private readonly presence = new EmbodiedPresence();
  private presenceWeight = 1;
  private fromPresenceWeight = 1;
  private phraseBridgeUntil = 0;
  private presenceGazeX = 0;
  private presenceGazeY = 0;
  private presenceGazeScale = 1;
  private amplitude = 1;
  private frequency = 1;
  private expression = 1;
  private attentiveness = 1;
  private backchannel = 1;

  public setEnabled(enabled: boolean): void {
    if (enabled === this.enabled) return;
    this.enabled = enabled;
    this.cancel();
  }

  public setReducedMotion(reduced: boolean): void {
    if (reduced === this.reduced) return;
    this.reduced = reduced;
    this.cancel();
  }

  public get active(): boolean { return this.enabled && !this.reduced; }
  public get motion(): StageMotionName | null { return this.active ? this.current?.motion ?? null : null; }
  public get attentionFactor(): number { return this.active ? this.attentiveness : 1; }
  public get compositionalGazeX(): number { return this.active ? this.gazeX + this.presenceGazeX : 0; }
  public get compositionalGazeY(): number { return this.active ? this.presenceGazeY : 0; }
  public get ambientGazeScale(): number { return this.active ? this.presenceGazeScale : 1; }

  public setViewAspect(aspect: number): void {
    this.compact = bounded((.94 - aspect) / .38, 0, 1, 0);
  }

  public setPreferences(style: StagePreferences): void {
    this.amplitude = bounded(style.movement, .55, 1.26, 1);
    this.frequency = bounded(style.frequency, 0, 1.3, 1);
    this.expression = bounded(style.expression, .55, 1.25, 1);
    this.attentiveness = bounded(style.attention, .55, 1.2, 1);
    this.backchannel = bounded(style.backchannel, 0, 1.25, 1);
  }

  public setDirection(intent: StageIntent, intensity = .7, cue: StageDeliveryCue = {}): void {
    this.intent = STAGE_INTENTS.includes(intent) ? intent : "neutral";
    this.delivery = this.intent === "serious" ? "subdued"
      : STAGE_DELIVERIES.find((candidate) => candidate === cue.delivery) ?? "steady";
    this.focus = STAGE_FOCUSES.find((candidate) => candidate === cue.focus) ?? "partner";
    this.pending = this.active && !this.quietInput && this.speechIntervalId === null
      && this.frequency >= .15 && this.elapsed >= this.nextTurnCue
      ? { at: this.elapsed, strength: .5 + .5 * bounded(intensity, 0, 1, .7) } : null;
    if (this.intent === "serious" && this.current && this.current.source !== "interval"
      && (!QUIET.has(this.current.motion) || semanticCue(this.current.source) && this.current.delivery !== "subdued")) {
      this.release();
    }
  }

  public setListening(active: boolean): void {
    if (active === this.listening) return;
    this.listening = active;
    if (!this.active) return;
    if (active) this.interruptForListening();
  }

  public setQuietInput(state: QuietInput | null): void {
    if (this.quietInput === state) return;
    this.quietInput = state;
    if (!state) return;
    // Typing belongs to the user. Let silent embellishments yield without
    // touching real speech intervals or the currently shared visual target.
    this.pending = null;
    if (this.current?.source === "idle" || this.current?.source === "turn") this.release();
  }

  public setSpeaking(active: boolean): void {
    if (active === this.speaking) return;
    this.speaking = active;
    if (active) {
      this.settleUntil = 0;
      if (this.current && ["visual", "idle", "preview"].includes(this.current.source)) this.release();
    } else {
      this.observesIntervals = false;
      if (this.current?.source === "cue") this.release();
    }
  }

  public beginSpeechInterval(
    id: number, direction: StagePerformanceDirection | null, durationMs: number, state: CharacterState,
    clock?: StageSpeechClock,
  ): StageMotionName | null {
    if (!this.active || !Number.isSafeInteger(id) || id < 1 || id === this.playbackIntervalId
      || this.listening || state === "listening" || state === "thinking" || state === "error") return null;
    this.observesIntervals = true;
    this.playbackIntervalId = id;
    this.phraseBridgeUntil = 0;
    if (this.current && semanticCue(this.current.source)) this.release();
    this.speechIntervalId = id;
    this.pending = null;
    if (!direction
      || !STAGE_INTENTS.includes(direction.intent) || !Number.isFinite(direction.intensity)
      || direction.intensity < 0 || direction.intensity > MAX_SPEECH_STAGE_INTENSITY
      || (direction.delivery !== undefined && !STAGE_DELIVERIES.includes(direction.delivery))
      || (direction.focus !== undefined && !STAGE_FOCUSES.includes(direction.focus))) return null;
    const seconds = bounded(durationMs / 1000, 0, 12, 0);
    if (this.frequency < .15 || seconds < .28 || direction.intensity === 0 || this.elapsed < this.nextIntervalCue) return null;
    const calm = direction.intent === "serious" || state === "cautious";
    const sharedTarget = !calm && direction.focus === "shared" ? this.attention : null;
    const palette = INTENT_PALETTES[direction.intent].filter(([motion]) => !calm || QUIET.has(motion));
    const motion = sharedTarget ? "focus" : this.pick(palette);
    if (!motion) return null;
    const delivery = calm ? "subdued" : direction.delivery ?? "steady";
    const focus: StageFocus = !calm && direction.focus === "reflective" ? "reflective" : "partner";
    const accent = NATURAL_ACCENTS[motion];
    const speed = fittedCueSpeed(motion, delivery, seconds);
    const phrasing = clock && accent !== undefined
      ? chooseNearbyPhraseAccent(clock.phraseBoundariesMs, accent / speed, seconds) : null;
    const accepted = this.launch(
      motion, "interval", .42 + direction.intensity * .58,
      sharedTarget && sharedTarget.x < 0 ? -1 : 1,
      sharedTarget ? Math.abs(sharedTarget.x) / .35 : 1,
      sharedTarget?.y ?? -.15, calm, { delivery, focus, intervalSeconds: seconds, ...(clock ? { clock, phrasing } : {}) },
    );
    if (!accepted) return null;
    this.nextIntervalCue = this.elapsed + .45 * DELIVERY[delivery].spacing / this.frequency;
    return motion;
  }

  public endSpeechInterval(id: number): void {
    if (this.playbackIntervalId === id) {
      this.playbackIntervalId = null;
      if (!this.listening) this.phraseBridgeUntil = this.elapsed + PHRASE_BRIDGE_SECONDS;
    }
    if (this.speechIntervalId !== id) return;
    this.speechIntervalId = null;
    if (this.current?.source === "interval") this.release();
  }

  public settleSpeech(): void {
    if (this.active && !this.listening) this.settleUntil = this.elapsed + SPEECH_SETTLE_SECONDS;
  }

  public setAttention(target: { readonly x: number; readonly y: number } | null, cueOwnsMotion = false): void {
    const previous = this.attention;
    this.attention = target && Number.isFinite(target.x) && Number.isFinite(target.y)
      ? { x: bounded(target.x, -.35, .35, 0), y: bounded(target.y, -.25, .25, 0) }
      : null;
    if (!this.attention || cueOwnsMotion) {
      if (this.current?.source === "attention") this.release();
      return;
    }
    if (this.active && this.intent !== "serious" && this.previousState !== "cautious" && !this.listening) {
      if (previous && this.current?.source === "attention"
        && Math.hypot(previous.x - this.attention.x, previous.y - this.attention.y) >= .09) this.release();
      this.launch(
        "focus", "attention", Math.min(1.2, this.attentiveness * (this.focus === "shared" ? 1.09 : 1)),
        this.attention.x < 0 ? -1 : 1,
        Math.abs(this.attention.x) / .35, this.attention.y,
      );
    }
  }

  public reactToWave(state: CharacterState, strength = 1): boolean {
    if (!this.active || !ready(state) || this.speaking || this.listening || this.attention
      || this.intent === "serious" || this.elapsed < this.nextWave) return false;
    const accepted = this.launch("wave", "visual", bounded(strength, .65, 1.2, 1));
    if (accepted) this.nextWave = this.elapsed + 5.5;
    return accepted;
  }

  public reactToNod(state: CharacterState, strength = .68): boolean {
    if (!this.active || this.backchannel < .18 || this.speaking || this.attention || this.elapsed < this.nextNod
      || (!ready(state) && state !== "listening" && state !== "cautious")) return false;
    const accepted = this.launch("nod", "visual", bounded(strength, .35, .88, .68) * this.backchannel);
    if (accepted) this.nextNod = this.elapsed + 4.8 / Math.max(.21, this.backchannel);
    return accepted;
  }

  public preview(motion: StageMotionName, state: CharacterState, strength = 1): boolean {
    if (!this.active || this.speaking || this.listening || !ready(state) || !STAGE_MOTIONS.includes(motion)) return false;
    this.pending = null;
    return this.launch(motion, "preview", bounded(strength, .35, 1.15, 1));
  }

  public onTimedCue(gesture: PerformanceGesture, intensity: number, state: CharacterState): void {
    if (!this.active || this.speechIntervalId !== null || gesture === "none" || this.frequency < .15
      || this.elapsed < this.nextSpeechCue || this.listening
      || state === "error" || state === "thinking" || this.attention) return;
    const fallback = CUE_MOTION[gesture];
    const semantic = INTENT_PALETTES[this.intent];
    // An authored phrase may choose a different card from the turn-opening card.
    const palette = semantic.length ? semantic : fallback ? [[fallback, 1] as const] : [];
    const id = this.pick(palette);
    if (!id || (this.intent === "serious" || state === "cautious") && !QUIET.has(id)) return;
    const calm = state === "cautious";
    if (this.launch(id, "cue", .45 + .55 * bounded(intensity, 0, 1, .65), 1, 1, -.15, calm)) {
      this.nextSpeechCue = this.elapsed + 2.1 * this.directionProfile(calm).spacing / this.frequency;
    }
  }

  public finishTurn(): void {
    this.clearTurnDirection();
    this.speechIntervalId = null;
    this.playbackIntervalId = null;
    this.phraseBridgeUntil = 0;
    this.settleUntil = 0;
    if (this.current && semanticCue(this.current.source)) this.release();
  }

  public cancel(): void {
    this.release();
    this.clearTurnDirection();
    this.attention = null;
    this.listening = false;
    this.speaking = false;
    this.quietInput = null;
    this.speechIntervalId = null;
    this.playbackIntervalId = null;
    this.observesIntervals = false;
    this.phraseBridgeUntil = 0;
    this.settleUntil = 0;
    this.presence.reset();
    this.presenceGazeX = 0;
    this.presenceGazeY = 0;
    this.presenceGazeScale = 1;
    this.nextIdle = this.elapsed + 12;
  }

  public update(delta: number, state: CharacterState): Readonly<StageFrame> | null {
    const dt = bounded(delta, 0, .25, 0);
    this.elapsed += dt;
    if (!this.active) return null;
    if (state !== this.previousState) {
      this.previousState = state;
      if (state === "error") this.cancel();
      else {
        if (state === "thinking") {
          this.clearTurnDirection();
          this.speechIntervalId = null;
          this.playbackIntervalId = null;
          this.phraseBridgeUntil = 0;
          this.settleUntil = 0;
          this.release();
        } else if (state === "listening" && !this.listening) {
          this.interruptForListening();
        } else if (this.current?.source === "state") this.release();
        if (state === "confused") this.launch("puzzle", "state", .86);
      }
    }
    const elapsed = this.elapsed;
    if (this.current) {
      const progress = this.cueProgress(this.current);
      if (this.motionTime(this.current, progress) >= stageDuration(this.current.motion)
        || progress >= (this.current.intervalSeconds ?? Infinity)) this.release();
    }
    if (state === "cautious" && this.current
      && (!QUIET.has(this.current.motion) || semanticCue(this.current.source) && this.current.delivery !== "subdued")) {
      this.release();
    }
    if (this.pending && elapsed - this.pending.at > 2.4) this.pending = null;
    if (this.pending && this.speechIntervalId === null && !this.listening
      && state !== "thinking" && state !== "error" && !this.current) {
      const pending = this.pending;
      this.pending = null;
      const motion = this.pick(INTENT_PALETTES[this.intent]);
      const calm = state === "cautious";
      if (motion && (!calm || QUIET.has(motion)) && this.launch(motion, "turn", pending.strength, 1, 1, -.15, calm)) {
        this.nextTurnCue = elapsed + 1.45 * this.directionProfile(calm).spacing / Math.max(.15, this.frequency);
      }
    }
    if (state !== "idle" || this.speaking || this.listening || this.attention || this.quietInput) this.nextIdle = elapsed + 12;
    if (state === "idle" && !this.current && !this.attention && !this.listening && !this.speaking && !this.quietInput
      && this.frequency >= .22 && elapsed > this.nextIdle) {
      this.launch(this.pick(IDLE_PALETTE) ?? "idleShift", "idle", .66);
      this.nextIdle = elapsed + 13 / this.frequency;
    }
    const restrained = state === "cautious" || this.delivery === "subdued";
    return this.compose(this.presence.update(dt, this.presencePhase(state), {
      intensity: Math.min(1.15, this.amplitude), partnerVisible: !this.attention,
      allowGlance: this.frequency >= .15 && this.attentiveness >= .63 && !restrained,
      restrained,
      followPhrase: !this.current && this.intent !== "serious" && !restrained,
    }));
  }

  private pick(palette: readonly Rank[]): StageMotionName | null {
    let choice: StageMotionName | null = null;
    let best = -Infinity;
    for (const [motion, utility] of palette) {
      const age = this.elapsed - (this.memory[motion] ?? -60);
      const score = utility - (age < 6 ? .32 * (1 - age / 6) : 0);
      if (score > best) { choice = motion; best = score; }
    }
    return choice;
  }

  private launch(
    motion: StageMotionName, source: Source, strength: number, direction: -1 | 1 = 1,
    focusAmount = 1, attentionY = -.15, calm = false,
    interval?: Pick<Cue, "delivery" | "focus" | "intervalSeconds" | "clock" | "phrasing">,
  ): boolean {
    if (this.current && (this.current.motion === motion || PRIORITY[source] <= PRIORITY[this.current.source])) return false;
    this.beginBlend();
    const semantic = semanticCue(source);
    const mayMirror = MIRRORABLE.has(motion) && (semantic || source === "idle");
    const mirror = mayMirror && this.mirrored[motion] === true;
    this.current = {
      motion, source, at: this.elapsed, strength, direction, focusAmount, attentionY,
      delivery: semantic ? calm ? "subdued" : this.delivery : "steady",
      focus: semantic && !calm && this.intent !== "serious" && this.focus === "reflective" ? "reflective" : "partner",
      mirror,
      ...interval,
    };
    this.memory[motion] = this.elapsed;
    if (mayMirror) this.mirrored[motion] = !mirror;
    this.nextIdle = Math.max(this.nextIdle, this.elapsed + 12);
    return true;
  }

  private release(): void {
    if (!this.current) return;
    this.beginBlend();
    this.current = null;
  }

  private interruptForListening(): void {
    this.speechIntervalId = null;
    this.playbackIntervalId = null;
    this.phraseBridgeUntil = 0;
    this.settleUntil = 0;
    this.pending = null;
    this.release();
  }

  private beginBlend(): void {
    Object.assign(this.from, this.output);
    this.fromGazeX = this.gazeX;
    this.fromPresenceWeight = this.presenceWeight;
    this.blendAt = this.elapsed;
  }

  private clearTurnDirection(): void {
    this.intent = "neutral";
    this.delivery = "steady";
    this.focus = "partner";
    this.pending = null;
  }

  private directionProfile(calm: boolean): DeliveryProfile {
    return DELIVERY[calm ? "subdued" : this.delivery];
  }

  private cueProgress(cue: Cue): number {
    const wall = Math.max(0, this.elapsed - cue.at);
    return cue.clock ? bounded(cue.clock.nowMs() / 1000, 0, cue.intervalSeconds ?? 12, wall) : wall;
  }

  private motionTime(cue: Cue, progress: number): number {
    let time = progress;
    if (cue.phrasing && progress < cue.phrasing.speechAt * 2) {
      const { speechAt, poseAt } = cue.phrasing;
      time += (poseAt - speechAt) * Math.sin(Math.PI * progress / (2 * speechAt));
    }
    return time * fittedCueSpeed(cue.motion, cue.delivery, cue.intervalSeconds);
  }

  private presencePhase(state: CharacterState): PresencePhase {
    if (state === "error") return "neutral";
    if (this.listening || state === "listening") return "listening";
    const playing = this.observesIntervals ? this.playbackIntervalId !== null : this.speaking;
    if (playing) return "speaking";
    // Push-to-talk reports the legacy "thinking" state during decoding; the
    // explicit input stage means we are still waiting for the user's words.
    if (this.quietInput === "recognizing") return "recognizing";
    if (state === "thinking" && !this.speaking) return "thinking";
    if (this.elapsed < this.settleUntil) return "settling";
    if (this.elapsed < this.phraseBridgeUntil) return "between-phrases";
    return this.quietInput ?? "neutral";
  }

  private compose(presence: PresenceFrame): Readonly<StageFrame> {
    const { current, from, output, target } = this;
    const style = DELIVERY[current?.delivery ?? "steady"];
    if (current) {
      const progress = this.cueProgress(current);
      const time = this.motionTime(current, progress);
      sampleStageMotion(current.motion, time, {
        amplitude: Math.min(1.26, current.strength * this.amplitude * style.amplitude),
        compact: this.compact, direction: current.direction,
        focusAmount: current.focusAmount, attentionY: current.attentionY,
        mirror: current.mirror ?? false,
      }, target);
      // Partially unfolding a large authored elbow angle points the arm out of
      // frame. Quiet delivery keeps the expressive arm layer close to rest.
      const armWeight = current.source === "interval" && current.motion === "reassure"
        ? Math.min(style.armWeight, .27) : style.armWeight;
      if (armWeight !== 1) {
        for (const channel of ARM_CHANNELS) target[channel] *= armWeight;
      }
      if (current.focus === "reflective") {
        const phase = bounded(time / stageDuration(current.motion), 0, 1, 0);
        const glance = Math.sin(Math.PI * phase) ** 2;
        target.headYaw = bounded(target.headYaw - .065 * glance * this.attentiveness, -.36, .36, 0);
        target.headPitch += .019 * glance;
      }
      if (current.intervalSeconds !== undefined) {
        const end = bounded((current.intervalSeconds - progress) / BLEND_SECONDS, 0, 1, 0);
        const fade = end * end * (3 - 2 * end);
        for (const channel of STAGE_CHANNELS) target[channel] *= fade;
        target.cueWeight *= fade;
      }
    } else clearStageFrame(target);
    target.expressionGain = bounded(this.expression * style.face, .48, 1.25, 1);
    const x = bounded((this.elapsed - this.blendAt) / BLEND_SECONDS, 0, 1, 1);
    const mix = x * x * (3 - 2 * x);
    const gazeWeight = current?.focus === "reflective" ? .63
      : current?.motion === "aside" || current?.motion === "ponder" ? .44 : 0;
    this.gazeX = this.fromGazeX + (target.headYaw * gazeWeight - this.fromGazeX) * mix;
    for (const channel of STAGE_CHANNELS) output[channel] = from[channel] + (target[channel] - from[channel]) * mix;
    // Add presence after cross-fading authored channels. Snapshot only the
    // authored frame so a posture isn't accidentally counted twice.
    const amount = this.fromPresenceWeight + ((current ? .32 : 1) - this.fromPresenceWeight) * mix;
    this.presenceWeight = amount;
    this.presenceGazeX = presence.gazeX * amount;
    this.presenceGazeY = presence.gazeY * amount;
    this.presenceGazeScale = this.attention ? 1 : presence.ambientWeight;
    output.expressionGain = from.expressionGain + (target.expressionGain - from.expressionGain) * mix;
    if (from.cueFace === target.cueFace) {
      output.cueFace = target.cueFace;
      output.cueWeight = from.cueWeight + (target.cueWeight - from.cueWeight) * mix;
    } else if (!from.cueFace || !target.cueFace) {
      output.cueFace = target.cueFace ?? from.cueFace;
      output.cueWeight = target.cueFace ? target.cueWeight * mix : from.cueWeight * (1 - mix);
    } else {
      // Pass through the conversational expression instead of jumping
      // between two unrelated partial expressions at the midpoint.
      const half = mix < .5 ? 1 - mix * 2 : mix * 2 - 1;
      const weight = half * half * (3 - 2 * half);
      output.cueFace = mix < .5 ? from.cueFace : target.cueFace;
      output.cueWeight = (mix < .5 ? from.cueWeight : target.cueWeight) * weight;
    }
    if (output.cueWeight === 0) output.cueFace = null;
    return this.composePresence(output, presence, amount);
  }

  private readonly presentFrame = createStageFrame();

  private composePresence(output: Readonly<StageFrame>, presence: PresenceFrame, amount: number): Readonly<StageFrame> {
    const frame = Object.assign(this.presentFrame, output);
    frame.chestPitch += presence.chestPitch * amount;
    frame.headPitch += presence.headPitch * amount;
    frame.headRoll += presence.headRoll * amount;
    frame.headYaw += presence.headYaw * amount;
    return frame;
  }
}

function fittedCueSpeed(motion: StageMotionName, delivery: StageDelivery, length?: number): number {
  const speed = DELIVERY[delivery].speed;
  return length === undefined ? speed : Math.max(speed, Math.min(1.27, stageDuration(motion) / length));
}

function chooseNearbyPhraseAccent(boundaries: readonly number[], poseAt: number, duration: number): PhraseAccent | null {
  let best: PhraseAccent | null = null;
  for (const ms of boundaries) {
    const speechAt = ms / 1000;
    if (!Number.isFinite(ms) || speechAt < .27 || speechAt >= duration - .23 || Math.abs(speechAt - poseAt) > .145) continue;
    if (!best || Math.abs(speechAt - poseAt) < Math.abs(best.speechAt - poseAt)) best = { speechAt, poseAt };
  }
  return best;
}
