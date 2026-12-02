import type { AdaptationAxis, AdaptivePolicy } from "../dialogue/AdaptiveStage";
import { DIALOGUE_PURPOSES, type DialoguePurpose } from "../dialogue/types";

type EventIdentity = Readonly<{
  id: string; epoch: number; scene: DialoguePurpose;
  sourceId: string; sourceGeneration: number; atMs: number; expiresAtMs: number;
}>;

/** A sealed local event contains no text, images, model instructions or credentials. */
export type PerceptionEvent = EventIdentity & Readonly<
  | { source: "camera" | "simulation"; kind: "wave" | "nod"; confidence: number }
  | { source: "shared"; kind: "glance"; turnId?: string }
  | { source: "initiative"; kind: "show" | "speak" }
>;

type Source = PerceptionEvent["source"];
type SourceAuthority = Readonly<{ id: string; generation: number; allowed: boolean }>;
type DialogueOwner = Readonly<{ kind: "dialogue"; turnId: string; epoch: number; scene: DialoguePurpose }>;
type EffectOwner = Readonly<{ kind: "effect"; event: PerceptionEvent; phase: "preparing" | "running"; untilMs: number }>;

export type PerceptionSnapshot = Readonly<{
  epoch: number; scene: DialoguePurpose; nowMs: number;
  mode: "dialogue" | "experience";
  visible: boolean; focused: boolean; modalOpen: boolean; quiet: boolean;
  composing: boolean; microphoneBusy: boolean; thinking: boolean; foregroundSpeech: boolean;
  expressive: boolean; sharedActive: boolean;
  initiativeEnabled: boolean; initiativeVoiceEnabled: boolean; voiceAvailable: boolean;
  authorities: Readonly<Partial<Record<Source, SourceAuthority>>>;
  policy?: Readonly<{ epoch: number; value: AdaptivePolicy }>;
  owner: DialogueOwner | EffectOwner | null;
  consumedIds?: ReadonlySet<string>;
}>;

type Rejection = "duplicate" | "consumed" | "wrong_epoch" | "wrong_scene" | "source_mismatch" | "source_disabled"
  | "not_yet" | "expired" | "dialogue_mode" | "background" | "modal" | "quiet" | "composing" | "microphone"
  | "thinking" | "speech" | "wrong_turn" | "active_owner" | "expression_off" | "weak_observation" | "motion_restraint"
  | "share_inactive" | "share_active" | "initiative_off" | "voice_off" | "social_restraint";

export type PerceptionAction = Readonly<{
  event: PerceptionEvent;
  style: "standard" | "subtle";
}>;

type Trace = Readonly<{ id: string; source: Source; kind: PerceptionEvent["kind"]; reason: Rejection | "selected" | "lower_priority" }>;
type Audit = Readonly<{ trace: ReadonlyArray<Trace>; invalidCount: number }>;

export type PerceptionDecision = Audit & Readonly<
  | { disposition: "start"; action: PerceptionAction }
  | { disposition: "attach_to_dialogue"; action: PerceptionAction; turnId: string }
  | { disposition: "interrupt"; eventId: string; reason: Rejection | "lease_ended" }
  | { disposition: "wait"; reason: "active_owner" | "no_candidate" | "unbounded_batch" | "invalid_clock" }
>;

const MAX_EVENTS = 16;
const LOCAL_GESTURE_MS = 700;
const SHARED_GLANCE_MS = 1750;
const INITIATIVE_OFFER_MS = 120_000;
const INITIATIVE_SPEECH_MS = 35_000;

const opaqueId = (value: unknown): value is string => typeof value === "string" && /^[A-Za-z0-9_-]{1,80}$/.test(value);
const counter = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
const clockTime = (value: unknown): value is number => typeof value === "number"
  && Number.isFinite(value) && value >= 0 && value <= Number.MAX_SAFE_INTEGER;

export function sealPerceptionEvent(value: unknown): PerceptionEvent | null {
  if (typeof value !== "object" || value === null) return null;
  const e = value as Record<string, unknown>;
  const { id, epoch, scene, sourceId, sourceGeneration, atMs, expiresAtMs, source, kind } = e;
  if (!opaqueId(id) || !counter(epoch) || !DIALOGUE_PURPOSES.includes(scene as DialoguePurpose)
    || !opaqueId(sourceId) || !counter(sourceGeneration) || !clockTime(atMs) || !clockTime(expiresAtMs)
    || expiresAtMs <= atMs) return null;
  const identity = { id, epoch, scene: scene as DialoguePurpose, sourceId, sourceGeneration, atMs, expiresAtMs };
  if ((source === "camera" || source === "simulation") && (kind === "wave" || kind === "nod")) {
    const { confidence } = e;
    if (expiresAtMs <= atMs + LOCAL_GESTURE_MS && typeof confidence === "number"
      && Number.isFinite(confidence) && confidence >= 0 && confidence <= 1) {
      return Object.freeze({ ...identity, source, kind, confidence });
    }
  } else if (source === "shared" && kind === "glance" && expiresAtMs <= atMs + SHARED_GLANCE_MS) {
    const { turnId } = e;
    if (turnId === undefined) return Object.freeze({ ...identity, source, kind });
    if (opaqueId(turnId)) return Object.freeze({ ...identity, source, kind, turnId });
  } else if (source === "initiative" && (kind === "show" || kind === "speak")
    && expiresAtMs <= atMs + (kind === "show" ? INITIATIVE_OFFER_MS : INITIATIVE_SPEECH_MS)) {
    return Object.freeze({ ...identity, source, kind });
  }
  return null;
}

