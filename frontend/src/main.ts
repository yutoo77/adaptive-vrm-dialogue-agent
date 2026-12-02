import "./styles.css";
import "./ui/dialogueScene.css";

import { DialogueClient } from "./dialogue/DialogueClient";
import { DialogueController } from "./dialogue/DialogueController";
import { policyWave, stageFactors, type AdaptivePolicy } from "./dialogue/AdaptiveStage";
import { isWaveRequest, resolveEmbodiedPreference } from "./dialogue/EmbodiedPreference";
import { PresentationSpeechOutput } from "./dialogue/PresentationSpeechOutput";
import type {
  DialoguePurpose, DialogueResponse, EmotionalContinuity, PersistentMemoryItem, TurnVisualContext,
} from "./dialogue/types";
import { ExperienceController } from "./experience/ExperienceController";
import { mountCameraPanel, type CameraGestureEvent, type CameraPanel } from "./perception/CameraPanel";
import { evaluatePerceptionActions, sealPerceptionEvent, type PerceptionEvent, type PerceptionSnapshot } from "./perception/PerceptionAction";
import { SharedVisionPanel } from "./perception/SharedVisionPanel";
import { guardSharedFocus } from "./perception/sharedFocus";
import { CoreSpeechCoordinator } from "./speech/CoreSpeechCoordinator";
import { LipSyncController } from "./speech/LipSyncController";
import { SpeechClient } from "./speech/SpeechClient";
import type { SpeechPipelineTiming } from "./speech/pipelineTiming";
import { SpeechController } from "./speech/SpeechController";
import type { SpeechStatus } from "./speech/types";
import { PushToTalkController } from "./transcription/PushToTalkController";
import { TranscriptionClient } from "./transcription/TranscriptionClient";
import type { VoiceInputStatus } from "./transcription/types";
import type { CameraSettings, CharacterState, PerformancePlan } from "./types/character";
import { UIController } from "./ui/UIController";
import { ReflectionPanel } from "./ui/ReflectionPanel";
import { ContinuousReflectionPanel } from "./ui/ContinuousReflectionPanel";
import { BehaviorReflectionPanel } from "./ui/BehaviorReflectionPanel";
import { LivingControls } from "./ui/LivingControls";
import { MemoryConsolidationPanel } from "./ui/MemoryConsolidationPanel";
import { VoiceSettingsPanel } from "./ui/VoiceSettingsPanel";
import { WorkspaceModes, type WorkspaceMode } from "./ui/WorkspaceModes";
import { PerformanceTimelineController } from "./vrm/PerformanceTimelineController";
import { STAGE_MOTIONS, STAGE_MOTION_LABELS } from "./vrm/stagecraftTypes";
import { VRMViewer } from "./vrm/VRMViewer";

const root = document.querySelector<HTMLElement>("#app");
if (!root) throw new Error("Application root was not found.");

const ui = new UIController(root);
const coreSpeech = new CoreSpeechCoordinator();
let viewer: VRMViewer | null = null;
let performanceTimeline: PerformanceTimelineController | null = null;
let voiceSettings: VoiceSettingsPanel | null = null;
let experience: ExperienceController | null = null;
let workspaceModes: WorkspaceModes | null = null;
let sharedVision: SharedVisionPanel | null = null;
let sceneCamera: CameraPanel | null = null;
let reflectionPanel: ReflectionPanel | null = null;
let continuousPanel: ContinuousReflectionPanel | null = null;
let behaviorPanel: BehaviorReflectionPanel | null = null;
let livingControls: LivingControls | null = null;
let memoryConsolidation: MemoryConsolidationPanel | null = null;
type Presentation = Parameters<ContinuousReflectionPanel["recordPresentation"]>[1];
type TurnReceipt = { response: DialogueResponse | null; pending: Presentation[] };
let turnReceipt: TurnReceipt | null = null;
const speechReceipts = new Map<number, { turn: TurnReceipt; segment: number }>();
let reflectionFrame = 0;
let displayEvidenceFrame = 0;
let stageScene: DialoguePurpose = "general";
let turnPolicy: AdaptivePolicy | null = null;
let lastEvent: { name: string; expires: number } | null = null;
let gestureEpoch = 0;
let sceneAttentionTimer: ReturnType<typeof setTimeout> | null = null;
let attentionEvent: PerceptionEvent | null = null;
let visualTurnActive = false;
let visualTurnContext: TurnVisualContext | undefined;
let visualPlaybackContext: TurnVisualContext | undefined;
let visualAttentionInterval: number | null = null;
let expressive = false;
let motionMemoryEnabled = true;
let sharedDecisionAvailable = false;
let adaptiveMotion = false;
let approvedMemories: readonly PersistentMemoryItem[] = [];
let requestedWave: string | null = null;
let waveReadyUntil = 0;
let currentMode: WorkspaceMode = "dialogue";
let dialoguePresentationAllowed = true;
let dialogueBusy = false;
let experienceBusy = false;
let experienceSpeechInitialized = false;
let normalContinuity: EmotionalContinuity | null = null;
let normalPerformance: PerformancePlan | null = null;
let experiencePerformance: PerformancePlan | null = null;
let normalSpeechStatus: SpeechStatus = { state: "checking", message: "音声を確認しています。", action: "none" };
let experienceSpeechStatus: SpeechStatus = normalSpeechStatus;
let voiceInputStatus: VoiceInputStatus = { state: "checking", message: "音声入力を確認しています。", action: "none" };
let composingTimer: ReturnType<typeof setTimeout> | null = null;
let turnActivityTimer: ReturnType<typeof setInterval> | null = null;
let cameraActive = false;
let presenceVersion = 0;
let presenceEffect: Extract<PerceptionSnapshot["owner"], { kind: "effect" }> | null = null;
let presenceTimer: ReturnType<typeof setTimeout> | null = null;

function presenceSnapshot(policy = turnPolicy, simulation = false): PerceptionSnapshot {
  const nowMs = performance.now();
  const options = livingControls?.turnOptions().proactive;
  const quiet = Boolean(livingControls?.temporarilyPaused || (options && livingControls?.isQuiet()));
  return {
    epoch: gestureEpoch, scene: stageScene, nowMs, mode: currentMode, quiet,
    visible: !document.hidden, focused: document.hasFocus(),
    modalOpen: !simulation && document.querySelector("dialog[open]") !== null,
    composing: composingTimer !== null || livingControls?.editing === true,
    microphoneBusy: ["requesting", "recording", "processing"].includes(voiceInputStatus.state),
    thinking: dialogueBusy, foregroundSpeech: previewActive || ["playing", "generating"].includes(normalSpeechStatus.state),
    expressive, sharedActive: sharedVision?.hasSharedStill ?? false,
    initiativeEnabled: options?.enabled === true, initiativeVoiceEnabled: options?.speak === true,
    voiceAvailable: !["checking", "unavailable", "error", "stopped"].includes(normalSpeechStatus.state),
    authorities: {
      camera: { id: "local-camera", generation: gestureEpoch, allowed: cameraActive },
      simulation: { id: "explicit-simulation", generation: gestureEpoch,
        allowed: simulation || presenceEffect?.event.source === "simulation" },
      initiative: { id: "current-offer", generation: gestureEpoch, allowed: options?.enabled === true },
      ...(visualTurnContext?.target_id || visualPlaybackContext?.target_id ? {
        shared: { id: visualTurnContext?.target_id ?? visualPlaybackContext?.target_id ?? "",
          generation: gestureEpoch, allowed: true },
      } : {}),
    },
    ...(policy ? { policy: { epoch: gestureEpoch, value: policy } } : {}),
    owner: presenceEffect ?? (attentionEvent?.source === "shared" && attentionEvent.turnId ? {
      kind: "dialogue", turnId: attentionEvent.turnId, epoch: attentionEvent.epoch, scene: attentionEvent.scene,
    } : null),
  };
}

