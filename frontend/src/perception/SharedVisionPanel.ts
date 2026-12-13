import type { DialogueProviderName, LocalSharedVisual, ObservedObject, SharedDecisionDraft, TurnVisualContext, VisualDetail, VisualObservation } from "../dialogue/types";
import { captureDisplayStill, normalizeStill, type SharedStill } from "./DisplayStillCapture";
import { SharedStillReader, type SharedPoint } from "./SharedStillReader";
import { SharedDecisionReview } from "./SharedDecisionReview";
import { icon } from "../ui/icons";
import { isHistoricalStillComparison } from "./sharedDecision";
import {
  isColorQuestion, isCurrentObservation, isEllipticalRegionQuestion, isVisualTopicEnd, observedObjectLabels,
  observedRegion, uniqueRegionalFocus, visualRegionReference, visualUtterance,
} from "./sharedFocus";

export type ImageSource = "file" | "camera" | "display";
type AnalysisSource = "local" | "external";
interface OwnerTextMemory {
  readonly session: () => string;
  readonly revoke: (session: string, target: string) => Promise<void>;
}
interface OwnerTextScope { readonly session: string; readonly target: string }
interface PendingQuestion {
  readonly message: string;
  readonly provider: DialogueProviderName;
  readonly target: string;
  readonly session?: string;
}
const INITIAL_STATUS = "";
const ATTACHED_STATUS = "画像はまだ送信していません。";
const REFER_IMAGE = /(?:この|その|いまの|今の)(?:画像|写真|画面|資料|図)|これ(?:を)?見て|何が(?:見え|写っ)/u;
const FOLLOW_UP = /^(?:(?:じゃあ|それで|それは|その物|その色|ちなみに|これの)[、,\s]*)?(?:何色|色は|形は|どっち|どちら|どこに|どんな色|どの辺|いくつ|見出しは|項目名は|グラフの|上下の違い|左右の違い|前より.{0,10}(?:増|減|変))/u;
const FOLLOW_UP_MS = 120_000;

function parseObservation(value: unknown): VisualObservation | null {
  if (typeof value !== "object" || value === null) return null;
  const fields = value as Record<string, unknown>;
  if (typeof fields["description"] !== "string" || !fields["description"].trim() || fields["description"].length > 240
      || (fields["visibility"] !== "visible" && fields["visibility"] !== "unclear")) return null;
  if (fields["visibility"] === "unclear") return { description: "対象を判別できませんでした。", visibility: "unclear" };
  const objects = Array.isArray(fields["objects"])
    ? fields["objects"].slice(0, 4).map(parseObject).filter((item) => item !== null) : [];
  const details = Array.isArray(fields["details"])
    ? fields["details"].slice(0, 3).map(parseDetail).filter((item) => item !== null) : [];
  return {
    description: fields["description"], visibility: fields["visibility"],
    ...(objects.length ? { objects } : {}), ...(details.length ? { details } : {}),
  };
}

function parseDetail(value: unknown): VisualDetail | null {
  if (typeof value !== "object" || !value) return null;
  const { detail, kind, region } = value as Record<string, unknown>;
  if (typeof detail !== "string" || !detail.trim() || detail.length > 96
      || !(kind === "layout" || kind === "text" || kind === "relationship")
      || !(region === "left" || region === "center" || region === "right" || region === "unknown")) return null;
  return { detail, kind, region };
}

function parseObject(value: unknown): ObservedObject | null {
  if (typeof value !== "object" || !value) return null;
  const record = value as Record<string, unknown>;
  const { label, color, position } = record;
  if (typeof label !== "string" || !label.trim() || label.length > 28
      || !(color === null || color === undefined || (typeof color === "string" && color.length <= 20))
      || !(position === "left" || position === "center" || position === "right" || position === "unknown")) return null;
  return { label, color: color ?? null, position };
}

export class SharedVisionPanel {
  private readonly events = new AbortController();
  private readonly dialog: HTMLDialogElement;
  private readonly file: HTMLInputElement;
  private readonly status: HTMLElement;
  private readonly observe: HTMLButtonElement;
  private readonly display: HTMLButtonElement;
  private readonly externalObserve: HTMLButtonElement;
  private readonly externalConsent: HTMLInputElement;
  private readonly externalRow: HTMLDetailsElement;
  private readonly clearButton: HTMLButtonElement;
  private readonly consent: HTMLInputElement;
  private readonly ownerTextConsent: HTMLInputElement;
  private readonly ownerTextRow: HTMLElement;
  private readonly ownerTextStatus: HTMLElement;
  private readonly permissions: HTMLDetailsElement;
  private readonly preview: HTMLImageElement;
  private readonly open: HTMLButtonElement;
  private readonly stopCamera = document.createElement("button");
  private readonly focus: HTMLSelectElement;
  private readonly decision: SharedDecisionReview;
  private provider: DialogueProviderName | null = null;
  private source: ImageSource | null = null;
  private image: Blob | null = null;
  private learningId: string | null = null;
  private localVisualScope: OwnerTextScope | null = null;
  private localVisualLearningEnabled = false;
  private observationReceipt: Readonly<{ source: AnalysisSource; receipt: string }> | null = null;
  private ownerTextAvailable = false;
  private ownerTextScope: OwnerTextScope | null = null;
  private ownerTextRevoking: OwnerTextScope | null = null;
  private ownerTextFailedSession: string | null = null;
  private url: string | null = null;
  private readerUrl: string | null = null;
  private result: VisualObservation | null = null;
  private resultSource: AnalysisSource | null = null;
  private askOnSend = false;
  private question: PendingQuestion | null = null;
  private withQuestion = false;
  private pending: { readonly controller: AbortController; readonly source: AnalysisSource } | null = null;
  private preparation: AbortController | null = null;
  private capture: AbortController | null = null;
  private statusBeforeCapture = INITIAL_STATUS;
  private availability: AbortController | null = null;
  private externalConfigured = false;
  private cameraActive = false;
  private targetId: string | null = null;
  private unresolvedTargetId: string | null = null;
  private focusedIndex: number | null = null;
  private focusExplicitlySelected = false;
  private followUntil = 0;
  private followTurns = 0;
  private freshUntil = 0;
  private topicQuestion: "color" | null = null;
  private readonly turnQuestions = new WeakMap<TurnVisualContext, "color">();
  private readonly reader: SharedStillReader;

