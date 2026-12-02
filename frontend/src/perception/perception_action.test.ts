import { describe, expect, it } from "vitest";
import type { AdaptivePolicy } from "../dialogue/AdaptiveStage";
import { evaluatePerceptionActions, sealPerceptionEvent, type PerceptionEvent, type PerceptionSnapshot } from "./PerceptionAction";

const identity = { epoch: 3, scene: "casual", sourceGeneration: 2, atMs: 1100, expiresAtMs: 1600 } as const;
const wave = { ...identity, id: "gesture-1", source: "camera", sourceId: "cam-2", kind: "wave", confidence: 0.9 } as const;
const nod = { ...wave, id: "gesture-2", kind: "nod" } as const;
const glance = { ...identity, id: "glance-1", source: "shared", sourceId: "study-image", kind: "glance" } as const;
const show = { ...identity, id: "initiative-1", source: "initiative", sourceId: "local-offer", kind: "show" } as const;
const speak = { ...show, id: "initiative-2", kind: "speak" } as const;
const base: PerceptionSnapshot = {
  epoch: 3, scene: "casual", nowMs: 1200, mode: "dialogue", visible: true, focused: true,
  modalOpen: false, quiet: false, composing: false, microphoneBusy: false, thinking: false, foregroundSpeech: false,
  expressive: true, sharedActive: false, initiativeEnabled: true, initiativeVoiceEnabled: true, voiceAvailable: true, owner: null,
  authorities: {
    camera: { id: "cam-2", generation: 2, allowed: true },
    shared: { id: "study-image", generation: 2, allowed: true },
    initiative: { id: "local-offer", generation: 2, allowed: true },
  },
};

const restrainedPolicy: AdaptivePolicy = {
  wave: "normal", motion: "less", frequency: "normal", expression: "normal", backchannel: "less", gaze: "less", detail: "normal",
  scene: "casual", sources: { motion: "approved", backchannel: "current", gaze: "approved" },
};