function presenceCandidate(source: PerceptionEvent["source"], kind: PerceptionEvent["kind"], sourceId: string,
  lifetime: number, atMs = performance.now(), detail: { confidence?: number; turnId?: string } = {},
): PerceptionEvent | null {
  return sealPerceptionEvent({
    id: `local-${++presenceVersion}`, epoch: gestureEpoch, scene: stageScene, source, kind,
    sourceId, sourceGeneration: gestureEpoch, atMs, expiresAtMs: atMs + lifetime, ...detail,
  });
}

function releasePresence(interrupt = false): void {
  const previous = presenceEffect;
  presenceEffect = null;
  if (presenceTimer !== null) clearTimeout(presenceTimer);
  presenceTimer = null;
  if (!interrupt || !previous) return;
  if (previous.event.source === "initiative") {
    initiativeSpeech.discard();
    if (initiativeSpeaking) finishInitiative();
  } else if (previous.phase === "running") viewer?.cancelExpressiveMotion();
}

function claimPresence(event: PerceptionEvent, phase: "preparing" | "running", untilMs: number): void {
  releasePresence();
  presenceEffect = { kind: "effect", event, phase, untilMs };
  presenceTimer = setTimeout(() => {
    releasePresence(event.source === "initiative");
    syncInitiative();
  }, Math.max(0, untilMs - performance.now()));
}

function clearQuietInput(): void {
  if (composingTimer !== null) clearTimeout(composingTimer);
  composingTimer = null;
  viewer?.setQuietInput(null);
  syncInitiative();
}

function noteComposing(event: Event): void {
  if (!event.isTrusted || currentMode !== "dialogue" || dialogueBusy || document.hidden
    || ["requesting", "recording", "processing"].includes(voiceInputStatus.state)) return;
  if (composingTimer !== null) clearTimeout(composingTimer);
  viewer?.setQuietInput("composing");
  composingTimer = setTimeout(clearQuietInput, 1400);
  coreSpeech.noteManual();
  syncInitiative();
}

function syncCoreActivity(): void {
  const active = !document.hidden && (dialogueBusy || experienceBusy ||
    ["requesting", "recording", "processing"].includes(voiceInputStatus.state));
  if (active && turnActivityTimer === null) {
    coreSpeech.noteManual();
    turnActivityTimer = setInterval(() => coreSpeech.noteManual(), 2200);
  } else if (!active && turnActivityTimer !== null) {
    clearInterval(turnActivityTimer);
    turnActivityTimer = null;
  }
}

function publishEvidence(turn: TurnReceipt | null, event: Presentation): void {
  if (!turn) return;
  if (turn.response) continuousPanel?.recordPresentation(turn.response, event);
  else if (turn.pending.length < 32) turn.pending.push(event);
}

function syncInitiative(): void {
  if (!livingControls) return;
  const state = presenceSnapshot();
  if (evaluatePerceptionActions([], state).disposition === "interrupt") releasePresence(true);
  if (attentionEvent && evaluatePerceptionActions([attentionEvent], state).disposition !== "attach_to_dialogue") {
    resetAttention();
  }
  livingControls.setCanShow(canAdmitInitiative("show"), canAdmitInitiative("speak"));
}

function canAdmitInitiative(kind: "show" | "speak"): boolean {
  const state = presenceSnapshot();
  if (state.owner?.kind === "effect" && state.owner.event.source === "initiative") {
    return evaluatePerceptionActions([], state).disposition !== "interrupt";
  }
  const candidate = presenceCandidate("initiative", kind, "current-offer", 500, state.nowMs);
  return evaluatePerceptionActions(candidate ? [candidate] : [], state).disposition === "start";
}

const initiativePageActive = (): boolean => canAdmitInitiative("speak");
let initiativeModalObserver: MutationObserver | null = null;

function resetAttention(): void {
  if (sceneAttentionTimer !== null) clearTimeout(sceneAttentionTimer);
  sceneAttentionTimer = null;
  attentionEvent = null;
  visualAttentionInterval = null;
  sharedVision?.hideAttention();
  viewer?.setSceneAttention(null);
}

function glanceAtImage(context: TurnVisualContext | undefined, intervalId?: number): boolean {
  const id = context?.target_id;
  if (!id || !sharedVision?.isCurrentVisible(context)) return false;
  const turnId = `turn-${gestureEpoch}`;
  const event = presenceCandidate("shared", "glance", id, 1750, performance.now(), { turnId });
  const snapshot = presenceSnapshot();
  const decision = evaluatePerceptionActions(event ? [event] : [], {
    ...snapshot, owner: { kind: "dialogue", turnId, epoch: snapshot.epoch, scene: snapshot.scene },
    authorities: { ...snapshot.authorities, shared: { id, generation: snapshot.epoch, allowed: true } },
  });
  if (decision.disposition !== "attach_to_dialogue" || !event) return false;
  const point = sharedVision?.showAttention(ui.viewport, context);
  if (!point) { resetAttention(); return false; }
  if (sceneAttentionTimer !== null) clearTimeout(sceneAttentionTimer);
  attentionEvent = event;
  visualAttentionInterval = intervalId ?? null;
  viewer?.setSceneAttention(decision.action.style === "subtle" ? { x: point.x * .65, y: point.y * .65 } : point,
    intervalId !== undefined);
  sceneAttentionTimer = setTimeout(() => { resetAttention(); syncInitiative(); }, 1750);
  return true;
}

function clearRequestedWave(): void {
  requestedWave = null;
  waveReadyUntil = 0;
}

function clearReflection(): void {
  if (reflectionFrame) cancelAnimationFrame(reflectionFrame);
  reflectionFrame = 0;
  if (displayEvidenceFrame) cancelAnimationFrame(displayEvidenceFrame);
  displayEvidenceFrame = 0;
  reflectionPanel?.cancelReview();
}