  public constructor(
    private readonly root: HTMLElement, private readonly onTargetChange: (source: ImageSource | null) => void,
    remember: (draft: SharedDecisionDraft) => Promise<boolean | null>,
    resetGaze: () => void,
    onConsentRevoked: () => void = () => {},
    private readonly ownerTextMemory?: OwnerTextMemory,
  ) {
    this.dialog = this.get("#vision-dialog");
    this.file = this.get("#vision-file");
    this.status = this.get("#vision-status");
    this.observe = this.get("#vision-observe");
    this.display = this.get("#vision-display");
    this.externalObserve = this.get("#vision-external-observe");
    this.externalConsent = this.get("#vision-external-consent");
    this.externalRow = this.get("#vision-external-row");
    this.clearButton = this.get("#vision-clear");
    this.consent = this.get("#vision-openai-consent");
    this.ownerTextConsent = this.get("#vision-owner-text-memory-consent");
    this.ownerTextRow = this.get("#vision-owner-text-memory-row");
    this.ownerTextStatus = this.get("#vision-owner-text-memory-status");
    this.permissions = this.get("#vision-permissions");
    this.preview = this.get("#vision-preview");
    this.open = this.get("#vision-open");
    this.focus = this.get("#vision-focus");
    const signal = this.events.signal;
    this.decision = new SharedDecisionReview(root, signal, remember);
    const manage = (): void => this.manage();
    this.reader = new SharedStillReader(this.get("#dialogue-workspace"), signal, {
      manage, end: () => this.clear(), refocus: () => this.open.focus(), invalidateGaze: resetGaze,
    });
    this.open.addEventListener("click", manage, { signal });
    this.get("#vision-decline-use").addEventListener("click", () => {
      this.close();
      this.get("#dialogue-input").focus({ preventScroll: true });
    }, { signal });
    this.get("#vision-question-skip").addEventListener("click", () => this.resumeQuestion(false), { signal });
    this.get("#vision-question-confirm").addEventListener("click", () => {
      if (this.question && !this.result) void this.analyze("local", this.question);
    }, { signal });
    // Route both controls to CameraPanel's stop path, including late getUserMedia grants.
    this.stopCamera.id = "vision-room-camera-stop";
    this.stopCamera.type = "button";
    this.stopCamera.hidden = true;
    this.stopCamera.innerHTML = `${icon("stop")}カメラ停止`;
    this.stopCamera.addEventListener("click", () => {
      this.get<HTMLButtonElement>("[data-camera-stop]").click();
      this.open.focus();
    }, { signal });
    this.get(".room-tools").prepend(this.stopCamera);
    this.get("#vision-chat-return").addEventListener("click", () => {
      // This explicit action covers conversation only. Neither reading an image
      // nor opening the reader is consent to use the description.
      if (!this.dialog.open || document.hidden || !this.provider || !this.result
        || this.pending || this.preparation || this.capture) return;
      if (this.question) {
        this.resumeQuestion(true);
        return;
      }
      if (!this.consent.checked) {
        this.consent.checked = true;
        this.freshUntil = performance.now() + FOLLOW_UP_MS;
      }
      this.close();
      if (!this.reader.expanded) {
        resetGaze();
        this.reader.expand();
      }
      const input = this.get<HTMLTextAreaElement>("#dialogue-input");
      if (!input.disabled) input.focus();
      else this.open.focus();
    }, { signal });
    this.get("#vision-open-reader").addEventListener("click", () => {
      if (!this.readerUrl || this.preparation || this.pending || this.capture) return;
      this.close();
      resetGaze();
      this.reader.expand(true);
    }, { signal });
    this.get("#vision-close").addEventListener("click", () => this.close(), { signal });
    this.dialog.addEventListener("cancel", () => this.cancelUnfinished(), { signal });
    this.dialog.addEventListener("close", () => {
      if (!this.dialog.open) this.cancelUnfinished();
    }, { signal });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        this.cancelUnfinished();
        this.hideAttention();
        this.revokeLocalVisualLearning();
      } else if (this.dialog.open) void this.refreshAvailability();
    }, { signal });
    this.display.addEventListener("click", () => { void this.captureDisplay(); }, { signal });
    this.get("#vision-pick-file").addEventListener("click", () => this.file.click(), { signal });
    this.file.addEventListener("change", () => {
      const selected = this.file.files?.item(0);
      this.file.value = "";
      if (selected) void this.select(selected, "file");
    }, { signal });
    this.observe.addEventListener("click", () => { void this.analyze("local"); }, { signal });
    this.get("#vision-cancel-observe").addEventListener("click", () => {
      this.abortAnalysis("画像の確認を中止しました。");
      this.render();
      if (this.question) this.get("#vision-question-confirm").focus();
      else this.observe.focus();
    }, { signal });
    this.externalObserve.addEventListener("click", () => { void this.analyze("external"); }, { signal });
    this.externalConsent.addEventListener("change", () => this.render(), { signal });
    const forgetUpload = (): void => {
      if (this.externalRow.open && this.permissions.open) return;
      this.externalConsent.checked = false;
      this.externalObserve.disabled = true;
    };
    this.externalRow.addEventListener("toggle", forgetUpload, { signal });
    this.permissions.addEventListener("toggle", forgetUpload, { signal });
    this.consent.addEventListener("change", () => {
      if (this.targetId && !this.consent.checked) {
        this.question = null;
        this.askOnSend = false;
        this.rotateTarget(false);
        this.rotateLocalLearningScope();
        onConsentRevoked();
      }
      else if (this.result && this.consent.checked) this.freshUntil = performance.now() + FOLLOW_UP_MS;
      this.renderOwnerTextPermission();
    }, { signal });
    this.ownerTextConsent.addEventListener("change", () => {
      if (this.ownerTextConsent.checked && this.ownerTextMemory && this.canEnableOwnerText()) {
        this.ownerTextScope = { session: this.ownerTextMemory.session(), target: crypto.randomUUID() };
      } else this.revokeOwnerTextLearning();
      this.renderOwnerTextPermission();
    }, { signal });
    this.clearButton.addEventListener("click", () => {
      const focused = document.activeElement === this.clearButton;
      this.clear();
      if (focused) this.get("#vision-pick-file").focus();
      this.get(".vision-body").scrollTop = 0;
    }, { signal });
    this.focus.addEventListener("change", () => {
      if (!this.result || !this.targetId) return;
      const index = this.focus.value === "" ? null : Number(this.focus.value);
      if (index !== null && (!Number.isSafeInteger(index) || index < 0 || index >= (this.result.objects?.length ?? 0))) {
        this.render();
        return;
      }
      if (index !== this.focusedIndex || this.unresolvedTargetId === this.targetId) {
        this.focusedIndex = index;
        this.rotateTarget();
        this.focusExplicitlySelected = index !== null;
        this.render();
      }
    }, { signal });
    if (typeof navigator.mediaDevices?.getDisplayMedia !== "function") {
      this.display.hidden = true;
    }
    this.render();
  }

  public close(): void {
    this.cancelUnfinished();
    if (this.dialog.open) this.dialog.close();
  }

  private manage(): void {
    this.dialog.showModal();
    this.get(".vision-body").scrollTop = 0;
    this.permissions.open = this.consent.checked || this.ownerTextConsent.checked;
    void this.refreshAvailability();
  }

  /** A new file is a draft attachment, not consent. Pause the original form
   * submission; preserve its text even on failure, cancellation or a provider change. */
  public prepareQuestion(message: string): boolean {
    if (!this.askOnSend || !this.targetId || !this.image || this.consent.checked || !message.trim()) return false;
    if (!this.provider || this.dialog.open || document.hidden || this.pending || this.capture) return true;
    this.question = {
      message, provider: this.provider, target: this.targetId,
      ...(this.ownerTextMemory ? { session: this.ownerTextMemory.session() } : {}),
    };
    this.manage();
    return true;
  }

  private resumeQuestion(include: boolean): void {
    const q = this.question;
    const input = this.get<HTMLTextAreaElement>("#dialogue-input");
    const submit = this.get<HTMLButtonElement>("#dialogue-submit");
    if (!q || !this.dialog.open || document.hidden || this.pending || this.capture || this.preparation
      || q.target !== this.targetId || q.provider !== this.provider || q.session !== this.ownerTextMemory?.session()
      || input.disabled || submit.disabled || submit.dataset["mode"] !== "send"
      || input.value !== q.message || (include && !this.result)) return;
    this.askOnSend = false;
    if (include) {
      this.consent.checked = true;
      this.freshUntil = performance.now() + FOLLOW_UP_MS;
    }
    this.close();
    if (!this.reader.expanded && include) this.reader.expand();
    input.focus({ preventScroll: true });
    // Go through the same synchronous composer gates and receipt path as typing.
    this.withQuestion = include;
    try { this.get<HTMLFormElement>("#dialogue-form").requestSubmit(submit); }
    finally { this.withQuestion = false; }
  }

  public setProvider(provider: DialogueProviderName | null): void {
    if (provider !== this.provider) {
      this.question = null;
      this.cancelDisplayCapture();
      this.abortAnalysis("接続先が変わったため、画像の確認を中止しました。");
      this.invalidateAvailability();
      this.consent.checked = false;
      if (this.targetId) this.rotateTarget();
      this.provider = provider;
      if (this.dialog.open && !document.hidden) void this.refreshAvailability();
    }
    this.render();
  }

  public setCameraActive(active: boolean): void {
    this.cameraActive = active;
    this.stopCamera.hidden = !active;
    this.render();
    if (active && this.dialog.open) this.get(".vision-body").scrollTop = 0;
  }

  public setDecisionAvailable(available: boolean): void {
    this.decision.setReady(available);
  }

  public setOwnerTextMemoryAvailable(available: boolean): void {
    this.ownerTextAvailable = available;
    if (!available) this.revokeOwnerTextLearning();
    this.renderOwnerTextPermission();
  }

  public setLocalVisualLearningEnabled(enabled: boolean): void {
    if (enabled === this.localVisualLearningEnabled) return;
    this.localVisualLearningEnabled = enabled;
    if (!enabled) this.revokeLocalVisualLearning();
    this.render();
  }

  public clearDecision(): void {
    this.decision.clear();
  }

  public markDecisionCommitted(context: TurnVisualContext | undefined, userMessage: string): void {
    if (this.isCurrentVisible(context) && !document.hidden) this.decision.offer(userMessage);
  }

  public select(blob: Blob, source: Exclude<ImageSource, "display">): Promise<void> {
    return this.setImage((signal) => normalizeStill(blob, signal), source);
  }

  private async setImage(prepare: (signal: AbortSignal) => Promise<SharedStill>, source: ImageSource): Promise<void> {
    if (this.events.signal.aborted) return;
    const fromSources = document.activeElement?.closest(".vision-sources");
    this.clear();
    this.source = source;
    const request = new AbortController();
    this.preparation = request;
    this.status.textContent = "画像を準備中…";
    this.render();
    try {
      const image = await prepare(request.signal);
      if (this.preparation !== request || request.signal.aborted) return;
      this.image = image.analysis;
      this.targetId = crypto.randomUUID();
      this.learningId = crypto.randomUUID();
      this.url = URL.createObjectURL(image.analysis);
      this.readerUrl = image.reader === image.analysis ? this.url : URL.createObjectURL(image.reader);
      this.status.textContent = ATTACHED_STATUS;
      this.onTargetChange(source);
    } catch {
      if (this.preparation !== request) return;
      this.source = null;
      this.status.textContent = "画像を読み込めませんでした。形式とサイズを確認してください。";
    } finally {
      if (this.preparation === request) {
        this.preparation = null;
        this.render();
        if (this.dialog.open) {
          this.get(".vision-body").scrollTop = 0;
          if (this.image && source === "file" && !this.cameraActive) {
            this.askOnSend = true;
            this.close();
            this.reader.expand();
            this.get("#dialogue-input").focus({ preventScroll: true });
          } else if (this.image && fromSources && (document.activeElement === document.body || fromSources.contains(document.activeElement))) {
            this.observe.focus({ preventScroll: true });
          }
        }
      }
    }
  }

  public clearCameraTarget(): void {
    if (this.source === "camera") this.clear();
  }

  public clear(): void {
    const hadTarget = this.source !== null;
    this.revokeLocalVisualLearning();
    this.revokeOwnerTextLearning();
    this.preparation?.abort();
    this.preparation = null;
    this.cancelDisplayCapture();
    const externalRequest = this.pending?.source === "external";
    this.pending?.controller.abort();
    this.pending = null;
    this.hideAttention();
    this.reader.update(null);
    if (this.readerUrl && this.readerUrl !== this.url) URL.revokeObjectURL(this.readerUrl);
    this.readerUrl = null;
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = null;
    this.permissions.open = false;
    this.image = null;
    this.question = null;
    this.askOnSend = false;
    this.resultSource = null;
    this.learningId = null;
    this.decision.clear();
    this.source = null;
    this.result = null;
    this.observationReceipt = null;
    this.targetId = null;
    this.unresolvedTargetId = null;
    this.focusedIndex = null;
    this.focusExplicitlySelected = false;
    this.followUntil = 0;
    this.followTurns = 0;
    this.freshUntil = 0;
    this.topicQuestion = null;
    this.consent.checked = false;
    this.externalConsent.checked = false;
    this.status.textContent = externalRequest ? "共有を解除しました。送信済みの画像は取り消せません。" : INITIAL_STATUS;
    this.render();
    if (hadTarget) this.onTargetChange(null);
  }

  public referenceFor(message: string): { context?: TurnVisualContext; unavailable?: true } {
    if (!this.provider || !this.targetId) return {};
    if (!this.result) {
      // A file on the desk is not evidence that the model has seen it.
      return this.readerUrl && (REFER_IMAGE.test(visualUtterance(message)) || visualRegionReference(message)?.qualified)
        ? { unavailable: true } : {};
    }
    if (isVisualTopicEnd(message)) {
      this.freshUntil = 0;
      this.followUntil = 0;
      this.followTurns = 0;
      this.topicQuestion = null;
      this.decision.clear();
      this.invalidateLearningScope();
      return {};
    }
    const region = visualRegionReference(message);
    const now = performance.now();
    const comparison = isHistoricalStillComparison(message) && now < Math.max(this.freshUntil, this.followUntil);
    const explicit = this.withQuestion || REFER_IMAGE.test(visualUtterance(message)) || region?.qualified === true || comparison;
    const followUp = !explicit && now < this.followUntil && this.followTurns < 3
      && (region !== null || FOLLOW_UP.test(visualUtterance(message)));
    const color = isColorQuestion(message);
    // A current confirmed still is enough for a clear first directional colour question, not a bare 「左は？」.
    const first = !explicit && !followUp && Boolean(region && color && now < this.freshUntil);
    if (!explicit && !followUp && !first) return {};
    if (!this.consent.checked) return { unavailable: true };
    const inherited = followUp && this.topicQuestion === "color" && isEllipticalRegionQuestion(message);
    if (region) {
      const focus = this.result.visibility === "visible" ? uniqueRegionalFocus(this.result.objects ?? [], region.region) : null;
      if (focus === null || focus !== this.focusedIndex || this.unresolvedTargetId === this.targetId) {
        const turns = this.followTurns;
        this.focusedIndex = focus;
        this.rotateTarget();
        if (followUp) this.followTurns = turns;
        this.render();
      }
      // The backend can ask for clarification, but an unresolved turn must not become the next implied target.
      this.unresolvedTargetId = focus === null ? this.targetId : null;
    } else if (explicit && this.unresolvedTargetId === this.targetId) this.rotateTarget();
    const context: TurnVisualContext = {
      observation: this.result,
      allow_openai_description: this.provider === "openai" && this.consent.checked,
      target_id: this.targetId,
      ...(this.focusedIndex === null ? {} : { focus_index: this.focusedIndex }),
      ...(followUp ? { follow_up: true } : {}),
      ...(inherited ? { question_focus: "color" } : {}),
    };
    if (color || inherited) this.turnQuestions.set(context, "color");
    return { context };
  }

  public learningTarget(): string | null {
    return !document.hidden && this.consent.checked && this.result?.visibility === "visible" ? this.learningId : null;
  }

  public invalidateLearningScope(): void {
    this.revokeLocalVisualLearning();
    this.rotateLocalLearningScope();
    this.revokeOwnerTextLearning();
    this.renderOwnerTextPermission();
  }

  public ownerTextLearningTarget(): string | null {
    const scope = this.ownerTextScope;
    return scope && this.ownerTextConsent.checked && this.canEnableOwnerText()
      && scope.session === this.ownerTextMemory?.session() ? scope.target : null;
  }

  public localVisualLearning(): { scope: string; visual: LocalSharedVisual } | null {
    const session = this.ownerTextMemory?.session();
    const objects = this.result?.objects;
    const seal = this.observationReceipt;
    if (!this.localVisualLearningEnabled || !session || !this.learningTarget() || !this.targetId || !seal || !objects?.length ||
        this.unresolvedTargetId === this.targetId || this.pending || this.preparation || this.capture) return null;
    if (this.localVisualScope?.session !== session) {
      this.revokeLocalVisualLearning();
      this.localVisualScope = { session, target: crypto.randomUUID() };
    }
    return {
      scope: this.localVisualScope.target,
      visual: {
        observation_id: this.targetId, observation_source: seal.source, receipt: seal.receipt, objects,
        ...(this.focusExplicitlySelected && this.focusedIndex !== null ? { selected_index: this.focusedIndex } : {}),
      },
    };
  }

  private revokeLocalVisualLearning(): void {
    const previous = this.localVisualScope;
    this.localVisualScope = null;
    if (!previous || !this.ownerTextMemory) return;
    void this.ownerTextMemory.revoke(previous.session, previous.target).catch(() => {});
  }

  public ownerTextLearningFocus(): "left" | "center" | "right" | null {
    if (!this.focusExplicitlySelected || this.focusedIndex === null ||
        this.unresolvedTargetId === this.targetId || !this.ownerTextLearningTarget()) return null;
    const objects = this.result?.objects ?? [];
    const position = objects[this.focusedIndex]?.position;
    return position && position !== "unknown" && uniqueRegionalFocus(objects, position) === this.focusedIndex
      ? position : null;
  }

  private rotateLocalLearningScope(): void {
    this.learningId = this.image ? crypto.randomUUID() : null;
  }

  private canEnableOwnerText(): boolean {
    const session = this.ownerTextMemory?.session();
    return Boolean(session && this.ownerTextAvailable && this.provider && this.targetId
      && this.result?.visibility === "visible" && !this.pending && !this.capture && !this.preparation
      && !document.hidden && this.ownerTextFailedSession !== session && this.ownerTextRevoking?.session !== session);
  }

  private revokeOwnerTextLearning(): void {
    const scope = this.ownerTextScope;
    this.ownerTextScope = null;
    this.ownerTextConsent.checked = false;
    if (!scope || !this.ownerTextMemory) return;
    this.ownerTextRevoking = scope;
    void this.ownerTextMemory.revoke(scope.session, scope.target).catch(() => {
      if (this.ownerTextRevoking === scope) this.ownerTextFailedSession = scope.session;
    }).finally(() => {
      if (this.ownerTextRevoking !== scope) return;
      this.ownerTextRevoking = null;
      if (!this.events.signal.aborted) this.renderOwnerTextPermission();
    });
  }

  private renderOwnerTextPermission(): void {
    // pagehide can run after this panel has been detached during navigation.
    if (!this.dialog.isConnected || this.events.signal.aborted) return;
    const session = this.ownerTextMemory?.session();
    this.ownerTextRow.hidden =
      !this.ownerTextAvailable || !this.provider || this.result?.visibility !== "visible";
    this.ownerTextConsent.disabled = !this.canEnableOwnerText();
    this.ownerTextStatus.textContent = session && this.ownerTextFailedSession === session
      ? "停止を確認できませんでした。新しい会話を始めるまで、この許可は使えません。"
      : session && this.ownerTextRevoking?.session === session ? "許可を解除しています…" : "";
    const hasDescription = !this.get("#vision-openai-row").hidden;
    const hasExternal = !this.externalRow.hidden || !this.ownerTextRow.hidden;
    this.permissions.hidden = (!hasDescription && !hasExternal) || Boolean(this.pending);
    const ownerTextAllowed = Boolean(session && this.ownerTextConsent.checked && this.ownerTextScope?.session === session);
    // The owner-text grant survives revoking the description. It permits
    // consideration for later turns, not a promise that anything was sent.
    this.get("#vision-options-label").textContent = !hasDescription ? "OpenAIで画像を読み取る"
      : ownerTextAllowed && !this.consent.checked ? "OpenAIでの発言整理を許可中"
      : hasExternal ? "この共有中の許可" : "会話の許可";
    this.updateConversationActions(ownerTextAllowed);
  }

  public get hasSharedStill(): boolean {
    return this.url !== null;
  }

  public markCommitted(context: TurnVisualContext | undefined): void {
    if (!context) {
      this.followUntil = 0;
      this.followTurns = 0;
      this.freshUntil = 0;
      this.topicQuestion = null;
      return;
    }
    if (!this.isCurrentVisible(context)) return;
    this.freshUntil = 0;
    this.topicQuestion = this.turnQuestions.get(context) ?? null;
    this.followTurns = context.follow_up ? this.followTurns + 1 : 0;
    this.followUntil = performance.now() + FOLLOW_UP_MS;
  }

  public isCurrent(context: TurnVisualContext | undefined): context is TurnVisualContext {
    return isCurrentObservation(context, this.targetId, this.result, this.focusedIndex,
      this.provider !== null && this.url !== null && this.consent.checked);
  }

  public isCurrentVisible(context: TurnVisualContext | undefined): context is TurnVisualContext {
    return this.isCurrent(context) && context.observation.visibility === "visible"
      && this.unresolvedTargetId !== context.target_id;
  }

  public showAttention(stage: HTMLElement, context: TurnVisualContext | undefined): SharedPoint | null {
    if (!this.readerUrl || !this.isCurrentVisible(context) || this.root.querySelector("dialog[open]") || document.hidden) return null;
    return this.reader.showGaze(stage, this.readerUrl, observedRegion(context));
  }

  public hideAttention(): void {
    this.reader.hideGaze();
  }

  public dispose(): void {
    this.events.abort();
    this.stopCamera.remove();
    this.invalidateAvailability();
    this.clear();
    this.close();
  }

  public cancelDisplayCapture(): void {
    if (!this.capture) return;
    this.capture.abort();
    this.capture = null;
    this.status.textContent = this.statusBeforeCapture;
    this.render();
  }

  private async captureDisplay(): Promise<void> {
    if (this.capture || this.pending || this.preparation || !this.dialog.open || document.hidden
      || typeof navigator.mediaDevices?.getDisplayMedia !== "function") return;
    const request = new AbortController();
    this.capture = request;
    this.statusBeforeCapture = this.status.textContent ?? INITIAL_STATUS;
    this.status.textContent = "取り込む画面やウィンドウを選んでね。";
    this.render();
    try {
      const image = await captureDisplayStill(request.signal);
      if (this.capture !== request) return;
      if (!this.dialog.open || document.hidden) {
        this.cancelDisplayCapture();
        return;
      }
      this.capture = null;
      await this.setImage(() => Promise.resolve(image), "display");
    } catch (error: unknown) {
      if (this.capture !== request) return;
      this.capture = null;
      this.status.textContent = error instanceof DOMException && (error.name === "NotAllowedError" || error.name === "AbortError")
        ? (this.image ? this.statusBeforeCapture : "画面の選択を取り消しました。")
        : "画面を取り込めませんでした。スクリーンショットを画像から選べます。";
      this.render();
    }
  }

  private async refreshAvailability(): Promise<void> {
    this.invalidateAvailability();
    if (this.events.signal.aborted || !this.dialog.open || document.hidden) return;
    this.render();
    const request = new AbortController();
    this.availability = request;
    try {
      const response = await fetch("/api/vision/status", { signal: request.signal, cache: "no-store" });
      const data: unknown = response.ok ? await response.json() : null;
      if (this.availability !== request || !this.dialog.open || document.hidden) return;
      this.externalConfigured = typeof data === "object" && data !== null
        && "external_configured" in data && data.external_configured === true;
    } catch {
      if (this.availability !== request || !this.dialog.open || document.hidden) return;
      this.externalConfigured = false;
    }
    this.availability = null;
    this.render();
  }

  private async analyze(source: AnalysisSource, submit?: PendingQuestion): Promise<void> {
    const external = source === "external";
    const image = this.image;
    if (!image || this.pending || this.capture || !this.dialog.open || document.hidden
      || (external && !this.externalConfigured)) return;
    if (external && (!this.externalConsent.checked || !this.externalRow.open || !this.permissions.open)) return;
    const request = { controller: new AbortController(), source };
    const fromButton = !!submit || document.activeElement === (external ? this.externalObserve : this.observe);
    const cancel = this.get("#vision-cancel-observe");
    this.pending = request;
    if (!this.question) this.askOnSend = false;
    this.permissions.open = false;
    const canAccept = (): boolean => this.pending === request && this.dialog.open && !document.hidden;
    if (this.result) this.rotateTarget();
    this.rotateLocalLearningScope();
    this.result = null;
    this.resultSource = null;
    this.observationReceipt = null;
    this.focusedIndex = null;
    this.followUntil = 0;
    this.followTurns = 0;
    this.consent.checked = false;
    this.externalConsent.checked = false;
    this.status.textContent = external ? "OpenAIで画像を読み取り中…" : "端末で画像を読み取り中…";
    this.render();
    if (fromButton) cancel.focus();
    try {
      const headers: Record<string, string> = { "Content-Type": "image/jpeg" };
      if (external) headers["X-Image-Consent"] = "explicit-v1";
      const response = await fetch(external ? "/api/vision/observe/external" : "/api/vision/observe", {
        method: "POST", headers, body: image, signal: request.controller.signal,
      });
      if (!canAccept()) return;
      if (!response.ok) {
        const error = external ? await response.json().catch(() => null) : null;
        if (!canAccept()) return;
        const detail = error?.detail;
        const hint = detail?.code === "vision_quota" ? "個人APIの残高か支出上限を確認してください。"
          : detail?.code === "vision_rate_limit" ? "送信頻度の上限です。少し待ってから試してください。"
          : detail?.code === "vision_authentication" ? "個人ProjectのキーとIDを確認してください。"
          : ["vision_permissions", "vision_model_unavailable"].includes(detail?.code) ? "個人Projectのモデルと権限を確認してください。"
          : null;
        this.status.textContent = hint ?? (response.status === 429 ? "OpenAIの画像確認が今日の回数上限に達しました。ローカルで確認できます。"
          : response.status === 503 ? (external ? "OpenAIで確認できませんでした。ローカルでも確認できます。"
            : "ローカルの画像認識が使えません。Ollamaと起動設定を確認してください。")
          : response.status === 504 ? "画像認識の待ち時間を超えました。"
          : response.status === 409 ? "別のローカル処理が実行中です。少し待って試してください。"
          : response.status === 422 ? "画像を読み込めませんでした。取り直すか、別の画像を選んでね。"
          : "画像を確認できませんでした。");
        return;
      }
      const value: unknown = await response.json();
      if (!canAccept()) return;
      this.result = parseObservation(value);
      this.externalRow.open = false;
      this.resultSource = this.result ? source : null;
      const receipt = response.headers.get("X-Adaptive-Vision-Receipt");
      this.observationReceipt = this.result?.visibility === "visible" && receipt &&
        /^[0-9]{1,15}-[a-f0-9]{16}\.[a-f0-9]{64}$/u.test(receipt)
        ? { source, receipt } : null;
      this.freshUntil = this.result ? performance.now() + FOLLOW_UP_MS : 0;
      const description = !this.result ? "画像の確認結果を読み取れませんでした。"
        : this.result.visibility === "unclear" ? "画像をはっきり判別できませんでした。見せたい部分を大きくして、もう一度試してね。"
        : this.result.description;
      this.status.textContent = external && this.result ? "OpenAIで確認：" + description : description;
    } catch {
      if (canAccept()) this.status.textContent = "画像認識へ接続できませんでした。";
    } finally {
      if (this.pending === request) {
        if (canAccept()) {
          const moveToResult = document.activeElement === cancel;
          this.pending = null;
          this.render();
          // Consent for local reading + conversation never authorizes OpenAI
          // transmission. Stop for review on failure, ambiguity or a new target.
          if (submit && this.question === submit && submit.provider !== "openai"
            && source === "local" && this.result?.visibility === "visible") this.resumeQuestion(true);
          else if (moveToResult) this.status.focus();
        } else this.abortAnalysis("画像の確認を中止しました。");
      }
    }
  }

  private rotateTarget(invalidateLearning = true): void {
    this.question = null;
    this.revokeLocalVisualLearning();
    this.decision.clear();
    if (invalidateLearning) {
      this.focusExplicitlySelected = false;
      this.revokeOwnerTextLearning();
    }
    this.targetId = crypto.randomUUID();
    this.unresolvedTargetId = null;
    this.followUntil = 0;
    this.followTurns = 0;
    this.freshUntil = 0;
    this.topicQuestion = null;
    this.hideAttention();
    this.onTargetChange(null);
  }

  private abortAnalysis(message: string): void {
    const request = this.pending;
    if (!request) return;
    this.pending = null;
    request.controller.abort();
    this.status.textContent = message + (request.source === "external" ? "送信済みの画像は取り消せません。" : "");
  }

  private invalidateAvailability(): void {
    this.availability?.abort();
    this.availability = null;
    this.externalConfigured = false;
    this.externalConsent.checked = false;
    this.externalRow.open = false;
  }

  private cancelUnfinished(): void {
    this.question = null;
    this.get<HTMLDetailsElement>("#vision-scope").open = false;
    this.decision.close();
    this.get<HTMLDetailsElement>(".vision-quote").open = false;
    this.cancelDisplayCapture();
    this.abortAnalysis("画像の確認を中止しました。");
    this.invalidateAvailability();
    if (this.preparation) this.clear();
    else this.render();
  }

  private updateConversationActions(ownerTextAllowed: boolean): void {
    const use = Boolean(this.result && this.provider && this.consent.checked);
    const ready = Boolean(this.result && this.provider);
    const chat = this.get<HTMLButtonElement>("#vision-chat-return");
    this.get("#vision-conversation").hidden = !ready;
    chat.hidden = !ready;
    chat.disabled = Boolean(this.capture || this.pending || this.preparation);
    this.get("#vision-decline-use").hidden = use || !this.question;
    this.dialog.toggleAttribute("data-allowed", use);
    const localChoice = this.localVisualLearningEnabled && this.observationReceipt && this.result?.objects?.length
      && this.unresolvedTargetId !== this.targetId;
    this.get("#vision-chat-return span").textContent = this.question
      ? this.provider === "openai" ? "説明と質問をOpenAIに送る"
      : this.result?.visibility === "unclear" ? "読み取れなかったことを伝える" : "この画像で質問する"
      : use ? "会話に戻る"
      : this.provider === "openai" ? "説明をOpenAIに送って話す"
      : this.result?.visibility === "unclear" ? "読み取れなかったことを伝える" : "この画像で話す";
    const external = this.provider === "openai";
    const sent = this.resultSource === "external";
    const useNote = external
      ? (use ? "" : "説明の送信はオフです。許可すると、") +
        "この共有中、画像の質問と説明をOpenAIに送ります。" + (sent ? "画像は再送しません。" : "画像は送りません。")
      : "この共有中、画像について話すときに説明を端末内で使います。";
    const choice = localChoice ? "選択と理由は端末で自動記憶の対象になります。" : "";
    this.get("#vision-use-note").textContent = useNote + choice;
    this.get("#vision-description-note").textContent = (external
      ? "質問と説明をOpenAIへ" + (sent ? "（再送なし）" : "（画像なし）")
      : "この共有中、説明を端末内で使います。") + choice;
    this.get("#vision-owner-text-mode").textContent = ownerTextAllowed && use && localChoice
      ? "許可中ですが、今は端末での整理を優先します。" : "";
    const source = this.source === "display" ? "画面の静止画" : this.source === "camera" ? "カメラの静止画" : "画像";
    const target = this.focusedIndex === null ? null : observedObjectLabels(this.result?.objects ?? [])[this.focusedIndex] ?? null;
    this.reader.describe(source, use, this.result?.visibility, this.provider === "openai",
      this.resultSource === "external", target, ownerTextAllowed);
  }

  private explainObservation(): void {
    const view = this.result;
    const scope = this.get<HTMLDetailsElement>("#vision-scope");
    scope.hidden = !view;
    this.status.toggleAttribute("data-observation", view?.visibility === "visible"
      && this.status.textContent === (this.resultSource === "external" ? "OpenAIで確認：" : "") + view.description);
    if (!view) scope.open = false;
    this.get("#vision-scope > summary").textContent =
      this.provider === "openai" ? "送る説明を見る" : "読み取った内容";
    this.get("#vision-scope-summary").textContent = view?.description ?? "";
    const region = { left: "左", right: "右", center: "中央", unknown: "位置不明" };
    const kinds = { text: "文字", layout: "配置", relationship: "関係" };
    const lines = [
      ...(view?.objects ?? []).map((item, i) =>
        `${region[item.position]}：${item.label}（${item.color || "色不明"}）${i === this.focusedIndex ? "・選択中" : ""}`),
      ...(view?.details ?? []).map(item => `${region[item.region]}・${kinds[item.kind]}：${item.detail}`),
    ];
    this.get("#vision-scope-items").replaceChildren(...lines.map(line => {
      const li = document.createElement("li");
      li.textContent = line;
      return li;
    }));
  }

  private render(): void {
    this.reader.update(this.readerUrl);
    this.preview.hidden = this.url === null;
    if (this.url) this.preview.src = this.url;
    else this.preview.removeAttribute("src");
    this.get("#vision-options-icon").hidden = !this.url;
    this.preview.alt = this.source === "display" ? "共有した画面の静止画" : "共有する画像";
    this.get("#vision-current").hidden = this.source === null;
    this.dialog.toggleAttribute("data-read", Boolean(this.result));
    this.dialog.toggleAttribute("data-pending", Boolean(this.pending || this.capture || this.preparation));
    this.get("#vision-title").textContent = !this.source ? "しずくに見せる"
      : this.question ? (this.result && this.provider === "openai" ? "説明を会話に使いますか？" : "画像と一緒に質問")
      : "共有の設定";
    const sourcesTitle = this.get("#vision-replace-title");
    if (sourcesTitle.hidden !== (this.source === null)) {
      sourcesTitle.hidden = this.source === null;
      this.get<HTMLDetailsElement>(".vision-sources").open = sourcesTitle.hidden;
    }
    this.clearButton.hidden = this.source === null;
    this.clearButton.textContent = this.result ? "共有を終了" : "外す";
    this.get("#vision-current-source").textContent = this.source === "display" ? "画面から選んだ1枚"
      : this.source === "camera" ? "カメラの静止画" : this.source === "file" ? "選んだ画像" : "";
    const busy = this.pending !== null || this.capture !== null || this.preparation !== null;
    const asking = Boolean(this.question && !this.result);
    this.dialog.toggleAttribute("data-asking", Boolean(this.question));
    this.get("#vision-question").hidden = !asking || busy;
    this.get("#vision-question-use").textContent = this.provider === "openai"
      ? "まずこの端末で読み取ります。OpenAIに送る説明は次に確認できます。"
      : "この端末で画像を読み取り、この会話に説明を使います。画像と説明は外部に送りません。" +
        (this.localVisualLearningEnabled ? " 選択と理由は端末内で自動記憶の対象になります。" : "");
    this.get("#vision-question-confirm").textContent = this.provider === "openai" ? "端末で読み取る" : "読み取って質問する";
    this.status.hidden = Boolean(asking && this.status.textContent === ATTACHED_STATUS);
    this.display.disabled = busy;
    this.observe.disabled = this.image === null || busy;
    this.observe.hidden = this.pending !== null || Boolean(this.question);
    this.observe.textContent = this.result ? "再読み取り" : "端末で画像を読み取る";
    this.observe.setAttribute("aria-label", this.result ? "端末で画像を読み取る（再読み取り）" : "端末で画像を読み取る");
    this.get("#vision-cancel-observe").hidden = this.pending === null;
    this.observe.classList.toggle("vision-primary", !this.result);
    this.observe.classList.toggle("vision-secondary", Boolean(this.result));
    this.externalRow.hidden = !this.externalConfigured || this.image === null;
    if (!this.result || this.externalRow.hidden) this.externalRow.open = !this.result && !this.externalRow.hidden;
    this.externalConsent.disabled = busy;
    this.externalObserve.disabled = this.image === null || !this.externalConsent.checked || busy;
    this.clearButton.disabled = this.source === null;
    const read = this.get<HTMLButtonElement>("#vision-open-reader");
    read.hidden = !this.readerUrl || Boolean(this.question) || Boolean(this.pending);
    read.disabled = busy;
    const conversationExplanation = this.get("#vision-openai-row");
    conversationExplanation.hidden = this.provider === null || this.result === null;
    this.get("#vision-use-label").textContent = this.provider === "openai"
      ? "説明を会話に使う" : "確認した説明をこの会話に使う";
    this.explainObservation();
    this.renderOwnerTextPermission();
    const objects = this.result?.objects ?? [];
    this.get("#vision-focus-row").hidden = objects.length === 0;
    this.get("#vision-target").hidden = conversationExplanation.hidden && objects.length === 0;
    this.focus.replaceChildren(new Option("画像全体", ""),
      ...observedObjectLabels(objects).map((label, index) => new Option(label, String(index))));
    this.focus.value = this.focusedIndex === null ? "" : String(this.focusedIndex);
    this.open.toggleAttribute("data-camera-active", this.cameraActive);
    this.open.title = this.cameraActive ? "カメラを使用中・共有設定" : this.image ? "画像の使い方と対象" : "画像・資料を見せる";
    const shareLabel = this.cameraActive ? "カメラ中" : this.image ? "画像の共有設定" : "見せる";
    this.get("#vision-open-label").textContent = shareLabel;
    this.open.setAttribute("aria-label", shareLabel);
  }

  private get<T extends HTMLElement>(selector: string): T {
    const el = this.root.querySelector<T>(selector);
    if (!el) throw new Error("Missing vision element: " + selector);
    return el;
  }
}
