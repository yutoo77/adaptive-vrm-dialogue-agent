import { bindSettingsPaper } from "./settingsPaper";
import {
  DEFAULT_CAMERA_SETTINGS,
  PERFORMANCE_PREVIEW_INTENSITIES,
  createPerformancePreviewPlan,
  type CameraSettings,
  type CharacterState,
  type ModelDiagnostics,
  type PerformanceEmotion,
  type PerformanceGesture,
  type PerformancePlan,
  type ReducedMotionMode,
} from "../types/character";
import type { PerformanceTimelinePhase } from "../vrm/PerformanceTimelineController";
import type {
  AIContextTrace,
  CharacterProfile,
  DialogueHealth,
  DialogueOptions,
  DialogueRole,
  EmotionalContinuity,
  LearningConsents,
  LearningConsentUpdate,
  MemoryCandidate,
  MemoryWriteOptions,
  PersistentMemoryItem,
  ResponseStyle,
} from "../dialogue/types";
import type { SpeechStatus } from "../speech/types";
import type { MicrophoneOption, VoiceInputStatus } from "../transcription/types";
import { VoiceDraft } from "../transcription/VoiceDraft";
import { getCharacterStatePreset } from "../vrm/CharacterStatePresets";
import { createAppMarkup } from "./createAppMarkup";
import { showMotionPreview } from "./motionPreview";
import { AppliedDialoguePanel } from "./AppliedDialoguePanel";
import { DIALOGUE_STOPS, DialoguePresentation } from "./DialoguePresentation";
import { icon } from "./icons";
import { wireRoomTools } from "./roomTools";
import { MemoryPaper } from "./memoryEntry";
import { renderDeveloperPanel } from "./renderDeveloperPanel";
import { speechStatusSummary } from "./speechStatusPresentation";
import "./settingsRenewal.css";
import "./everydayPolicy.css";

export type LatencyStage = "transcription" | "first-text" | "text-complete" | "speech-start";

export interface UIActions {
  readonly loadFile: (file: File) => Promise<void>;
  readonly loadDefault: () => Promise<void>;
  readonly sendMessage: (message: string) => boolean;
  readonly reconnectDialogue: () => void;
  readonly cancelResponse: () => boolean;
  readonly setResponseStyle: (style: ResponseStyle) => boolean;
  readonly setDialogueOptions: (options: DialogueOptions) => void;
  readonly getLearningConsents: () => Promise<LearningConsents>;
  readonly updateLearningConsent: (change: LearningConsentUpdate) => Promise<LearningConsents>;
  readonly inspectSemanticMemory: () => void;
  readonly inspectSemanticAdaptation: () => void;
  readonly resetConversation: () => boolean;
  readonly addPersistentMemory: (content: string, options?: MemoryWriteOptions) => boolean;
  readonly updatePersistentMemory: (memoryId: string, content: string, options?: MemoryWriteOptions) => boolean;
  readonly approveMemoryCandidate: (candidate: MemoryCandidate, content: string, replacementId?: string) => boolean;
  readonly deletePersistentMemory: (memoryId: string, expectedRevision?: number) => boolean;
  readonly clearPersistentMemories: () => boolean;
  readonly refreshPersistentMemories: () => boolean;
  readonly toggleSpeech: () => void;
  readonly loadVoices: () => void;
  readonly toggleVoiceInput: () => void;
  readonly reconnectVoiceInput: () => void;
  readonly selectMicrophone: (deviceId: string) => void;
  readonly setVoiceAutoStop: (enabled: boolean) => void;
  readonly setState: (state: CharacterState) => void;
  readonly previewPerformance: (performance: PerformancePlan) => void;
  readonly setReducedMotionMode: (mode: ReducedMotionMode) => boolean;
  readonly restoreAutomaticPerformance: () => void;
  readonly setExpression: (name: string | null, weight: number) => boolean;
  readonly setCamera: (settings: CameraSettings) => CameraSettings;
  readonly resetCamera: () => CameraSettings;
}

export class UIController {
  public readonly viewport: HTMLElement;

  private readonly abortController = new AbortController();
  private readonly voiceDraft: VoiceDraft;
  private readonly presentation: DialoguePresentation;
  private readonly appliedDialoguePanel: AppliedDialoguePanel;
  private actions: UIActions | null = null;
  private warnings: string[] = [];
  private currentState: CharacterState = "idle";
  private dialogueChecking = true;
  private dialogueBackendReachable = false;
  private memoryAvailable = false;
  private currentExpression = "なし";
  private fps = 0;
  private modelDiagnostics: ModelDiagnostics | null = null;
  private dialogueReady = false;
  private dialogueBusy = false;
  private dialogueProvider = "未接続";
  private dialogueModel = "—";
  private characterProfileId = "—";
  private characterProfileVersion = "—";
  private dialogueMemoryTurns = 0;
  private dialogueMemoryMaxTurns = 10;
  private dialogueSummaryAvailable = false;
  private emotionalContinuity: EmotionalContinuity | null = null;
  private persistentMemories: readonly PersistentMemoryItem[] = [];
  private persistentMemoryBusy = false;
  private clearMemoryArmed = false;
  private readonly memoryPaper: MemoryPaper;
  private speechState: SpeechStatus["state"] = "checking";
  private speechAction: SpeechStatus["action"] = "none";
  private voiceInputState: VoiceInputStatus["state"] = "checking";
  private voiceInputAction: VoiceInputStatus["action"] = "none";
  private microphoneOptionCount = 1;
  private reducedMotionEnabled = false;
  private reducedMotionMode: ReducedMotionMode = "system";
  private readonly latencyMeasurements: Record<LatencyStage, number | null> = {
    transcription: null,
    "first-text": null,
    "text-complete": null,
    "speech-start": null,
  };

  public constructor(private readonly root: HTMLElement) {
    this.root.innerHTML = createAppMarkup();
    this.viewport = this.required("#character-viewport");
    this.presentation = new DialoguePresentation(this.required("#dialogue-presentation"),
      () => this.actions?.resetConversation() === true);
    this.appliedDialoguePanel = new AppliedDialoguePanel(this.root, {
      setOptions: (options) => this.actions?.setDialogueOptions(options),
      inspectSemanticMemory: () => this.actions?.inspectSemanticMemory(),
      inspectSemanticAdaptation: () => this.actions?.inspectSemanticAdaptation(),
      getLearningConsents: () => this.actions?.getLearningConsents() ?? Promise.reject(new Error("Backend not bound")),
      updateLearningConsent: (change) =>
        this.actions?.updateLearningConsent(change) ?? Promise.reject(new Error("Backend not bound")),
      approve: (candidate, content, replacementId) =>
        this.actions?.approveMemoryCandidate(candidate, content, replacementId) ?? false,
    }, this.abortController.signal);
    this.voiceDraft = new VoiceDraft(this.required("#dialogue-input"), () => this.setWriting(true), this.abortController.signal);
    this.memoryPaper = new MemoryPaper(this.root, {
      add: (content, facet) => this.actions?.addPersistentMemory(content,
        facet === "general" ? undefined : { kind: facet === "detail" ? "episodic" : "semantic", facet }) ?? false,
      update: (item, content, enabled) => this.actions?.updatePersistentMemory(item.id, content, {
        ...(item.revision === undefined ? {} : { expected_revision: item.revision }),
        ...(enabled === undefined ? {} : { enabled }),
      }) ?? false,
      remove: item => this.actions?.deletePersistentMemory(item.id, item.revision) ?? false,
      refresh: () => this.actions?.refreshPersistentMemories() ?? false,
      references: () => this.appliedDialoguePanel.refreshReferences(),
    }, this.abortController.signal);
    this.registerEvents();
    this.updateState("idle");
    this.updateDeveloperPanel();
  }