describe("shadow Perception–Action admission", () => {
  it("seals a copy of only the typed values, never a frame or a camera-origin speech request", () => {
    const raw = { ...wave, confidence: 0.91, pixels: "should not flow", text: "not an instruction" };
    const event = sealPerceptionEvent(raw);
    raw.confidence = 0;
    expect(event).toEqual({ ...wave, confidence: 0.91 });
    expect(Object.isFrozen(event)).toBe(true);
    expect(sealPerceptionEvent({ ...wave, kind: "speak" })).toBeNull();
    expect(sealPerceptionEvent({ ...glance, turnId: "free form content" })).toBeNull();
    expect(sealPerceptionEvent({ ...wave, expiresAtMs: wave.atMs + 701 })).toBeNull();
    expect(sealPerceptionEvent({ ...speak, expiresAtMs: speak.atMs + 35_001 })).toBeNull();
    expect(sealPerceptionEvent({ ...wave, confidence: Number.NaN })).toBeNull();
    expect(evaluatePerceptionActions([{ ...wave, kind: "show" }], base)).toEqual({
      disposition: "wait", reason: "no_candidate", trace: [], invalidCount: 1,
    });
  });

  it.each([
    [{ ...wave, epoch: 2 }, {}, "wrong_epoch"],
    [{ ...wave, scene: "learning" }, {}, "wrong_scene"],
    [{ ...wave, sourceId: "old-camera" }, {}, "source_mismatch"],
    [{ ...wave, sourceGeneration: 1 }, {}, "source_mismatch"],
    [wave, { authorities: { camera: { id: "cam-2", generation: 2, allowed: false } } }, "source_disabled"],
    [wave, { nowMs: 1099 }, "not_yet"],
    [wave, { nowMs: 1600 }, "expired"],
    [{ ...wave, confidence: 0.67 }, {}, "weak_observation"],
    [wave, { mode: "experience" }, "dialogue_mode"],
    [wave, { visible: false }, "background"],
    [wave, { focused: false }, "background"],
    [wave, { modalOpen: true }, "modal"],
    [wave, { quiet: true }, "quiet"],
    [wave, { composing: true }, "composing"],
    [wave, { microphoneBusy: true }, "microphone"],
    [wave, { thinking: true }, "thinking"],
    [wave, { foregroundSpeech: true }, "speech"],
  ] as const)("waits under a stale event or gate (%#)", (event, patch, reason) => {
    const result = evaluatePerceptionActions([event], { ...base, ...patch });
    expect(result).toMatchObject({ disposition: "wait", trace: [{ id: wave.id, reason }] });
  });

  it("selects one action deterministically even if independent input channels interleave", () => {
    const shared = { ...base, sharedActive: true };
    const result = evaluatePerceptionActions([wave, glance, nod, speak, show], shared);
    expect(result).toEqual(evaluatePerceptionActions([show, speak, nod, glance, wave], shared));
    expect(result).toMatchObject({ disposition: "start", action: { event: glance }, trace: [
      { id: glance.id, reason: "selected" }, { id: nod.id, reason: "lower_priority" }, { id: wave.id, reason: "lower_priority" },
      { id: show.id, reason: "share_active" }, { id: speak.id, reason: "share_active" },
    ] });
    expect(evaluatePerceptionActions([speak, show], base)).toMatchObject({ disposition: "start", action: { event: show } });
    expect(evaluatePerceptionActions([show, speak], { ...base, initiativeVoiceEnabled: false }).trace).toEqual([
      { id: show.id, source: show.source, kind: show.kind, reason: "selected" },
      { id: speak.id, source: speak.source, kind: speak.kind, reason: "voice_off" },
    ]);
  });

  it("attaches a verified glance to its owning visual dialogue without creating a second owner", () => {
    const turn = { ...glance, turnId: "dialogue-9" };
    const owner = { kind: "dialogue", epoch: 3, scene: "casual", turnId: "dialogue-9" } as const;
    const busy = { ...base, sharedActive: true, owner, foregroundSpeech: true };
    expect(evaluatePerceptionActions([wave, turn], busy)).toMatchObject({ disposition: "attach_to_dialogue", turnId: owner.turnId });
    expect(evaluatePerceptionActions([turn], { ...busy, foregroundSpeech: false, owner: null })).toMatchObject({
      disposition: "wait", trace: [{ reason: "wrong_turn" }],
    });
    expect(evaluatePerceptionActions([turn], { ...busy, authorities: { ...base.authorities, shared: {
      id: "different-image", generation: 3, allowed: true,
    } } })).toMatchObject({ disposition: "wait", trace: [{ reason: "source_mismatch" }] });
    expect(evaluatePerceptionActions([turn], { ...busy, modalOpen: true })).toMatchObject({ disposition: "wait", trace: [{ reason: "modal" }] });
  });

  it("honors only an exact approved/current scene and never borrows a preference from another scope", () => {
    const scoped = { ...base, policy: { epoch: 3, value: restrainedPolicy } };
    const result = evaluatePerceptionActions([wave, nod, speak], scoped);
    expect(result).toMatchObject({ disposition: "start", action: { event: nod, style: "subtle" }, trace: [
      { reason: "selected" }, { reason: "motion_restraint" }, { reason: "social_restraint" },
    ] });
    expect(evaluatePerceptionActions([glance], { ...scoped, sharedActive: true })).toMatchObject({
      disposition: "start", action: { event: glance, style: "subtle" },
    });
    for (const policy of [
      { epoch: 2, value: restrainedPolicy },
      { epoch: 3, value: { ...restrainedPolicy, scene: "consultation" } as const },
      { epoch: 3, value: { ...restrainedPolicy, sources: { motion: "conflict", backchannel: "default" } } as const },
    ]) {
      expect(evaluatePerceptionActions([wave], { ...base, policy })).toMatchObject({ disposition: "start", action: { style: "standard" } });
    }
  });

  it("waits for a valid incumbent but interrupts only that owner on state changes after preparation", () => {
    expect(evaluatePerceptionActions([speak], base)).toMatchObject({ disposition: "start", action: { event: speak } });
    const incumbent = { kind: "effect", phase: "preparing", event: speak, untilMs: 1750 } as const;
    expect(evaluatePerceptionActions([wave], { ...base, owner: incumbent })).toMatchObject({ disposition: "wait", reason: "active_owner" });
    expect(evaluatePerceptionActions([wave], { ...base, owner: incumbent, composing: true })).toEqual({
      disposition: "interrupt", eventId: speak.id, reason: "composing", trace: [], invalidCount: 0,
    });
    expect(evaluatePerceptionActions([wave], { ...base, owner: incumbent, nowMs: 1601 })).toMatchObject({
      disposition: "interrupt", reason: "expired",
    });
    const running = { ...incumbent, phase: "running" } as const;
    expect(evaluatePerceptionActions([], { ...base, owner: running, nowMs: 1601 })).toMatchObject({ disposition: "wait" });
    expect(evaluatePerceptionActions([], { ...base, owner: running, nowMs: 1750 })).toMatchObject({ disposition: "interrupt", reason: "lease_ended" });
    expect(evaluatePerceptionActions([], { ...base, owner: running, sharedActive: true })).toMatchObject({ disposition: "interrupt", reason: "share_active" });
  });

  it("prevents replay and denies an oversized input rather than silently dropping late observations", () => {
    expect(evaluatePerceptionActions([wave, { ...nod, id: wave.id }], base)).toMatchObject({
      disposition: "wait", trace: [{ reason: "duplicate" }, { reason: "duplicate" }],
    });
    expect(evaluatePerceptionActions([nod], { ...base, consumedIds: new Set([nod.id]) })).toMatchObject({
      disposition: "wait", trace: [{ reason: "consumed" }],
    });
    expect(evaluatePerceptionActions(Array.from({ length: 17 }, () => wave), base)).toMatchObject({ disposition: "wait", reason: "unbounded_batch" });
  });
});