function usesActingPolicy(): boolean {
  return motionMemoryEnabled && Boolean(adaptiveMotion || reflectionPanel?.isEnabled() || continuousPanel?.isEnabled());
}

function updateMotionPreference(): void {
  const note = document.querySelector<HTMLElement>("#motion-preference");
  if (!note) return;
  const preference = resolveEmbodiedPreference(motionMemoryEnabled ? approvedMemories : []);
  note.hidden = !expressive || preference.waveSource === "default";
  note.textContent = preference.waveSource === "conflict" ? "手振りの好みが複数あるので、通常の強さを使います。"
    : preference.waveSource === "approved" ? (preference.waveScale > 1 ? "手振り：少し大きめ" : "手振り：控えめ") : "";
}

function tryRequestedWave(): void {
  if (!requestedWave || !waveReadyUntil || dialogueBusy || currentMode !== "dialogue") return;
  if (performance.now() > waveReadyUntil) { clearRequestedWave(); return; }
  if (["playing", "generating"].includes(normalSpeechStatus.state)) return;
  const { waveScale } = resolveEmbodiedPreference(motionMemoryEnabled ? approvedMemories : [], requestedWave);
  if (viewer?.reactToWave(policyWave(turnPolicy, waveScale))) clearRequestedWave();
}

async function reactToPerception(event: CameraGestureEvent): Promise<void> {
  const simulated = event.source === "simulation";
  const sourceId = simulated ? "explicit-simulation" : "local-camera";
  const candidate = presenceCandidate(event.source, event.kind, sourceId, 700, event.atMs, { confidence: event.confidence });
  if (!candidate || evaluatePerceptionActions([candidate], presenceSnapshot(turnPolicy, simulated)).disposition !== "start") {
    return;
  }
  claimPresence(candidate, "preparing", candidate.expiresAtMs);
  if (!simulated) syncInitiative();
  const scene = stageScene;
  const usesTypedPolicy = usesActingPolicy();
  const policy = usesTypedPolicy ? await reflectionPanel?.freshForCue(scene) : undefined;
  if (presenceEffect?.event !== candidate) return;
  const decision = evaluatePerceptionActions([candidate], { ...presenceSnapshot(policy ?? null, simulated), owner: null });
  if (decision.disposition !== "start") { releasePresence(); syncInitiative(); return; }
  viewer?.setStagePreferences(stageFactors(policy));
  const legacy = resolveEmbodiedPreference(motionMemoryEnabled && !usesTypedPolicy ? approvedMemories : []);
  const accepted = event.kind === "wave" ? viewer?.reactToWave(policyWave(policy, legacy.waveScale))
    : viewer?.reactToNod(decision.action.style === "subtle" ? .42 : undefined);
  if (!accepted) { releasePresence(); syncInitiative(); return; }
  claimPresence(candidate, "running", performance.now() + (event.kind === "wave" ? 2100 : 1300));
  lastEvent = { name: event.source + "-" + event.kind, expires: performance.now() + 8000 };
  if (simulated) sharedVision?.close();
  syncInitiative();
}