  public bind(actions: UIActions): void {
    this.actions = actions;
    this.appliedDialoguePanel.publishOptions();
  }

  public refreshLearningConsents(): Promise<void> {
    return this.appliedDialoguePanel.refreshLearningConsents();
  }

  public updateState(state: CharacterState): void {
    this.clearManualExpression();
    this.currentState = state;
    const preset = getCharacterStatePreset(state);
    const stageStatus = this.required("#stage-state");
    const stageMessage = this.required("#stage-message");

    stageStatus.textContent = preset.label;
    stageStatus.title = preset.message;
    stageStatus.dataset["tone"] = preset.tone;
    stageMessage.textContent = preset.message;
    this.root.dataset["state"] = state;

    this.root.querySelectorAll<HTMLButtonElement>("button[data-character-state]").forEach((button) => {
      const selected = button.dataset["characterState"] === state;
      button.classList.toggle("is-active", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    this.updateDeveloperPanel();
  }

  public updateExpression(expression: string): void {
    this.currentExpression = expression;
    this.updateDeveloperPanel();
  }

  public updatePerformance(performance: PerformancePlan | null, source: "automatic" | "preview" = "automatic"): void {
    this.required<HTMLButtonElement>("#performance-preview-reset").disabled = source !== "preview";
    if (performance) this.clearManualExpression();
    const sourceLabel = this.required("#performance-source");
    const emotion = this.required("#performance-emotion");
    const detail = this.required("#performance-detail");
    const container = this.required("#performance-status");
    if (!performance) {
      sourceLabel.textContent = "反応";
      emotion.textContent = "自然";
      detail.textContent = "";
      container.removeAttribute("title");
      container.dataset["emotion"] = "neutral";
      container.hidden = true;
      return;
    }

    container.hidden = false;
    sourceLabel.textContent = source === "preview"
      ? "演技比較"
      : this.emotionalContinuity?.carried_from_previous
        ? "余韻"
        : "反応";

    const emotionLabels: Readonly<Record<PerformancePlan["emotion"], string>> = {
      neutral: "自然",
      happy: "うれしい",
      gentle: "やさしい",
      curious: "興味",
      cautious: "慎重",
      confused: "困惑",
    };
    const gestureLabels: Readonly<Record<PerformancePlan["gesture"], string>> = {
      none: "しぐさなし",
      small_nod: "小さくうなずく",
      head_tilt: "首をかしげる",
      soft_bounce: "軽く弾む",
    };
    const voiceLabels: Readonly<Record<PerformancePlan["voice_style"], string>> = {
      neutral: "通常",
      warm: "温かく",
      bright: "明るく",
      gentle: "穏やかに",
      serious: "落ち着いて",
    };
    const cueLabel = performance.cues.length > 0 ? `・途中${performance.cues.length}回` : "";
    if (source === "preview") {
      emotion.textContent = `${emotionLabels[performance.emotion]} ${Math.round(performance.intensity * 100)}%`;
      detail.textContent = `${gestureLabels[performance.gesture]}・${voiceLabels[performance.voice_style]}${cueLabel}`;
      container.removeAttribute("title");
    } else {
      emotion.textContent = emotionLabels[performance.emotion];
      detail.textContent = performance.gesture === "none" ? "" : gestureLabels[performance.gesture];
      container.title = `${Math.round(performance.intensity * 100)}%・${voiceLabels[performance.voice_style]}${cueLabel}`;
    }
    container.dataset["emotion"] = performance.emotion;
  }

  public updateEmotionalContinuity(continuity: EmotionalContinuity): void {
    this.emotionalContinuity = continuity;
    this.root.dataset["continuity"] = continuity.carried_from_previous ? "carried" : "current";
    this.updateDeveloperPanel();
  }

  public updatePerformancePhase(
    phase: PerformanceTimelinePhase,
    cueIndex?: number,
    cueTotal?: number,
  ): void {
    const labels: Readonly<Record<Exclude<PerformanceTimelinePhase, "cue">, string>> = {
      prepared: "反応",
      speaking: "話している",
      lingering: "余韻",
      idle: this.emotionalContinuity?.carried_from_previous ? "余韻" : "反応",
    };
    this.required("#performance-source").textContent =
      phase === "cue" ? `しぐさ ${cueIndex ?? 1}/${cueTotal ?? 1}` : labels[phase];
  }

  public updateFps(fps: number): void {
    this.fps = fps;
    const node = this.root.querySelector<HTMLElement>("#dev-fps");
    if (node) node.textContent = `${fps} fps`;
  }

  public updateLoading(loading: boolean, progress: number | null): void {
    const overlay = this.required("#loading-overlay");
    const bar = this.required("#loading-progress");
    const text = this.required("#loading-text");
    overlay.hidden = !loading;
    this.required<HTMLButtonElement>("#default-model-button").disabled = loading;
    this.required<HTMLInputElement>("#model-file").disabled = loading;
    this.root.querySelectorAll<HTMLButtonElement>("[data-pick-model]").forEach((button) => {
      button.disabled = loading;
    });

    if (!loading) {
      bar.style.width = "0%";
      return;
    }

    const percent = progress === null ? null : Math.round(progress * 100);
    bar.style.width = percent === null ? "36%" : `${percent}%`;
    bar.classList.toggle("is-indeterminate", percent === null);
    text.textContent = percent === null ? "モデルを読み込んでいます" : `モデルを読み込んでいます ${percent}%`;
  }

  public updateModelLoaded(diagnostics: ModelDiagnostics): void {
    this.modelDiagnostics = diagnostics;
    this.required("#empty-guide").hidden = true;
    const modelBadge = this.required("#model-status");
    modelBadge.textContent = diagnostics.modelName;
    modelBadge.dataset["status"] = "ready";
    this.populateExpressionSelect(diagnostics.expressions);
    this.updateDeveloperPanel();
  }

  public updateModelMissing(): void {
    this.modelDiagnostics = null;
    this.required("#empty-guide").hidden = false;
    const modelBadge = this.required("#model-status");
    modelBadge.textContent = "モデル未設定";
    modelBadge.dataset["status"] = "empty";
    this.populateExpressionSelect([]);
    this.updateDeveloperPanel();
  }

  public showNotice(message: string): void {
    this.showToast(message, "notice");
  }

  public showError(message: string): void {
    this.showToast(message, "error");
  }

  public addWarning(message: string): void {
    const normalized = message.replace(/\s+/g, " ").trim().slice(0, 280);
    if (!normalized || this.warnings.includes(normalized)) return;
    this.warnings = [normalized, ...this.warnings].slice(0, 8);
    this.updateDeveloperPanel();
  }

  public updateReducedMotion(enabled: boolean, mode: ReducedMotionMode = "system"): void {
    this.reducedMotionEnabled = enabled;
    this.reducedMotionMode = mode;
    const select = this.required<HTMLSelectElement>("#performance-motion-mode");
    select.value = mode;
    this.required('#performance-motion-mode [value="system"]').textContent = mode === "system"
      ? (enabled ? "OS設定（控えめ）" : "OS設定（通常）")
      : "OSに合わせる";
    for (const note of this.root.querySelectorAll<HTMLElement>("#settings-character .motion-note")) {
      note.hidden = !enabled;
      note.textContent = enabled ? (mode === "system" ? "OSの設定で動きを抑えています。" : "動きを控えめにしています。") : "";
    }
    this.required("#stagecraft-preview-status").textContent = "";
    this.updateDeveloperPanel();
  }

  private externalNoticeDismissed = false;

  public updateDialogueConnection(health: DialogueHealth | null, errorMessage?: string): void {
    this.appliedDialoguePanel.setSemanticMemoryAvailable(health?.semantic_memory_configured === true);
    this.appliedDialoguePanel.setSemanticAdaptationAvailable(health?.semantic_adaptation_configured === true);
    const badge = this.required("#dialogue-provider");
    const providerNote = this.required("#dialogue-provider-note");
    const note = this.required("#dialogue-privacy");
    this.dialogueReady = health?.status === "ready";
    this.dialogueBackendReachable = health !== null;
    this.memoryAvailable = health?.persistent_memory_enabled === true;
    this.dialogueProvider = health?.provider ?? "未接続";
    this.dialogueModel = health?.model ?? "—";
    this.appliedDialoguePanel.setProvider(health?.provider);
    if (health) {
      this.updatePersistentMemoryCount(health.persistent_memory_count);
      this.updateCharacterProfile(health.character);
    }

    if (!health) {
      badge.textContent = "オフライン";
      badge.dataset["status"] = "error";
      providerNote.textContent = "未接続";
      note.textContent = "対話に接続できません。起動を確認してから再接続してください。";
    } else if (health.status === "configuration_error") {
      badge.textContent = "設定エラー";
      badge.dataset["status"] = "error";
      providerNote.textContent = "接続設定を確認";
      note.textContent = health.message;
    } else if (health.provider === "mock") {
      badge.textContent = "定型応答";
      badge.dataset["status"] = "mock";
      providerNote.textContent = "この対話は端末内";
      note.textContent =
        "この対話は外部に送りません。履歴はこのセッション限りです。手動で残した記憶と、許可した自動記憶は端末に残ります。";
    } else if (health.provider === "ollama") {
      badge.textContent = "ローカルAI";
      badge.dataset["status"] = "mock";
      providerNote.textContent = "この対話は端末内";
      note.textContent = "この対話は端末内で処理します。記憶の外部整理や画像送信は別の許可が必要です。";
    } else {
      badge.textContent = "OpenAI";
      badge.dataset["status"] = "online";
      providerNote.textContent = "会話を外部に送信";
      note.textContent =
        "この対話に必要な発言・会話の抜粋と、利用を許可した関連記憶をOpenAIに送ります。従量課金があります。モデル本体と録音音声は対話APIには送りません。";
    }
    badge.title = health?.provider === "mock" && health.status === "ready"
      ? "定型応答・この対話は端末内"
      : note.textContent;
    const notice = this.required("#room-connection-notice");
    const noticeMessage = this.required("#room-connection-message");
    const acknowledge = this.required<HTMLButtonElement>("#room-connection-ack");
    const external = health?.status === "ready" && health.provider === "openai";
    this.required("#settings-summary-connection").textContent = external ? "OpenAIに送信"
      : this.dialogueReady ? badge.textContent : "接続を確認";
    this.required("[data-purpose=dialogue-provider] small").textContent =
      this.dialogueReady ? external ? "OpenAI" : "端末内" : "接続を確認";
    // Transport errors are already actionable in the composer. Don't announce
    // the same failure again in the corner of the room.
    notice.hidden = !external || this.externalNoticeDismissed;
    noticeMessage.textContent = external ? "会話の応答にOpenAIを使います" : "";
    acknowledge.onclick = () => {
      this.externalNoticeDismissed = true;
      notice.hidden = true;
      this.required<HTMLButtonElement>("#settings-open").focus({ preventScroll: true });
    };

    if (health?.session_memory_enabled) {
      this.updateDialogueMemory(this.dialogueMemoryTurns, health.session_memory_max_turns);
    }

    if (errorMessage) this.showDialogueError(errorMessage);
    else if (health?.status === "configuration_error") this.showDialogueError(health.message);
    else if (this.dialogueReady) this.clearDialogueError();
    this.syncDialogueControls();
    this.updateDeveloperPanel();
  }

  public setDialogueConnectionChecking(checking: boolean): void {
    this.dialogueChecking = checking;
    this.syncDialogueControls();
  }

  public restoreRejectedDraft(message: string): void {
    const input = this.required<HTMLTextAreaElement>("#dialogue-input");
    if (input.value) return;
    this.presentation.restoreRejectedUserLine(message);
    input.value = message;
    this.resizeComposer();
  }

  public appendDialogueMessage(role: DialogueRole, text: string): void {
    this.presentation.append(role, text);
  }

  public appendInitiative(text: string): void {
    this.presentation.appendInitiative(text);
  }

  public updateStreamingAssistantMessage(text: string): void {
    this.presentation.stream(text);
  }

  public completeStreamingAssistantMessage(text: string): void {
    this.presentation.complete(text);
  }

  public discardStreamingAssistantMessage(): void {
    this.presentation.discard();
  }

  public updateDialogueMemory(turns: number, maxTurns: number): void {
    this.dialogueMemoryTurns = Math.max(0, turns);
    this.dialogueMemoryMaxTurns = Math.max(1, maxTurns);
    this.renderDialogueMemoryStatus();
    this.updateDeveloperPanel();
  }

  public updateDialogueSummary(available: boolean): void {
    this.dialogueSummaryAvailable = available;
    this.renderDialogueMemoryStatus();
    this.updateDeveloperPanel();
  }

  public offerMemoryCandidate(candidate: MemoryCandidate): void {
    this.appliedDialoguePanel.setCandidate(candidate);
  }

  public completeMemoryCandidateReview(candidate: MemoryCandidate): void {
    this.appliedDialoguePanel.reviewed(candidate);
  }

  public updateAIContext(trace: AIContextTrace | null): void {
    this.appliedDialoguePanel.setTrace(trace);
  }

  public updateMemoryOperationError(message: string | null): void {
    this.appliedDialoguePanel.setError(message);
    this.memoryPaper.error(message);
    const error = this.required("#policy-operation-error");
    error.textContent = message ?? "";
    error.hidden = !message || this.required("#settings-personalization").hidden;
  }

  public updatePersistentMemories(items: readonly PersistentMemoryItem[]): void {
    if (this.clearMemoryArmed) this.resetMemoryClearButton();
    this.persistentMemories = items;
    this.updatePersistentMemoryCount(items.length);
    this.memoryPaper.update(items);
    this.syncPersistentMemoryControls();
    this.updateDeveloperPanel();
  }

  public updatePersistentMemoryBusy(busy: boolean): void {
    this.persistentMemoryBusy = busy;
    if (!busy) this.memoryPaper.done();
    this.required("#persistent-memory-list").setAttribute("aria-busy", String(busy));
    this.syncPersistentMemoryControls();
  }

  public resetDialogueConversation(): void {
    this.presentation.reset();
    this.appliedDialoguePanel.setCandidate(null);
    this.appliedDialoguePanel.setTrace(null);
    this.required<HTMLTextAreaElement>("#dialogue-input").value = "";
    this.voiceDraft.cancelPending();
    this.resizeComposer();
    this.clearDialogueError();
    this.latencyMeasurements.transcription = null;
    this.latencyMeasurements["first-text"] = null;
    this.latencyMeasurements["text-complete"] = null;
    this.latencyMeasurements["speech-start"] = null;
    (["transcription", "first-text", "text-complete", "speech-start"] as const).forEach((stage) => {
      this.required(`#latency-${stage}`).textContent = "—";
    });
    this.updateDialogueMemory(0, this.dialogueMemoryMaxTurns);
    this.emotionalContinuity = null;
    delete this.root.dataset["continuity"];
    this.updatePerformance(null);
    this.updateDialogueSummary(false);
  }

  public updateDialogueBusy(busy: boolean): void {
    this.dialogueBusy = busy;
    if (busy) {
      (["first-text", "text-complete", "speech-start"] as const).forEach((stage) => {
        this.latencyMeasurements[stage] = null;
        this.required(`#latency-${stage}`).textContent = "—";
      });
    }
    const submit = this.required<HTMLButtonElement>("#dialogue-submit");
    this.presentation.setBusy(busy);
    submit.innerHTML = icon(busy ? "stop" : "send");
    submit.dataset["mode"] = busy ? "cancel" : "send";
    submit.setAttribute("aria-label", busy ? "応答を停止" : "送信");
    this.syncDialogueControls();
    this.syncSpeechControl();
  }

  public updateSpeechStatus(status: SpeechStatus): void {
    this.speechState = status.state;
    this.required("#settings-summary-voice").textContent = status.state === "error" ? "読み上げに失敗"
      : status.state === "unavailable" ? "読み上げ未接続" : "";
    this.speechAction = status.action;
    const container = this.required("#speech-status");
    const message = this.required("#speech-status-message");
    const button = this.required<HTMLButtonElement>("#speech-control");
    container.dataset["speechState"] = status.state;
    if (status.reason) container.dataset["speechReason"] = status.reason;
    else delete container.dataset["speechReason"];
    const ticket = status.message.match(/（Request ID: ([\w-]{1,128})）/u);
    message.textContent = status.state === "available" ? "音声出力は接続済みです。"
      : ticket ? status.message.replace(ticket[0], "").trim() : status.message;
    if (status.state === "error" || status.state === "unavailable" || status.reason) {
      this.required<HTMLDetailsElement>("#voice-connection").open = true;
    }
    this.required("#voice-error-diagnostics").hidden = !ticket;
    this.required("#voice-error-id").textContent = ticket?.[1] ?? "";
    this.required("#speech-status-summary").textContent = speechStatusSummary(status);
    // The action beside the spoken line already describes ordinary playback.
    // Only an intervention belongs in the room; connection diagnostics remain in Settings.
    container.hidden = status.state !== "error" && !status.reason;
    button.hidden = status.action === "none";
    button.dataset["action"] = status.action;
    button.innerHTML = icon(status.action === "stop" ? "stop" : "audio");
    button.setAttribute(
      "aria-label",
      status.action === "stop"
        ? "現在の音声処理を停止"
        : status.action === "replay"
          ? "直前の音声をもう一度再生"
          : "音声操作は現在利用できません",
    );
    button.removeAttribute("title");
    this.syncSpeechControl();
    this.updateDeveloperPanel();
  }

  public updateVoiceInputStatus(status: VoiceInputStatus): void {
    this.voiceInputState = status.state;
    this.voiceInputAction = status.action;
    const container = this.required("#voice-input-status");
    const message = this.required("#voice-input-status-message");
    const button = this.required<HTMLButtonElement>("#voice-input-control");
    container.dataset["voiceInputState"] = status.state;
    container.hidden = status.state !== "error" && status.action !== "retry";
    message.textContent = status.message;
    message.title = status.message;
    const summaries: Readonly<Record<VoiceInputStatus["state"], string>> = {
      checking: "音声入力を確認しています…",
      idle: "マイクで話しかけられます",
      unavailable: "音声入力は使えません。文字で入力できます。",
      requesting: "マイクの許可を待っています…",
      recording: "録音中。停止すると文字にします。",
      processing: "話した内容を文字にしています…",
      ready: "認識した内容を入力欄で確認してください",
      error: "音声入力に失敗しました。文字で入力できます。",
    };
    const summary = this.required("#voice-input-status-summary");
    if (status.code === "transcription_busy") {
      summary.textContent = "前の音声を処理中です。少し待って録り直してください。";
    } else if (status.action === "retry") {
      const hint = document.createElement("span");
      hint.style.whiteSpace = "nowrap";
      hint.textContent = "↻ で再接続";
      summary.replaceChildren("音声入力に接続できません。", hint);
    } else {
      summary.textContent = summaries[status.state];
    }

    const labels = {
      start: "音声で入力",
      stop: "録音を停止して認識",
      cancel: "音声入力をキャンセル",
      none: "音声入力は現在利用できません",
      retry: "音声入力に再接続",
    } as const;
    button.setAttribute("aria-label", labels[status.action]);
    if (status.action === "retry") button.setAttribute("aria-describedby", "voice-input-status-summary");
    else button.removeAttribute("aria-describedby");
    button.removeAttribute("title");
    button.dataset["action"] = status.action;
    const activeLabel = status.state === "recording" ? "録音中"
      : status.state === "processing" ? "文字起こし" : status.state === "requesting" ? "許可待ち" : "";
    this.required("#dictation-announcement").textContent = activeLabel || status.state === "ready"
      ? summaries[status.state] : "";
    button.innerHTML = icon(status.action === "retry" ? "retry" :
      status.action === "stop" || status.action === "cancel" ? "stop" : "microphone")
      + (activeLabel ? `<span>${activeLabel}</span>` : "");
    button.classList.toggle("is-active", status.state === "recording");

    this.syncDialogueControls();
    this.syncSpeechControl();
    this.updateDeveloperPanel();
  }

  public updateLatency(stage: LatencyStage, latencyMs: number): void {
    const normalized = Math.max(0, Math.round(latencyMs));
    this.latencyMeasurements[stage] = normalized;
    const value = this.required(`#latency-${stage}`);
    value.textContent = formatLatency(normalized);
    value.title = `${normalized.toLocaleString("ja-JP")} ms`;
    this.updateDeveloperPanel();
  }

  public appendVoiceTranscript(text: string): void {
    this.voiceDraft.append(text);
  }

  public cancelPendingTranscript(): void {
    this.voiceDraft.cancelPending();
  }

  public updateMicrophoneOptions(options: readonly MicrophoneOption[], selectedDeviceId: string): void {
    const select = this.required<HTMLSelectElement>("#microphone-select");
    select.replaceChildren();
    options.forEach((microphone) => {
      const option = document.createElement("option");
      option.value = microphone.deviceId;
      option.textContent = microphone.label;
      select.append(option);
    });
    this.microphoneOptionCount = options.length;
    select.value = options.some((option) => option.deviceId === selectedDeviceId) ? selectedDeviceId : "";
    this.syncDialogueControls();
  }

  public showDialogueError(message: string): void {
    const error = this.required("#dialogue-error");
    error.textContent = message;
    error.hidden = false;
    this.updateDialogueRecovery();
  }

  public clearDialogueError(): void {
    const error = this.required("#dialogue-error");
    error.textContent = "";
    error.hidden = true;
    this.updateDialogueRecovery();
  }

  private updateDialogueRecovery(): void {
    const button = this.required<HTMLButtonElement>("#dialogue-reconnect");
    const recovery = this.required("#dialogue-recovery");
    const error = this.required("#dialogue-error");
    button.hidden = this.dialogueReady || (this.dialogueChecking && error.hidden);
    button.disabled = this.dialogueBusy || this.dialogueChecking;
    button.textContent = this.dialogueChecking ? "接続中…" : "再接続";
    recovery.hidden = error.hidden && button.hidden;
  }

  public showFatal(message: string): void {
    this.required("#fatal-message").textContent = message;
    this.required("#fatal-panel").hidden = false;
    this.required("#loading-overlay").hidden = true;
  }

  public showAvatarFallback(): void {
    this.showFatal("会話はそのまま続けられます。");
    const panel = this.required("#fatal-panel");
    panel.classList.add("avatar-fallback");
    panel.setAttribute("role", "status");
    this.required("#empty-guide").hidden = true;
    this.root.querySelectorAll<HTMLButtonElement>("[data-pick-model], #default-model-button")
      .forEach((button) => { button.disabled = true; });
  }

  public dispose(): void {
    this.abortController.abort();
    this.presentation.dispose();
    this.root.replaceChildren();
  }

  private registerEvents(): void {
    const signal = this.abortController.signal;
    const input = this.required<HTMLInputElement>("#model-file");
    wireRoomTools(this.root, signal);
    this.registerSettingsEvents(signal);
    const dock = this.required(".dialogue-dock");
    const shell = this.required(".app-shell");
    const measure = (): void => {
      const distance = shell.getBoundingClientRect().bottom - dock.getBoundingClientRect().top;
      shell.style.setProperty("--room-dock", Math.ceil(distance) + "px");
    };
    const size = new ResizeObserver(measure);
    size.observe(dock);
    size.observe(shell);
    signal.addEventListener("abort", () => size.disconnect(), { once: true });
    this.root.querySelectorAll<HTMLButtonElement>("[data-pick-model]").forEach((button) => {
      button.addEventListener("click", () => input.click(), { signal });
    });

    input.addEventListener(
      "change",
      () => {
        const file = input.files?.[0];
        if (file) void this.actions?.loadFile(file);
        input.value = "";
      },
      { signal },
    );
    this.required<HTMLButtonElement>("#default-model-button").addEventListener(
      "click",
      () => void this.actions?.loadDefault(),
      { signal },
    );

    this.registerDialogueEvents(signal);
    this.registerPersistentMemoryEvents(signal);
    this.required<HTMLSelectElement>("#response-style-select").addEventListener(
      "change",
      (event) => this.actions?.setResponseStyle((event.currentTarget as HTMLSelectElement).value as ResponseStyle),
      { signal },
    );
    this.required<HTMLButtonElement>("#speech-control").addEventListener(
      "click",
      () => this.actions?.toggleSpeech(),
      { signal },
    );
    this.required("#voice-input-retry").addEventListener("click", () => {
      if (this.voiceInputAction !== "retry") return;
      this.required("#voice-input-status-message").focus();
      this.actions?.reconnectVoiceInput();
    }, { signal });
    this.required<HTMLButtonElement>("#voice-input-control").addEventListener(
      "click",
      () => this.actions?.toggleVoiceInput(),
      { signal },
    );
    this.required<HTMLSelectElement>("#microphone-select").addEventListener(
      "change",
      (event) => this.actions?.selectMicrophone((event.currentTarget as HTMLSelectElement).value),
      { signal },
    );
    this.required<HTMLInputElement>("#voice-auto-stop").addEventListener(
      "change",
      (event) => this.actions?.setVoiceAutoStop((event.currentTarget as HTMLInputElement).checked),
      { signal },
    );

    this.root.querySelectorAll<HTMLButtonElement>("button[data-character-state]").forEach((button) => {
      button.addEventListener(
        "click",
        () => {
          const state = button.dataset["characterState"] as CharacterState | undefined;
          if (!state || this.previewBusy()) return;
          this.actions?.setState(state);
          if (this.modelDiagnostics && state !== "idle") showMotionPreview(button, button.textContent ?? "");
        },
        { signal },
      );
    });

    this.registerPerformancePreviewEvents(signal);
    this.registerExpressionEvents(signal);
    this.registerCameraEvents(signal);
    this.registerDropEvents(signal);
  }

  private registerSettingsEvents(signal: AbortSignal): void {
    const dialog = this.required<HTMLDialogElement>("#settings-dialog");
    const mobile = window.matchMedia("(max-width: 700px)");
    // Modal dialogs make the composer inert. Forward only a still-valid stop,
    // never a control whose meaning has returned to send, record or replay.
    for (const panel of [dialog, this.required<HTMLDialogElement>("#vision-dialog")]) {
      const actions = document.createElement("div");
      actions.className = "history-actions panel-stops";
      for (const { key, label, selector } of DIALOGUE_STOPS) {
        const stop = document.createElement("button");
        stop.type = "button";
        stop.dataset["panelStop"] = key;
        stop.innerHTML = icon(key === "speech" ? "stop" : key === "recording" ? "microphone" : "close");
        stop.append(label);
        stop.addEventListener("click", () => {
          const control = this.root.querySelector<HTMLButtonElement>(selector);
          if (!panel.open || !control || control.disabled || control.hidden) return;
          control.click();
          panel.focus({ preventScroll: true });
        }, { signal });
        actions.append(stop);
      }
      panel.append(actions);
    }
    const notebook = (): boolean => dialog.hasAttribute("data-notebook");
    let opener: HTMLElement | null = null;
    const dismissRemoval = () => this.resetMemoryClearButton();
    const selectTab = bindSettingsPaper(this.root, signal, () => this.actions?.loadVoices(), dismissRemoval);
    const focusPane = (name: string) => this.required("#settings-" + name).focus({ preventScroll: true });
    const openSharedMemory = (): void => {
      if (window.location.hash !== "#shared-memory") return;
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
      dialog.setAttribute("data-notebook", "");
      selectTab("memory");
      if (!dialog.open) {
        opener = this.required("#settings-open");
        dialog.append(this.required("#toast"));
        dialog.showModal();
      }
      focusPane("memory");
    };
    window.addEventListener("hashchange", openSharedMemory, { signal });
    dialog.addEventListener("click", event => {
      const control = event.target instanceof Element ? event.target.closest<HTMLButtonElement>("button[data-toggle-wish]") : null;
      if (!control || control.disabled || !dialog.open || this.required("#settings-personalization").hidden) return;
      const wish = this.persistentMemories.find(item => item.id === control.dataset["toggleWish"]);
      if (wish?.automatic_evidence?.origin !== "owner_adaptation" || wish.revision === undefined
        || wish.revision !== Number(control.dataset["revision"])) return;
      if (this.actions?.updatePersistentMemory(wish.id, wish.content, {
        enabled: wish.enabled === false, expected_revision: wish.revision,
      })) this.required("#policy-use-status").focus({ preventScroll: true });
    }, { signal });
    this.required("#memory-open-book").addEventListener("click", () => {
      dismissRemoval();
      dialog.setAttribute("data-notebook", "");
      this.memoryPaper.fromSettings(() => {
        dialog.removeAttribute("data-notebook");
        selectTab("memory");
        this.required("#memory-open-book").focus();
      });
      selectTab("memory");
      focusPane("memory");
    }, { signal });
    dialog.addEventListener("edit-memory", event => {
      if (!(event instanceof CustomEvent) || !dialog.open || typeof event.detail !== "string") return;
      dialog.setAttribute("data-notebook", "");
      selectTab("memory");
      if (!this.memoryPaper.edit(event.detail)) {
        focusPane("memory");
        this.showToast("記憶が見つかりません。一覧を更新してください。", "error");
      }
    }, { signal });
    queueMicrotask(() => { if (!signal.aborted) openSharedMemory(); });
    this.root.querySelectorAll<HTMLButtonElement>("[data-settings-target]").forEach((button) => {
      button.addEventListener("click", () => {
        opener = button;
        dialog.toggleAttribute("data-notebook", button.id === "room-bookmark");
        const target = button.id === "settings-open" ? "home" : button.dataset["settingsTarget"] ?? "voice";
        const inputFault = button.closest("#voice-input-status");
        selectTab(inputFault ? "voice-input" : target);
        dialog.append(this.required("#toast"));
        dialog.showModal();
        if (inputFault) {
          this.required("#paper-title").focus();
        } else if (target !== "home" && (mobile.matches || notebook())) focusPane(target);
      }, { signal });
    });
    mobile.addEventListener("change", () => {
      if (!dialog.open) return;
      // Width only changes the placement of controls; preserve scroll and return target.
      if (document.activeElement instanceof HTMLElement && dialog.contains(document.activeElement)
        && !document.activeElement.getClientRects().length) this.required("#settings-close").focus();
    }, { signal });
    this.required("#settings-connection-reconnect").addEventListener("click", () => this.actions?.reconnectDialogue(), { signal });
    this.required("#settings-close").addEventListener("click", () => dialog.close(), { signal });
    dialog.addEventListener("keydown", (event) => {
      if (event.key !== "Tab") return;
      const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(
        "button, input, select, textarea, summary, [tabindex], a[href]",
      )).filter((element) => element.tabIndex >= 0
        && !element.matches(":disabled") && element.getClientRects().length > 0);
      const first = focusable[0];
      const last = focusable.at(-1);
      // Keep Tab at the dialog boundary instead of moving to browser chrome.
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    }, { signal });
    dialog.addEventListener("close", () => {
      if (dialog.open) return;
      dismissRemoval();
      this.required(".app-shell").append(this.required("#toast"));
      const active = document.activeElement;
      if (!active || active === document.body || dialog.contains(active)) {
        if (opener?.closest("#voice-input-status") && !opener.getClientRects().length) {
          this.required("#voice-input-control").focus();
        } else opener?.focus();
      }
    }, { signal });
  }

  private previewBusy(): boolean {
    if (!DIALOGUE_STOPS.some(({ selector }) => this.root.querySelector(selector + ":enabled:not([hidden])"))) return false;
    this.showNotice("録音・応答・読み上げが終わってから試せます。");
    return true;
  }

  private registerPerformancePreviewEvents(signal: AbortSignal): void {
    const emotion = this.required<HTMLSelectElement>("#performance-preview-emotion");
    const gesture = this.required<HTMLSelectElement>("#performance-preview-gesture");
    const motionMode = this.required<HTMLSelectElement>("#performance-motion-mode");
    const play = this.required<HTMLButtonElement>("#performance-preview-play");
    const reset = this.required<HTMLButtonElement>("#performance-preview-reset");
    const intensityButtons = Array.from(
      this.root.querySelectorAll<HTMLButtonElement>("button[data-performance-intensity]"),
    );
    let intensity: number = PERFORMANCE_PREVIEW_INTENSITIES.medium;

    play.addEventListener("click", () => {
      if (this.previewBusy()) return;
      const plan = createPerformancePreviewPlan(
        emotion.value as PerformanceEmotion,
        gesture.value as PerformanceGesture,
        intensity,
      );
      this.actions?.previewPerformance(plan);
      this.updatePerformance(plan, "preview");
      if (this.modelDiagnostics) {
        const label = gesture.value === "none" ? emotion.selectedOptions[0] : gesture.selectedOptions[0];
        showMotionPreview(play, `${label?.textContent ?? "演技"}\u3000${Math.round(plan.intensity * 100)}%`);
      }
    }, { signal });

    intensityButtons.forEach((button) => {
      button.setAttribute("aria-pressed", String(button.classList.contains("is-active")));
      button.addEventListener(
        "click",
        () => {
          intensity = Number(button.dataset["performanceIntensity"] ?? PERFORMANCE_PREVIEW_INTENSITIES.medium);
          intensityButtons.forEach((candidate) => {
            const selected = candidate === button;
            candidate.classList.toggle("is-active", selected);
            candidate.setAttribute("aria-pressed", String(selected));
          });
        },
        { signal },
      );
    });
    motionMode.addEventListener(
      "change",
      () => {
        const mode = motionMode.value as ReducedMotionMode;
        const enabled = this.actions?.setReducedMotionMode(mode) ?? mode === "reduced";
        this.updateReducedMotion(enabled, mode);
      },
      { signal },
    );
    reset.addEventListener(
      "click",
      () => {
        if (this.previewBusy()) return;
        this.actions?.restoreAutomaticPerformance();
        this.updatePerformance(null);
        play.focus({ preventScroll: true });
      },
      { signal },
    );
  }

  private registerDialogueEvents(signal: AbortSignal): void {
    const form = this.required<HTMLFormElement>("#dialogue-form");
    const input = this.required<HTMLTextAreaElement>("#dialogue-input");
    const keyboard = this.required<HTMLButtonElement>("#keyboard-toggle");
    keyboard.addEventListener("click", () => {
      const open = !form.hasAttribute("data-writing");
      this.setWriting(open);
      if (open) input.focus({ preventScroll: true });
    }, { signal });
    input.addEventListener("focus", () => this.setWriting(true), { signal });
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || event.isComposing) return;
      this.setWriting(false);
      keyboard.focus({ preventScroll: true });
    }, { signal });
    this.required("#dialogue-reconnect").addEventListener("click", () => this.actions?.reconnectDialogue(), { signal });
    form.addEventListener(
      "submit",
      (event) => {
        event.preventDefault();
        if (this.dialogueBusy) {
          this.actions?.cancelResponse();
          return;
        }
        if (!this.dialogueReady || this.dialogueChecking || this.isVoiceInputBusy() || !input.checkValidity()) return;
        const message = input.value;
        if (this.actions?.sendMessage(message)) {
          input.value = "";
          this.voiceDraft.validate();
          this.resizeComposer();
        }
      },
      { signal },
    );
    input.addEventListener("input", () => this.resizeComposer(), { signal });
    window.addEventListener("resize", () => {
      if (form.hasAttribute("data-writing")) this.resizeComposer();
    }, { signal });
    input.addEventListener(
      "keydown",
      (event) => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          form.requestSubmit();
        }
      },
      { signal },
    );
  }

  private setWriting(value: boolean): void {
    const keyboard = this.required<HTMLButtonElement>("#keyboard-toggle");
    this.required("#dialogue-form").toggleAttribute("data-writing", value);
    keyboard.setAttribute("aria-expanded", String(value));
    keyboard.setAttribute("aria-label", value ? "入力欄をたたむ" : "文字で話す");
    if (value) this.resizeComposer();
  }

  private resizeComposer(): void {
    const input = this.required<HTMLTextAreaElement>("#dialogue-input");
    input.removeAttribute("data-multiline");
    input.style.height = "auto";
    input.toggleAttribute("data-multiline", input.scrollHeight > 44);
    input.style.height = `${Math.min(128, input.scrollHeight)}px`;
  }

  private registerPersistentMemoryEvents(signal: AbortSignal): void {
    this.required<HTMLButtonElement>("#persistent-memory-refresh").addEventListener(
      "click",
      () => this.actions?.refreshPersistentMemories(),
      { signal },
    );
    const clearButton = this.required<HTMLButtonElement>("#persistent-memory-clear");
    const dialog = this.required<HTMLDialogElement>("#settings-dialog");
    const cancel = this.required("#memory-clear-cancel");
    clearButton.addEventListener("click", () => {
      this.clearMemoryArmed = true;
      dialog.setAttribute("data-clear-confirm", "");
      this.required("#memory-preferences").hidden = true;
      this.required("#memory-clear-count").textContent = this.persistentMemories.length + "件";
      this.required("#memory-clear-check").hidden = false;
      cancel.focus();
    }, { signal });
    const keep = (): void => {
      this.resetMemoryClearButton();
      clearButton.focus();
    };
    cancel.addEventListener("click", keep, { signal });
    dialog.addEventListener("cancel", event => {
      if (!this.clearMemoryArmed) return;
      event.preventDefault();
      keep();
    }, { signal });
    this.required("#memory-clear-now").addEventListener("click", () => {
      if (!this.clearMemoryArmed || clearButton.disabled || !dialog.open) return;
      if (this.actions?.clearPersistentMemories()) {
        this.resetMemoryClearButton();
        this.required("#memory-open-book").focus();
      }
    }, { signal });
  }

  // The controller releases manual overrides on a new state or performance.
  private clearManualExpression(): void {
    this.required<HTMLSelectElement>("#expression-select").value = "";
    this.required("#expression-level").hidden = true;
  }

  private registerExpressionEvents(signal: AbortSignal): void {
    const select = this.required<HTMLSelectElement>("#expression-select");
    const weight = this.required<HTMLInputElement>("#expression-weight");
    const output = this.required<HTMLOutputElement>("#expression-weight-output");
    const reset = this.required<HTMLButtonElement>("#expression-reset");

    const apply = (): void => {
      output.value = `${Math.round(Number(weight.value) * 100)}%`;
      const name = select.value || null;
      this.required("#expression-level").hidden = !name;
      if (!this.actions?.setExpression(name, Number(weight.value))) {
        this.addWarning(`Expressionを適用できませんでした: ${select.value}`);
      }
    };
    select.addEventListener("change", apply, { signal });
    weight.addEventListener("input", apply, { signal });
    reset.addEventListener(
      "click",
      () => {
        select.value = "";
        apply();
        select.focus({ preventScroll: true });
      },
      { signal },
    );
  }

  private registerCameraEvents(signal: AbortSignal): void {
    const controls = Array.from(this.root.querySelectorAll<HTMLInputElement>("[data-camera]"));
    const apply = (): void => {
      const values = new Map(controls.map((input) => [input.dataset["camera"], Number(input.value)]));
      const settings: CameraSettings = {
        distance: values.get("distance") ?? 1,
        heightOffset: values.get("heightOffset") ?? 0,
        lookAtOffset: values.get("lookAtOffset") ?? 0,
        modelOffset: values.get("modelOffset") ?? 0,
        scale: values.get("scale") ?? 1,
      };
      this.syncCameraControls(this.actions?.setCamera(settings) ?? settings);
    };
    controls.forEach((input) => input.addEventListener("input", apply, { signal }));
    this.required<HTMLButtonElement>("#camera-reset").addEventListener(
      "click",
      () => this.syncCameraControls(this.actions?.resetCamera() ?? DEFAULT_CAMERA_SETTINGS),
      { signal },
    );
  }

  private registerDropEvents(signal: AbortSignal): void {
    const prevent = (event: DragEvent): void => {
      event.preventDefault();
      if (event.type === "dragenter" || event.type === "dragover") this.viewport.classList.add("is-dragging");
      if (event.type === "dragleave" || event.type === "drop") this.viewport.classList.remove("is-dragging");
    };
    ["dragenter", "dragover", "dragleave", "drop"].forEach((type) => {
      this.viewport.addEventListener(type, prevent as EventListener, { signal });
    });
    this.viewport.addEventListener(
      "drop",
      (event) => {
        const file = event.dataTransfer?.files[0];
        if (file) void this.actions?.loadFile(file);
      },
      { signal },
    );
  }

  private populateExpressionSelect(expressions: readonly string[]): void {
    const select = this.required<HTMLSelectElement>("#expression-select");
    select.replaceChildren();
    const defaultOption = document.createElement("option");
    defaultOption.value = "";
    defaultOption.textContent = expressions.length ? "自動" : "表情を選べません";
    select.append(defaultOption);
    expressions.forEach((name) => {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      select.append(option);
    });
    const enabled = expressions.length > 0;
    select.disabled = !enabled;
    this.clearManualExpression();
  }

  private syncCameraControls(settings: CameraSettings): void {
    Object.entries(settings).forEach(([key, value]) => {
      const input = this.root.querySelector<HTMLInputElement>(`[data-camera="${key}"]`);
      const output = this.root.querySelector<HTMLOutputElement>(`[data-camera-output="${key}"]`);
      if (input) input.value = String(value);
      if (output) output.value = value.toFixed(2);
    });
  }

  private updateCharacterProfile(profile: CharacterProfile): void {
    this.characterProfileId = profile.id;
    this.characterProfileVersion = profile.version;
    this.presentation.setSpeaker(profile.short_name);

    const name = this.required("#character-name");
    const version = this.required("#character-version");
    const tagline = this.required("#character-tagline");
    name.textContent = profile.display_name;
    name.title = `${profile.display_name} — ${profile.tagline}`;
    version.textContent = `v${profile.version}`;
    version.hidden = false;
    tagline.textContent = profile.tagline;
    tagline.hidden = false;
    this.required("#character-monogram").textContent = profile.short_name.at(0) ?? "月";

    const [primary, light, accent] = profile.theme_colors;
    this.root.style.setProperty("--character-primary", primary);
    this.root.style.setProperty("--character-light", light);
    this.root.style.setProperty("--character-accent", accent);
  }

  private updateDeveloperPanel(): void {
    renderDeveloperPanel(this.required("#developer-content"), {
      diagnostics: this.modelDiagnostics,
      state: this.currentState,
      expression: this.currentExpression,
      dialogueProvider: this.dialogueProvider,
      dialogueModel: this.dialogueModel,
      characterProfile: `${this.characterProfileId} v${this.characterProfileVersion}`,
      emotionalContinuity: this.emotionalContinuity
        ? `${this.emotionalContinuity.emotion} ${Math.round(this.emotionalContinuity.intensity * 100)}% / ${this.emotionalContinuity.turns_held} turn${this.emotionalContinuity.carried_from_previous ? " / carried" : ""}`
        : "なし",
      gazeBehavior: this.emotionalContinuity?.gaze_behavior ?? "responsive",
      dialogueMemoryTurns: this.dialogueMemoryTurns,
      dialogueMemoryMaxTurns: this.dialogueMemoryMaxTurns,
      dialogueSummaryAvailable: this.dialogueSummaryAvailable,
      persistentMemoryCount: this.persistentMemories.length,
      speechState: this.speechState,
      voiceInputState: this.voiceInputState,
      reducedMotionEnabled: this.reducedMotionEnabled,
      reducedMotionMode: this.reducedMotionMode,
      latencySummary: this.formatLatencySummary(),
      fps: this.fps,
      warnings: this.warnings,
    });
  }

  private formatLatencySummary(): string {
    const values = this.latencyMeasurements;
    return `認識 ${formatLatency(values.transcription)} / 初字 ${formatLatency(values["first-text"])} / `
      + `本文 ${formatLatency(values["text-complete"])} / 発話 ${formatLatency(values["speech-start"])}`;
  }

  private renderDialogueMemoryStatus(): void {
    const summary = this.dialogueSummaryAvailable ? "・古い会話は要約済み" : "";
    this.required("#dialogue-memory").textContent =
      `直近 ${this.dialogueMemoryTurns} / ${this.dialogueMemoryMaxTurns}往復（RAM${summary}）`;
  }

  private updatePersistentMemoryCount(count: number): void {
    const label = `${Math.max(0, count)}件`;
    this.required("#persistent-memory-count").textContent = label;
    this.required("#settings-summary-memory").textContent = this.memoryAvailable ? label : "接続を確認";
  }


  private syncPersistentMemoryControls(): void {
    const disabled = !this.memoryAvailable || this.dialogueChecking || this.dialogueBusy || this.persistentMemoryBusy;
    this.appliedDialoguePanel.setBusy(disabled);
    this.memoryPaper.setDisabled(disabled);
    this.required<HTMLButtonElement>("#persistent-memory-refresh").disabled = disabled;
    this.required<HTMLButtonElement>("#persistent-memory-clear").disabled = disabled || !this.persistentMemories.length;
    this.required<HTMLButtonElement>("#memory-clear-now").disabled = disabled || !this.persistentMemories.length;
    this.root.querySelectorAll<HTMLElement>("button[data-toggle-wish]").forEach(
      (control) => {
        (control as HTMLTextAreaElement | HTMLButtonElement).disabled = disabled;
      },
    );
  }

  private resetMemoryClearButton(): void {
    if (!this.clearMemoryArmed) return;
    this.clearMemoryArmed = false;
    this.required("#settings-dialog").removeAttribute("data-clear-confirm");
    this.required("#memory-preferences").hidden = false;
    this.required("#memory-clear-check").hidden = true;
  }

  private showToast(message: string, type: "notice" | "error"): void {
    const toast = this.required("#toast");
    toast.textContent = message;
    toast.dataset["type"] = type;
    toast.hidden = false;
    window.setTimeout(() => {
      if (toast.textContent === message) toast.hidden = true;
    }, 4200);
  }

  private syncDialogueControls(): void {
    const voiceBusy = this.isVoiceInputBusy();
    const disabled = !this.dialogueBackendReachable || this.dialogueChecking || this.dialogueBusy || voiceBusy;
    // Recognized text is appended to the *current* draft; editing while ASR runs is safe.
    // Sending remains locked until recognition completes and the user reviews the result.
    this.required<HTMLTextAreaElement>("#dialogue-input").disabled =
      this.dialogueBusy || (voiceBusy && this.voiceInputState !== "processing");
    this.required<HTMLButtonElement>("#dialogue-submit").disabled =
      !this.dialogueBusy && (!this.dialogueReady || this.dialogueChecking || voiceBusy);
    this.updateDialogueRecovery();
    // A microphone retry cannot reconnect Core. Keep only the room's Core
    // recovery action until it can actually reach the recognition service.
    const control = this.required<HTMLButtonElement>("#voice-input-control");
    control.disabled = !this.dialogueBackendReachable || this.dialogueBusy || this.voiceInputAction === "none";
    control.hidden = this.voiceInputAction === "retry" && !this.dialogueBackendReachable;
    if (this.voiceInputAction === "retry") this.required("#voice-input-status").hidden = control.hidden;
    const retry = this.required<HTMLButtonElement>("#voice-input-retry");
    const coreOffline = !this.dialogueBackendReachable && !this.dialogueChecking;
    retry.hidden = this.voiceInputAction !== "retry" || coreOffline;
    retry.disabled = disabled;
    this.required("#voice-input-target").hidden = retry.hidden;
    this.required("#voice-input-core").hidden = !coreOffline;
    this.required<HTMLSelectElement>("#microphone-select").disabled =
      disabled || this.microphoneOptionCount <= 1;
    this.required<HTMLInputElement>("#voice-auto-stop").disabled =
      disabled || this.voiceInputAction === "none";
    this.presentation.setCanReset(!disabled);
    this.required<HTMLSelectElement>("#response-style-select").disabled = this.dialogueBusy || voiceBusy;
    this.syncPersistentMemoryControls();
  }

  private syncSpeechControl(): void {
    this.required<HTMLButtonElement>("#speech-control").disabled =
      this.speechAction === "none" || (this.speechAction !== "stop" && (this.dialogueBusy || this.isVoiceInputBusy()));
  }

  private isVoiceInputBusy(): boolean {
    return (
      this.voiceInputState === "requesting" ||
      this.voiceInputState === "recording" ||
      this.voiceInputState === "processing"
    );
  }

  private required<T extends HTMLElement = HTMLElement>(selector: string): T {
    const element = this.root.querySelector<T>(selector);
    if (!element) throw new Error(`Required UI element is missing: ${selector}`);
    return element;
  }
}

function formatLatency(latencyMs: number | null): string {
  if (latencyMs === null) return "—";
  if (latencyMs < 1000) return `${latencyMs} ms`;
  return `${(latencyMs / 1000).toFixed(2)} s`;
}