// Comparison models distinct frontend entry guards, not the outcomes after Stage Director/Backend rejection.
function beforeIngress(events: readonly PerceptionEvent[], s: PerceptionSnapshot): number {
  return events.filter((event) => {
    if (s.mode !== "dialogue") return false;
    switch (event.kind) {
      case "wave": case "nod": return !s.thinking && s.expressive && s.nowMs - event.atMs <= 700;
      case "glance": return s.sharedActive && s.authorities.shared?.id === event.sourceId;
      case "show": case "speak":
        return s.visible && !s.thinking && !s.foregroundSpeech && !s.microphoneBusy && !s.quiet && !s.composing
          && s.initiativeEnabled && (event.kind !== "speak" || (s.focused && !s.modalOpen && s.initiativeVoiceEnabled && s.voiceAvailable));
    }
  }).length;
}

it("compares synthetic entry-admission scenarios with the earlier independent guards", () => {
  const scenarios: ReadonlyArray<{
    scenario: string; events: readonly PerceptionEvent[]; patch: Partial<PerceptionSnapshot>; previous: number; shadow: number;
  }> = [
    { scenario: "idle nod", events: [nod], patch: {}, previous: 1, shadow: 1 },
    { scenario: "thinking", events: [nod, show], patch: { thinking: true }, previous: 0, shadow: 0 },
    { scenario: "settings open", events: [wave], patch: { modalOpen: true }, previous: 1, shadow: 0 },
    { scenario: "recording or STT", events: [wave], patch: { microphoneBusy: true }, previous: 1, shadow: 0 },
    { scenario: "quiet hours", events: [wave], patch: { quiet: true }, previous: 1, shadow: 0 },
    { scenario: "camera restarted while pending", events: [wave], patch: {
      authorities: { ...base.authorities, camera: { id: "cam-2", generation: 3, allowed: true } },
    }, previous: 1, shadow: 0 },
    { scenario: "active shared target versus unsolicited offer", events: [glance, nod, show], patch: { sharedActive: true }, previous: 3, shadow: 1 },
  ];
  for (const row of scenarios) {
    const snapshot = { ...base, ...row.patch };
    const result = evaluatePerceptionActions(row.events, snapshot);
    expect(beforeIngress(row.events, snapshot), row.scenario).toBe(row.previous);
    expect(Number(result.disposition === "start" || result.disposition === "attach_to_dialogue"), row.scenario).toBe(row.shadow);
  }
});