const speechClient = new SpeechClient();
const traceConversationTiming = import.meta.env.DEV && new URLSearchParams(location.search).has("phase1-timing");
let previewActive = false;
const lipSync = new LipSyncController({
  onViseme: (viseme, weight) => { if (currentMode === "dialogue") viewer?.setLipSyncViseme(viseme, weight); },
  onReset: () => { if (currentMode === "dialogue") viewer?.resetLipSync(); },
});
const speech = new SpeechController(
  speechClient,
  {
    ...(traceConversationTiming ? { onPipelineTiming: (detail: SpeechPipelineTiming) => {
      window.dispatchEvent(new CustomEvent("adaptive:speech-timing", { detail }));
    } } : {}),
    onStatusChange: (status) => {
      normalSpeechStatus = status;
      syncInitiative();
      if (currentMode === "dialogue") {
        viewer?.setSpeaking(status.state === "playing");
        ui.updateSpeechStatus(status);
        if (!previewActive) voiceSettings?.setSpeechStatus(status);
        tryRequestedWave();
      }
    },
    onPlaybackChange: (event) => { if (currentMode === "dialogue") performanceTimeline?.handlePlayback(event); },
    onStageInterval: (event) => {
      if (event.type === "ended") {
        viewer?.endSpeechStageInterval(event.id);
        if (visualAttentionInterval === event.id) resetAttention();
        const entry = speechReceipts.get(event.id);
        if (entry) publishEvidence(entry.turn, { speech: event.reason, segment: entry.segment });
        speechReceipts.delete(event.id);
        return;
      }
      if (currentMode !== "dialogue" || !dialoguePresentationAllowed) return;
      const context = event.replay ? visualPlaybackContext : visualTurnContext ?? visualPlaybackContext;
      const anchored = event.direction?.focus === "shared" && glanceAtImage(context, event.id);
      if (!anchored) resetAttention();
      const direction = guardSharedFocus(event.direction, anchored);
      const motion = viewer?.beginSpeechStageInterval(event.id, direction, event.durationMs, event.clock);
      if (event.replay || !turnReceipt || event.segmentIndex > 31) return;
      const entry = { turn: turnReceipt, segment: event.segmentIndex };
      speechReceipts.set(event.id, entry);
      publishEvidence(entry.turn, {
        speech: "started", segment: entry.segment,
        ...(event.synthesisRatePercent === undefined ? {} : { rate_percent: event.synthesisRatePercent }),
        ...(event.cadenceWaitMs === undefined ? {} : { cadence_wait_ms: event.cadenceWaitMs }),
      });
      if (motion) requestAnimationFrame(() => {
        if (!document.hidden && speechReceipts.get(event.id) === entry && viewer?.getStageMotion() === motion) {
          publishEvidence(entry.turn, { motions: [motion] });
        }
      });
    },
    onWarning: (message) => { if (currentMode === "dialogue") ui.addWarning(message); },
  },
  lipSync, undefined, undefined, coreSpeech,
);
const experienceLipSync = new LipSyncController({
  onViseme: (viseme, weight) => { if (currentMode === "experience") viewer?.setLipSyncViseme(viseme, weight); },
  onReset: () => { if (currentMode === "experience") viewer?.resetLipSync(); },
});
const experienceSpeech = new SpeechController(speechClient, {
  onStatusChange: (status) => {
    experienceSpeechStatus = status;
    experience?.setSpeechStatus(status);
    if (currentMode === "experience") {
      ui.updateSpeechStatus(status);
      if (!previewActive) voiceSettings?.setSpeechStatus(status);
    }
  },
  onPlaybackChange: (event) => { if (currentMode === "experience") performanceTimeline?.handlePlayback(event); },
  onWarning: (message) => { if (currentMode === "experience") ui.addWarning(message); },
}, experienceLipSync, undefined, undefined, coreSpeech);
let initiativeSpeaking = false;
let initiativePoseActive = false;
function finishInitiative(): void {
  initiativeSpeaking = false;
  if (presenceEffect?.event.source === "initiative") releasePresence();
  viewer?.resetLipSync();
  viewer?.setSpeaking(false);
  if (initiativePoseActive) {
    initiativePoseActive = false;
    if (currentMode === "dialogue" && !dialogueBusy && voiceInputStatus.state !== "recording") {
      viewer?.returnToEmotionalBaseline();
    }
  }
}
const initiativeSpeech = new SpeechController(speechClient, {
  onPlaybackChange: () => {},
  onStatusChange: (status) => {
    if (!initiativeSpeaking) return;
    viewer?.setSpeaking(status.state === "playing");
    if (status.state !== "playing" && status.state !== "generating") {
      finishInitiative();
      syncInitiative();
    }
  },
  onWarning: (message) => ui.addWarning(message),
}, new LipSyncController({
  onViseme: (viseme, weight) => { if (initiativeSpeaking) viewer?.setLipSyncViseme(viseme, weight); },
  onReset: () => { if (initiativeSpeaking) viewer?.resetLipSync(); },
}), undefined, undefined, coreSpeech, "initiative", initiativePageActive);
const dialogueSpeech = new PresentationSpeechOutput(speech, () => currentMode === "dialogue");
const activeSpeech = (): SpeechController => currentMode === "dialogue" ? speech : experienceSpeech;
const voicePreview = new SpeechController(speechClient, {
  onPlaybackChange: () => {},
  onStatusChange: (status) => {
    if (!previewActive) return;
    viewer?.setSpeaking(status.state === "playing");
    voiceSettings?.setPreviewStatus(status);
    if (status.state !== "playing" && status.state !== "generating") previewActive = false;
  },
  onWarning: (message) => ui.addWarning(message),
}, new LipSyncController({
  onViseme: (viseme, weight) => { if (previewActive) viewer?.setLipSyncViseme(viseme, weight); },
  onReset: () => { if (previewActive) viewer?.resetLipSync(); },
}), undefined, undefined, coreSpeech);
function stopVoicePreview(): void {
  if (!previewActive) return;
  voicePreview.stop();
  previewActive = false;
  viewer?.resetLipSync();
  viewer?.setSpeaking(false);
}
root.querySelector("#settings-dialog")?.addEventListener("close", stopVoicePreview);
const syncVoiceSettingsBusy = (): void => voiceSettings?.setDialogueBusy(
  currentMode === "dialogue" ? dialogueBusy : experienceBusy,
);
voiceSettings = new VoiceSettingsPanel(root, speechClient, {
  change: (settings) => {
    speech.setVoiceSettings(settings);
    experienceSpeech.setVoiceSettings(settings);
    initiativeSpeech.setVoiceSettings(settings);
    voicePreview.setVoiceSettings(settings);
  },
  preview: () => {
    livingControls?.clear();
    previewActive = true;
    voicePreview.speak("こんにちは、しずくだよ。この声でお話ししよう。忙しかった分、少し休もうね。");
  },
  stop: stopVoicePreview,
});
const voiceInput = new PushToTalkController(new TranscriptionClient(), {
  onStatusChange: (status) => {
    const wasRecognizing = voiceInputStatus.state === "processing";
    voiceInputStatus = status;
    syncCoreActivity();
    syncInitiative();
    if (currentMode === "dialogue") {
      if (status.state === "processing" || status.state === "recording" || status.state === "requesting" || wasRecognizing) {
        clearQuietInput();
      }
      viewer?.setListening(status.state === "recording");
      if (status.state === "processing" && !document.hidden) viewer?.setQuietInput("recognizing");
    }
    ui.updateVoiceInputStatus(status);
    experience?.setVoiceStatus(status);
    voiceSettings?.setMicrophoneBusy(["requesting", "recording", "processing"].includes(status.state));
  },
  onMicrophonesChange: (options, selectedDeviceId) => ui.updateMicrophoneOptions(options, selectedDeviceId),
  onTranscript: (text) => {
    if (currentMode === "experience") experience?.appendVoiceTranscript(text);
    else ui.appendVoiceTranscript(text);
  },
  onCharacterState: (state) => viewer?.setState(state),
  onBeforeRecording: () => { coreSpeech.noteManual(); stopVoicePreview(); activeSpeech().stop(); },
  onWarning: (message) => ui.addWarning(message),
  onLatency: (latencyMs) => { if (currentMode === "dialogue") ui.updateLatency("transcription", latencyMs); },
});
const dialogue = new DialogueController(
  new DialogueClient(),
  {
    onConnectionChange: (health, errorMessage) => {
      ui.updateDialogueConnection(health, errorMessage);
      sharedVision?.setProvider(health?.provider ?? null);
      sharedDecisionAvailable = health?.persistent_memory_enabled === true;
      sharedVision?.setDecisionAvailable(sharedDecisionAvailable && motionMemoryEnabled);
      experience?.setProvider(health?.provider === "ollama" ? "mock" : health?.provider ?? null);
      livingControls?.setDeepAvailable(health?.deep_model_configured === true);
      livingControls?.setModelAvailable(health?.proactive_model_configured === true);
    },
    onConnectionCheck: (checking) => ui.setDialogueConnectionChecking(checking),
    onRejectedDraft: (message) => ui.restoreRejectedDraft(message),
    onMessage: (role, text) => ui.appendDialogueMessage(role, text),
    onPartialAssistantMessage: (text) => ui.updateStreamingAssistantMessage(text),
    onCompleteAssistantMessage: (text) => ui.completeStreamingAssistantMessage(text),
    onDiscardPartialAssistantMessage: () => ui.discardStreamingAssistantMessage(),
    onBusyChange: (busy) => {
      dialogueBusy = busy;
      syncCoreActivity();
      if (busy) clearQuietInput();
      syncInitiative();
      continuousPanel?.setDialogueBusy(busy);
      behaviorPanel?.setDialogueBusy(busy);
      ui.updateDialogueBusy(busy);
      syncVoiceSettingsBusy();
      if (!busy) {
        visualTurnActive = false;
        visualTurnContext = undefined;
        tryRequestedWave();
      }
    },
    onCharacterState: (state) => {
      if (currentMode !== "dialogue" || !dialoguePresentationAllowed) return;
      if (state === "thinking" || state === "error") performanceTimeline?.clear();
      viewer?.setState(state);
      if (state === "idle") tryRequestedWave();
    },
    onTurnStagePolicy: (policy) => {
      if (currentMode !== "dialogue" || !dialoguePresentationAllowed || !usesActingPolicy()) return;
      turnPolicy = policy;
      viewer?.setStagePreferences(stageFactors(policy));
    },
    onTurnCommitted: (response, userMessage) => {
      if (currentMode !== "dialogue" || !dialoguePresentationAllowed) return;
      sharedVision?.markDecisionCommitted(visualTurnContext, userMessage);
      behaviorPanel?.onTurnCommitted();
      const direction = guardSharedFocus(response.stage_direction ?? null,
        sharedVision?.isCurrentVisible(visualTurnContext) ?? false);
      livingControls?.receive(response.proactive, response.session_id);
      stageScene = direction?.scene ?? turnPolicy?.scene ?? "general";
      turnPolicy = usesActingPolicy() ? direction?.policy ?? turnPolicy : null;
      viewer?.setStagePreferences(stageFactors(turnPolicy));
      if (!(speech.hasStreamingStageCues && viewer?.speechIntervalPerformanceEnabled
        && ["generating", "playing"].includes(normalSpeechStatus.state))) {
        viewer?.setStageDirection(direction?.intent ?? "neutral", direction?.intensity, direction ?? undefined);
        if (direction?.focus === "shared") glanceAtImage(visualTurnContext);
      }
      if (turnReceipt) {
        const turn = turnReceipt;
        turn.response = response;
        for (const event of turn.pending.splice(0)) publishEvidence(turn, event);
        if (displayEvidenceFrame) cancelAnimationFrame(displayEvidenceFrame);
        let remainingFrames = 4;
        const confirmDisplay = (): void => {
          displayEvidenceFrame = 0;
          if (document.hidden || currentMode !== "dialogue" || turnReceipt !== turn || !root.isConnected) return;
          const modal = root.querySelector("dialog[open]");
          const selector = modal?.id === "history-dialog"
            ? "#dialogue-log article.is-assistant:not([aria-hidden='true']) > p"
            : "#current-utterance div:not([aria-hidden='true']) > p";
          const displayed = (!modal || modal.id === "history-dialog")
            && [...root.querySelectorAll<HTMLElement>(selector)].some((text) => {
              const bounds = text.getBoundingClientRect();
              const scrolling = text.closest("#dialogue-log")?.getBoundingClientRect();
              return text.textContent === response.reply && bounds.width > 0 && bounds.height > 0 &&
                bounds.top >= Math.max(0, scrolling?.top ?? 0) &&
                bounds.bottom <= Math.min(window.innerHeight, scrolling?.bottom ?? window.innerHeight) &&
                text.scrollHeight <= text.clientHeight + 1 &&
                getComputedStyle(text).visibility === "visible";
            });
          if (displayed) publishEvidence(turn, { displayed: true });
          else if (--remainingFrames > 0) displayEvidenceFrame = requestAnimationFrame(confirmDisplay);
        };
        displayEvidenceFrame = requestAnimationFrame(confirmDisplay);
      }
      if (!response.reflection_ready && !continuousPanel?.isEnabled()) return;
      if (reflectionFrame) cancelAnimationFrame(reflectionFrame);
      reflectionFrame = requestAnimationFrame(() => {
        reflectionFrame = 0;
        if (currentMode !== "dialogue") return;
        const motion = viewer?.getStageMotion();
        const observed = lastEvent && performance.now() < lastEvent.expires ? lastEvent.name : null;
        const tags = [motion, observed].filter((tag): tag is string => Boolean(tag));
        if (response.reflection_ready) void reflectionPanel?.begin(response, tags);
        continuousPanel?.onCommitted(response, tags);
      });
    },
    onPerformancePlan: (performance) => {
      normalPerformance = performance;
      if (currentMode !== "dialogue" || !dialoguePresentationAllowed) return;
      performanceTimeline?.prepare(performance);
      ui.updatePerformance(performance);
      if (requestedWave) waveReadyUntil = window.performance.now() + 8000;
      visualPlaybackContext = sharedVision?.isCurrent(visualTurnContext) ? visualTurnContext : undefined;
      sharedVision?.markCommitted(visualTurnContext);
    },
    onContinuityChange: (continuity) => {
      normalContinuity = continuity;
      if (currentMode !== "dialogue" || !dialoguePresentationAllowed) return;
      viewer?.setEmotionalContinuity(continuity);
      ui.updateEmotionalContinuity(continuity);
    },
    onError: (message) => {
      clearRequestedWave();
      resetAttention();
      if (turnReceipt?.response === null) {
        turnPolicy = null;
        viewer?.setStagePreferences({});
      }
      ui.showDialogueError(message);
      if (currentMode === "dialogue") ui.addWarning(message);
    },
    onClearError: () => ui.clearDialogueError(),
    onResponseTiming: (stage, latencyMs) => ui.updateLatency(stage, latencyMs),
    onMemoryChange: (turns, maxTurns) => ui.updateDialogueMemory(turns, maxTurns),
    onSummaryChange: (available) => ui.updateDialogueSummary(available),
    onPersistentMemoriesChange: (items) => {
      approvedMemories = items;
      livingControls?.updateMemories(items);
      memoryConsolidation?.updateMemories(items);
      turnPolicy = null;
      viewer?.setStagePreferences({});
      void reflectionPanel?.refreshPolicies();
      ui.updatePersistentMemories(items);
      updateMotionPreference();
    },
    onPersistentMemoryBusyChange: (busy) => {
      ui.updatePersistentMemoryBusy(busy);
      memoryConsolidation?.setBusy(busy);
    },
    onMemoryNotice: (message) => ui.showNotice(message),
    onMemoryCandidate: (candidate) => ui.offerMemoryCandidate(candidate),
    onMemoryCandidateReviewed: (candidate) => ui.completeMemoryCandidateReview(candidate),
    onAIContext: (trace) => ui.updateAIContext(trace),
    onMemoryError: (message) => ui.updateMemoryOperationError(message),
    onCancelled: () => {
      if (currentMode !== "dialogue" || !dialoguePresentationAllowed) return;
      performanceTimeline?.clear();
      resetAttention();
      clearRequestedWave();
      clearReflection();
      livingControls?.clear();
      turnReceipt = null;
      turnPolicy = null;
      viewer?.setStagePreferences({});
      if (visualTurnActive || visualPlaybackContext) speech.discard(true);
      visualPlaybackContext = undefined;
      viewer?.cancelExpressiveMotion();
      ui.updatePerformance(null);
      ui.showNotice("応答を停止しました。会話履歴と長期記憶には保存していません。");
    },
    onConversationReset: () => {
      continuousPanel?.reset();
      behaviorPanel?.reset();
      livingControls?.clear();
      turnReceipt = null;
      speechReceipts.clear();
      normalContinuity = null;
      normalPerformance = null;
      sceneCamera?.stop();
      sharedVision?.clear();
      visualPlaybackContext = undefined;
      clearRequestedWave();
      clearReflection();
      turnPolicy = null;
      stageScene = "general";
      lastEvent = null;
      gestureEpoch += 1;
      viewer?.setStagePreferences({});
      resetAttention();
      viewer?.cancelExpressiveMotion();
      if (currentMode === "dialogue") { performanceTimeline?.clear(); viewer?.resetEmotionalContinuity(); }
      ui.resetDialogueConversation();
      ui.showNotice("新しい会話を始めました。前の会話の記憶は消去されています。");
    },
  },
  dialogueSpeech,
);