function restrained(snapshot: PerceptionSnapshot, axis: AdaptationAxis): boolean {
  const policy = snapshot.policy;
  if (policy?.epoch !== snapshot.epoch || policy.value.scene !== snapshot.scene) return false;
  const source = policy.value.sources[axis];
  return (source === "approved" || source === "current") && policy.value[axis] === "less";
}

function rejection(event: PerceptionEvent, s: PerceptionSnapshot, freshness: boolean, ownGlance = false): Rejection | null {
  if (event.epoch !== s.epoch) return "wrong_epoch";
  if (event.scene !== s.scene) return "wrong_scene";
  const authority = s.authorities[event.source];
  if (!authority || authority.id !== event.sourceId || authority.generation !== event.sourceGeneration) return "source_mismatch";
  if (!authority.allowed) return "source_disabled";
  if (s.nowMs < event.atMs) return "not_yet";
  if (freshness && s.nowMs >= event.expiresAtMs) return "expired";
  if (s.mode !== "dialogue") return "dialogue_mode";
  if (!s.visible || !s.focused) return "background";
  if (s.modalOpen) return "modal";
  if (s.quiet) return "quiet";
  if (s.composing) return "composing";
  if (s.microphoneBusy) return "microphone";
  if (!ownGlance && s.thinking) return "thinking";
  if (!ownGlance && s.foregroundSpeech) return "speech";

  switch (event.kind) {
    case "wave":
    case "nod":
      if (!s.expressive) return "expression_off";
      if (event.confidence < 0.68) return "weak_observation";
      if (event.kind === "wave" && (restrained(s, "wave") || restrained(s, "motion") || restrained(s, "frequency"))) {
        return "motion_restraint";
      }
      return null;
    case "glance":
      if (!s.sharedActive) return "share_inactive";
      if (event.turnId !== undefined && !ownGlance) return "wrong_turn";
      return null;
    case "show":
    case "speak":
      if (!s.initiativeEnabled) return "initiative_off";
      if (s.sharedActive) return "share_active";
      if (restrained(s, "frequency") || restrained(s, "backchannel")) return "social_restraint";
      if (event.kind === "speak" && (!s.initiativeVoiceEnabled || !s.voiceAvailable)) return "voice_off";
      return null;
  }
}

// Explicit shared attention, then small local acknowledgments, then unsolicited action.
const priorities = { glance: 0, nod: 1, wave: 2, show: 3, speak: 4 } as const;
function compare(a: PerceptionEvent, b: PerceptionEvent): number {
  return priorities[a.kind] - priorities[b.kind] || b.atMs - a.atMs || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
}

/** Pure evaluator. The caller must claim one owner then re-evaluate before an effect.
 * Even a selected `speak` never substitutes for existing server voice authorization. */
export function evaluatePerceptionActions(values: ReadonlyArray<unknown>, s: PerceptionSnapshot): PerceptionDecision {
  const trace: Trace[] = [];
  let invalidCount = 0;
  if (!clockTime(s.nowMs)) return { disposition: "wait", reason: "invalid_clock", trace, invalidCount };
  const owner = s.owner;
  if (owner?.kind === "effect") {
    const reason = !clockTime(owner.untilMs) || s.nowMs >= owner.untilMs
      ? "lease_ended" : rejection(owner.event, s, owner.phase === "preparing");
    // Cleanup is one decision; do not offer a replacement until the owner has released its lane.
    if (reason) return { disposition: "interrupt", eventId: owner.event.id, reason, trace, invalidCount };
  }
  if (values.length > MAX_EVENTS) return { disposition: "wait", reason: "unbounded_batch", trace, invalidCount };

  const events: PerceptionEvent[] = [];
  const counts = new Map<string, number>();
  for (const raw of values) {
    const event = sealPerceptionEvent(raw);
    if (!event) { invalidCount += 1; continue; }
    events.push(event);
    counts.set(event.id, (counts.get(event.id) ?? 0) + 1);
  }
  let selected: { event: PerceptionEvent; ownGlance: boolean } | null = null;
  for (const event of events.sort(compare)) {
    const ownGlance = owner?.kind === "dialogue" && owner.epoch === s.epoch && owner.scene === s.scene
      && event.kind === "glance" && event.turnId === owner.turnId;
    const denied = (counts.get(event.id) ?? 0) > 1 ? "duplicate"
      : s.consumedIds?.has(event.id) ? "consumed"
        : rejection(event, s, true, ownGlance) ?? (owner && !ownGlance ? "active_owner" : null);
    if (denied) trace.push({ id: event.id, source: event.source, kind: event.kind, reason: denied });
    else if (!selected) {
      selected = { event, ownGlance };
      trace.push({ id: event.id, source: event.source, kind: event.kind, reason: "selected" });
    } else trace.push({ id: event.id, source: event.source, kind: event.kind, reason: "lower_priority" });
  }
  if (!selected) return { disposition: "wait", reason: owner ? "active_owner" : "no_candidate", trace, invalidCount };
  const { event, ownGlance } = selected;
  const subtle = (event.kind === "glance" && restrained(s, "gaze"))
    || (event.kind === "nod" && (restrained(s, "motion") || restrained(s, "frequency")));
  const action: PerceptionAction = { event, style: subtle ? "subtle" : "standard" };
  return ownGlance && owner?.kind === "dialogue"
    ? { disposition: "attach_to_dialogue", turnId: owner.turnId, action, trace, invalidCount }
    : { disposition: "start", action, trace, invalidCount };
}