experience = new ExperienceController(root.querySelector<HTMLElement>("#experience-workspace")!, {
  onReply: (text, performance) => {
    if (currentMode !== "experience") return;
    experiencePerformance = performance;
    experienceSpeech.speak(text, performance);
    performanceTimeline?.prepare(performance);
    ui.updatePerformance(performance);
  },
  onBusyChange: (busy) => {
    experienceBusy = busy;
    syncCoreActivity();
    syncVoiceSettingsBusy();
    if (busy && currentMode === "experience") { performanceTimeline?.clear(); viewer?.setState("thinking"); }
    if (!busy && currentMode === "experience" && !["generating", "playing"].includes(experienceSpeechStatus.state)) {
      viewer?.returnToEmotionalBaseline();
    }
  },
  onFocus: (target) => {
    if (currentMode !== "experience") return;
    viewer?.setSceneAttention(target === "window" ? { x: -.3, y: .16 }
      : target === "letter" ? { x: -.22, y: -.17 } : target === "box" ? { x: -.3, y: -.08 } : null);
  },
  onStop: () => {
    experienceSpeech.stop();
    if (currentMode === "experience") { performanceTimeline?.clear(); viewer?.returnToEmotionalBaseline(); }
  },
  onToggleSpeech: () => {
    if (currentMode !== "experience") return;
    if (experiencePerformance) performanceTimeline?.prepare(experiencePerformance);
    experienceSpeech.toggle();
  },
  onMicrophoneToggle: () => { if (currentMode === "experience") voiceInput.toggle(); },
});
experience.setVoiceStatus(voiceInputStatus);
experience.setSpeechStatus(experienceSpeechStatus);
workspaceModes = new WorkspaceModes(root, experience.avatarSlot, (mode) => {
  clearQuietInput();
  stopVoicePreview();
  if (["requesting", "recording", "processing"].includes(voiceInputStatus.state)) voiceInput.cancel();
  ui.cancelPendingTranscript();
  if (currentMode === "dialogue") {
    dialoguePresentationAllowed = false;
    dialogueSpeech.suspend();
    dialogue.cancelResponse();
    if (visualTurnActive || visualPlaybackContext) speech.discard(true);
    visualTurnActive = false;
    visualTurnContext = undefined;
    visualPlaybackContext = undefined;
    sceneCamera?.stop();
    sharedVision?.clear();
    sharedVision?.close();
    clearRequestedWave();
    clearReflection();
    turnPolicy = null;
    lastEvent = null;
    gestureEpoch += 1;
    viewer?.setStagePreferences({});
    resetAttention();
    viewer?.cancelExpressiveMotion();
  } else experience?.leave();
  performanceTimeline?.clear();
  viewer?.resetLipSync();
  viewer?.setSceneAttention(null);
  viewer?.resetEmotionalContinuity();
  currentMode = mode;
  syncInitiative();
  viewer?.setCompanionFraming(mode === "experience");
  ui.updatePerformance(null);
  delete root.dataset["continuity"];
  syncVoiceSettingsBusy();
  if (mode === "experience") {
    if (!experienceSpeechInitialized) { experienceSpeechInitialized = true; void experienceSpeech.initialize(); }
    ui.updateSpeechStatus(experienceSpeechStatus);
    voiceSettings?.setSpeechStatus(experienceSpeechStatus);
    experience?.enter();
  } else {
    if (normalContinuity) { viewer?.setEmotionalContinuity(normalContinuity); ui.updateEmotionalContinuity(normalContinuity); }
    viewer?.returnToEmotionalBaseline();
    ui.updateSpeechStatus(normalSpeechStatus);
    voiceSettings?.setSpeechStatus(normalSpeechStatus);
  }
});

function createAvatar(): VRMViewer | null {
  try {
    return new VRMViewer(ui.viewport, {
      onStateChange: (state) => ui.updateState(state),
      onExpressionChange: (expression) => ui.updateExpression(expression),
      onLoadingChange: (loading, progress) => ui.updateLoading(loading, progress),
      onModelLoaded: (diagnostics) => ui.updateModelLoaded(diagnostics),
      onModelMissing: () => ui.updateModelMissing(),
      onNotice: (message) => ui.showNotice(message),
      onWarning: (message) => ui.addWarning(message),
      onError: (message) => { ui.showError(message); viewer?.setState("error"); },
      onFps: (fps) => ui.updateFps(fps),
      onReducedMotionChange: (enabled, mode) => ui.updateReducedMotion(enabled, mode),
      ...(traceConversationTiming ? { onStageFrame: (sample) => {
        if (currentMode !== "dialogue") return;
        window.dispatchEvent(new CustomEvent("adaptive:stage-frame", {
          detail: { ...sample, speaking: normalSpeechStatus.state === "playing" },
        }));
      } } : {}),
    });
  } catch (error: unknown) {
    ui.addWarning(error instanceof Error ? error.message : "3D表示エラー");
    ui.showAvatarFallback();
    return null;
  }
}

try {
  viewer = createAvatar();
  performanceTimeline = new PerformanceTimelineController({
    speechIntervalPerformanceEnabled: () => viewer?.speechIntervalPerformanceEnabled ?? false,
    onSpeechCompleted: () => viewer?.settleSpeechStage(),
    preparePerformance: (performance) => viewer?.preparePerformance(performance),
    playGesture: (gesture, intensity) => viewer?.playPerformanceGesture(gesture, intensity),
    returnToBaseline: () => {
      viewer?.returnToEmotionalBaseline();
      tryRequestedWave();
    },
    reportPhase: (phase, cueIndex, cueTotal) => ui.updatePerformancePhase(phase, cueIndex, cueTotal),
  });
  sharedVision = new SharedVisionPanel(root, (source) => {
    livingControls?.clear();
    syncInitiative();
    if (!source) {
      resetAttention();
      const wasVisualTurn = visualTurnActive;
      visualTurnActive = false;
      visualTurnContext = undefined;
      if (wasVisualTurn) {
        // The backend can already have committed; show its text, but don't replay the old target.
        dialogueSpeech.suspend();
        dialogue.cancelResponse();
      }
      if (wasVisualTurn || visualPlaybackContext) {
        visualPlaybackContext = undefined;
        speech.discard(true);
        performanceTimeline?.clear();
        viewer?.cancelExpressiveMotion();
      }
    }
  }, (draft) => dialogue.saveSharedDecision(draft));
  reflectionPanel = new ReflectionPanel(root, (enabled) => {
    dialogue.setReflectionEnabled(enabled);
    if (!enabled) {
      turnPolicy = null;
      viewer?.setStagePreferences({});
      clearReflection();
    }
  }, () => dialogue.refreshPersistentMemories());
  continuousPanel = new ContinuousReflectionPanel(root, (enabled) => {
    dialogue.setExperienceReflectionEnabled(enabled);
    reflectionPanel?.setPolicyOnlyEnabled(enabled || adaptiveMotion);
    if (enabled) continuousPanel?.trackSession(dialogue.getSessionId());
    turnPolicy = null;
    viewer?.setStagePreferences({});
  }, () => dialogue.refreshPersistentMemories());
  continuousPanel.setMemoryAllowed(motionMemoryEnabled);
  behaviorPanel = new BehaviorReflectionPanel(root, () => dialogue.getSessionId(), () => dialogue.refreshPersistentMemories());
  memoryConsolidation = new MemoryConsolidationPanel(
    root.querySelector<HTMLElement>("#longitudinal-memory")!, () => dialogue.refreshPersistentMemories(),
  );
  livingControls = new LivingControls(root, (value) => {
    const input = root.querySelector<HTMLTextAreaElement>("#dialogue-input");
    if (!input || input.disabled || input.value.trim() || currentMode !== "dialogue" || dialogueBusy) return false;
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
    return true;
  }, {
    canPlay: initiativePageActive,
    onContextChange: syncInitiative,
    play: (text, authorize, intent) => {
      const event = presenceCandidate("initiative", "speak", "current-offer", 35_000);
      if (!event || evaluatePerceptionActions([event], presenceSnapshot()).disposition !== "start") return;
      claimPresence(event, "preparing", event.expiresAtMs);
      initiativeSpeaking = true;
      // Apply a small, bounded reaction only after the browser actually starts playback.
      const performance: PerformancePlan = intent === "check_in"
        ? { emotion: "curious", gesture: "head_tilt", intensity: 0.2, voice_style: "neutral", cues: [] }
        : { emotion: "gentle", gesture: intent === "plan_next_step" ? "small_nod" : "none",
          intensity: 0.18, voice_style: "neutral", cues: [] };
      initiativeSpeech.speak(text, undefined, () => {
        if (presenceEffect?.event !== event || !initiativeSpeaking || !initiativePageActive()) return;
        claimPresence(event, "running", event.expiresAtMs);
        initiativePoseActive = true;
        viewer?.setPerformance(performance);
      }, async (signal) => presenceEffect?.event === event && initiativePageActive()
        && await authorize(signal) && presenceEffect?.event === event && initiativePageActive());
    },
    stop: () => {
      if (!initiativeSpeaking) return;
      initiativeSpeech.discard();
      finishInitiative();
    },
  });
  syncInitiative();
  document.addEventListener("visibilitychange", syncInitiative);
  window.addEventListener("focus", syncInitiative);
  window.addEventListener("blur", syncInitiative);
  initiativeModalObserver = new MutationObserver(syncInitiative);
  for (const dialog of root.querySelectorAll("dialog")) {
    initiativeModalObserver.observe(dialog, { attributes: true, attributeFilter: ["open"] });
  }
  const motionToggle = root.querySelector<HTMLInputElement>("#expressive-motion")!;
  const stageControls = root.querySelector<HTMLElement>("#stagecraft-controls")!;
  const stageVersion = root.querySelector<HTMLSelectElement>("#stagecraft-version")!;
  const stageChoice = root.querySelector<HTMLSelectElement>("#stagecraft-preview-choice")!;
  const stageStatus = root.querySelector<HTMLElement>("#stagecraft-preview-status")!;
  const stagePreview = root.querySelector<HTMLButtonElement>("#stagecraft-preview")!;
  stageChoice.replaceChildren(...STAGE_MOTIONS.map((motion) => new Option(STAGE_MOTION_LABELS[motion], motion)));
  const updateStageVersion = (): void => {
    const modern = stageVersion.value === "stage";
    viewer?.setStagecraftEnabled(modern);
    stageChoice.disabled = !modern;
    stagePreview.disabled = !modern;
    stageStatus.textContent = "";
  };
  updateStageVersion();
  stageVersion.addEventListener("change", updateStageVersion);
  stagePreview.addEventListener("click", () => {
    const motion = STAGE_MOTIONS.find((item) => item === stageChoice.value);
    if (motion && !dialogueBusy && viewer?.previewStageMotion(motion)) sharedVision?.close();
    else stageStatus.textContent = "応答や再生が終わってから試してください。";
  });
  motionToggle.addEventListener("change", () => {
    expressive = motionToggle.checked;
    viewer?.setExpressiveMotion(expressive);
    stageControls.hidden = !expressive;
    updateMotionPreference();
    if (!expressive) clearRequestedWave();
  });
  sceneCamera = mountCameraPanel(root.querySelector<HTMLElement>("#character-camera-panel")!, {
    onGesture: (event) => { void reactToPerception(event); },
    onCapture: (image) => { if (currentMode === "dialogue") void sharedVision?.select(image, "camera"); },
    onStop: () => {
      cameraActive = false;
      if (lastEvent?.name.startsWith("camera-")) lastEvent = null;
      sharedVision?.clearCameraTarget();
      syncInitiative();
    },
    onActiveChange: (active) => {
      cameraActive = active;
      sharedVision?.setCameraActive(active);
      syncInitiative();
    },
  });
  document.addEventListener("visibilitychange", () => {
    syncCoreActivity();
    if (document.hidden) {
      clearQuietInput();
      resetAttention();
      sceneCamera?.stop();
      sharedVision?.cancelDisplayCapture();
      stopVoicePreview();
      speech.stop();
      experienceSpeech.stop();
      coreSpeech.interrupt();
    }
    else void reflectionPanel?.refreshPolicies();
  });

  const composerInput = root.querySelector<HTMLTextAreaElement>("#dialogue-input");
  composerInput?.addEventListener("input", noteComposing);
  composerInput?.addEventListener("blur", () => { if (composingTimer !== null) clearQuietInput(); });

  const speechControls = "#dialogue-submit, #speech-control, #voice-preview, #experience-workspace button, #living-speak";
  root.addEventListener("click", (event) => {
    if (event.isTrusted && event.target instanceof Element && event.target.closest(speechControls)) coreSpeech.prepare();
  }, { capture: true });
  root.addEventListener("keydown", (event) => {
    if (event.isTrusted && event.key === "Enter" && !event.shiftKey && !event.isComposing && event.target instanceof Element &&
        event.target.matches("#dialogue-input, #experience-input")) coreSpeech.prepare();
  }, { capture: true });
  window.addEventListener("pagehide", () => {
    speech.stop();
    experienceSpeech.stop();
    initiativeSpeech.discard();
    voicePreview.stop();
    coreSpeech.interrupt();
  });

  ui.bind({
    reconnectDialogue: () => { void dialogue.initialize(true); },
    loadFile: (file: File) => viewer?.loadFile(file) ?? Promise.resolve(),
    loadDefault: () => viewer?.loadDefaultModel() ?? Promise.resolve(),
    sendMessage: (message: string) => {
      if (currentMode !== "dialogue" || dialogueBusy) return false;
      coreSpeech.noteManual();
      stopVoicePreview();
      gestureEpoch += 1;
      releasePresence(true);
      livingControls?.clear();
      livingControls?.noteUserMessage(message);
      clearQuietInput();
      clearReflection();
      turnPolicy = null;
      viewer?.setStagePreferences({});
      dialoguePresentationAllowed = true;
      resetAttention();
      viewer?.cancelExpressiveMotion();
      clearRequestedWave();
      requestedWave = expressive && isWaveRequest(message) ? message : null;
      const reference = sharedVision?.referenceFor(message);
      const observation = reference?.context;
      visualTurnContext = observation;
      visualTurnActive = observation !== undefined;
      dialogueSpeech.beginTurn();
      continuousPanel?.trackSession(dialogue.getSessionId());
      livingControls?.clear();
      turnReceipt = continuousPanel?.isEnabled() ? { response: null, pending: [] } : null;
      const options = livingControls?.turnOptions();
      const accepted = dialogue.send(message, observation, {
        ...options,
        ...(reference?.unavailable ? { unavailable_visual_reference: true } : {}),
        ...(options?.proactive && sharedVision?.hasSharedStill
          ? { proactive: { ...options.proactive, paused: true } } : {}),
        ...(viewer?.speechIntervalPerformanceEnabled ? { timed_stage_cues: true } : {}),
      });
      if (accepted) {
        sharedVision?.clearDecision();
        visualPlaybackContext = undefined;
        // The composer clears its submitted draft after this callback returns.
        if (observation) queueMicrotask(() => {
          if (visualTurnActive && visualTurnContext === observation) glanceAtImage(observation);
        });
      }
      if (!accepted) {
        turnReceipt = null;
        visualTurnActive = false;
        visualTurnContext = undefined;
        clearRequestedWave();
        resetAttention();
      }
      return accepted;
    },
    cancelResponse: () => {
      const cancelled = dialogue.cancelResponse();
      if (cancelled) {
        clearRequestedWave();
        resetAttention();
        viewer?.cancelExpressiveMotion();
      }
      return cancelled;
    },
    setResponseStyle: (style) => dialogue.setResponseStyle(style),
    setDialogueOptions: (options) => {
      motionMemoryEnabled = options.use_persistent_memory !== false;
      adaptiveMotion = options.adaptive_context === true;
      reflectionPanel?.setPolicyOnlyEnabled(adaptiveMotion || continuousPanel?.isEnabled() === true);
      reflectionPanel?.setMemoryAllowed(motionMemoryEnabled);
      continuousPanel?.setMemoryAllowed(motionMemoryEnabled);
      livingControls?.setMemoryAllowed(motionMemoryEnabled);
      sharedVision?.setDecisionAvailable(sharedDecisionAvailable && motionMemoryEnabled);
      if (!motionMemoryEnabled) {
        turnPolicy = null;
        viewer?.setStagePreferences({});
      }
      updateMotionPreference();
      dialogue.setDialogueOptions(options);
    },
    resetConversation: () => { clearQuietInput(); return dialogue.resetConversation(); },
    addPersistentMemory: (content, options) => dialogue.addPersistentMemory(content, options),
    updatePersistentMemory: (memoryId, content, options) =>
      dialogue.updatePersistentMemory(memoryId, content, options),
    approveMemoryCandidate: (candidate, content, replacementId) =>
      dialogue.approveMemoryCandidate(candidate, content, replacementId),
    deletePersistentMemory: (memoryId: string) => dialogue.deletePersistentMemory(memoryId),
    clearPersistentMemories: () => dialogue.clearPersistentMemories(),
    refreshPersistentMemories: () => dialogue.refreshPersistentMemories(),
    toggleSpeech: () => {
      if (currentMode !== "dialogue") return;
      stopVoicePreview();
      livingControls?.clear();
      if (normalPerformance) performanceTimeline?.prepare(normalPerformance);
      dialogue.toggleSpeech();
    },
    loadVoices: () => { void voiceSettings?.load(); },
    toggleVoiceInput: () => voiceInput.toggle(),
    selectMicrophone: (deviceId: string) => voiceInput.selectMicrophone(deviceId),
    setVoiceAutoStop: (enabled: boolean) => voiceInput.setAutoStop(enabled),
    setState: (state: CharacterState) => viewer?.setState(state),
    previewPerformance: (performance) => {
      activeSpeech().stop();
      performanceTimeline?.clear();
      viewer?.setPerformance(performance);
    },
    setReducedMotionMode: (mode) => viewer?.setReducedMotionMode(mode) ?? mode === "reduced",
    restoreAutomaticPerformance: () => {
      activeSpeech().stop();
      performanceTimeline?.clear();
      viewer?.setReducedMotionMode("system");
      viewer?.returnToEmotionalBaseline();
    },
    setExpression: (name: string | null, weight: number) => viewer?.setManualExpression(name, weight) ?? false,
    setCamera: (settings: CameraSettings) => viewer?.setCameraSettings(settings) ?? settings,
    resetCamera: () => viewer?.resetCamera() ?? {
      distance: 1,
      heightOffset: 0,
      lookAtOffset: 0,
      modelOffset: 0,
      scale: 1,
    },
  });

  // VRM parsing can block the browser main thread. Settle initial connection checks before
  // automatic loading so a slow model cannot make usable text or audio look offline.
  const connection = Promise.allSettled([dialogue.initialize(), speech.initialize()]);
  const modelInitialization = viewer?.loadDefaultModel(connection) ?? connection;
  // Keep microphone discovery out of the first model parse as well.
  void modelInitialization.then(
    () => voiceInput.initialize(),
    () => voiceInput.initialize(),
  );
} catch (error: unknown) {
  const message = error instanceof Error ? error.message : "不明な初期化エラーです。";
  ui.addWarning(message);
  ui.showFatal("3D表示を開始できませんでした。ブラウザのWebGL設定を確認して、ページを再読み込みしてください。");
}

window.addEventListener(
  "beforeunload",
  () => {
    clearQuietInput();
    clearReflection();
    reflectionPanel?.dispose();
    continuousPanel?.dispose();
    behaviorPanel?.dispose();
    livingControls?.dispose();
    initiativeModalObserver?.disconnect();
    initiativeSpeech.dispose();
    voicePreview.dispose();
    memoryConsolidation?.dispose();
    sceneCamera?.dispose();
    sharedVision?.dispose();
    resetAttention();
    dialogue.dispose();
    experience?.dispose();
    experienceSpeech.dispose();
    workspaceModes?.dispose();
    voiceInput.dispose();
    voiceSettings?.dispose();
    performanceTimeline?.dispose();
    viewer?.dispose();
    ui.dispose();
    if (turnActivityTimer !== null) clearInterval(turnActivityTimer);
    coreSpeech.dispose();
  },
  { once: true },
);
