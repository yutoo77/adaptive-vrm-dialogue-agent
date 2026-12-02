import type { DialogueProviderName, ObservedObject, SharedDecisionDraft, TurnVisualContext, VisualDetail, VisualObservation } from "../dialogue/types";
import { captureDisplayStill, normalizeStill } from "./DisplayStillCapture";
import { SharedDecisionReview } from "./SharedDecisionReview";
import { isHistoricalStillComparison } from "./sharedDecision";
import {
  isColorQuestion, isCurrentObservation, isEllipticalRegionQuestion, isVisualTopicEnd, observedObjectLabels,
  observedRegion, projectedAttention, uniqueRegionalFocus, visualRegionReference, visualUtterance,
} from "./sharedFocus";
import "./sharedFocus.css";

export type ImageSource = "file" | "camera" | "display";
type AnalysisSource = "local" | "external";
const INITIAL_STATUS = "確認した画像の説明を「この画像について」で使えます。";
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
  private readonly externalRow: HTMLElement;
  private readonly clearButton: HTMLButtonElement;
  private readonly consent: HTMLInputElement;
  private readonly preview: HTMLImageElement;
  private readonly thumbnail: HTMLImageElement;
  private readonly open: HTMLButtonElement;
  private readonly focus: HTMLSelectElement;
  private readonly decision: SharedDecisionReview;
  private provider: DialogueProviderName | null = null;
  private source: ImageSource | null = null;
  private image: Blob | null = null;
  private url: string | null = null;
  private result: VisualObservation | null = null;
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
  private followUntil = 0;
  private followTurns = 0;
  private freshUntil = 0;
  private topicQuestion: "color" | null = null;
  private readonly turnQuestions = new WeakMap<TurnVisualContext, "color">();
  private readonly scenePreview = document.createElement("figure");
  private readonly sceneImage = document.createElement("img");

  public constructor(
    private readonly root: HTMLElement, private readonly onTargetChange: (source: ImageSource | null) => void,
    remember: (draft: SharedDecisionDraft) => Promise<boolean | null>,
  ) {
    this.scenePreview.className = "shared-focus";
    this.scenePreview.setAttribute("aria-hidden", "true");
    this.sceneImage.alt = "";
    this.scenePreview.append(this.sceneImage);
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
    this.preview = this.get("#vision-preview");
    this.thumbnail = this.get("#vision-thumbnail");
    this.open = this.get("#vision-open");
    this.focus = this.get("#vision-focus");
    const signal = this.events.signal;
    this.decision = new SharedDecisionReview(root, signal, remember);
    this.open.addEventListener("click", () => {
      this.dialog.showModal();
      void this.refreshAvailability();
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
      } else if (this.dialog.open) void this.refreshAvailability();
    }, { signal });
    this.display.addEventListener("click", () => { void this.captureDisplay(); }, { signal });
    this.file.addEventListener("change", () => {
      const selected = this.file.files?.item(0);
      this.file.value = "";
      if (selected) void this.select(selected, "file");
    }, { signal });
    this.observe.addEventListener("click", () => { void this.analyze("local"); }, { signal });
    this.externalObserve.addEventListener("click", () => { void this.analyze("external"); }, { signal });
    this.externalConsent.addEventListener("change", () => this.render(), { signal });
    this.consent.addEventListener("change", () => {
      if (this.targetId && !this.consent.checked) this.rotateTarget();
      else if (this.result && this.consent.checked) this.freshUntil = performance.now() + FOLLOW_UP_MS;
    }, { signal });
    this.clearButton.addEventListener("click", () => this.clear(), { signal });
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

  public setProvider(provider: DialogueProviderName | null): void {
    if (provider !== this.provider) {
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
    this.render();
  }

  public setDecisionAvailable(available: boolean): void {
    this.decision.setReady(available);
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

  private async setImage(prepare: (signal: AbortSignal) => Promise<Blob>, source: ImageSource): Promise<void> {
    if (this.events.signal.aborted) return;
    this.clear();
    this.source = source;
    const request = new AbortController();
    this.preparation = request;
    this.status.textContent = "画像を準備中…";
    this.render();
    try {
      const image = await prepare(request.signal);
      if (this.preparation !== request || request.signal.aborted) return;
      this.image = image;
      this.targetId = crypto.randomUUID();
      this.url = URL.createObjectURL(image);
      this.status.textContent = source === "display" ? "画面を1枚取り込みました。送る前に内容を確認してね。"
        : "画像を確認してから「この画像について」と話しかけてね。";
      this.onTargetChange(source);
    } catch {
      if (this.preparation !== request) return;
      this.source = null;
      this.status.textContent = "画像を読み込めませんでした。形式とサイズを確認してください。";
    } finally {
      if (this.preparation === request) {
        this.preparation = null;
        this.render();
      }
    }
  }

  public clearCameraTarget(): void {
    if (this.source === "camera") this.clear();
  }

  public clear(): void {
    const hadTarget = this.source !== null;
    this.preparation?.abort();
    this.preparation = null;
    this.cancelDisplayCapture();
    const externalRequest = this.pending?.source === "external";
    this.pending?.controller.abort();
    this.pending = null;
    this.hideAttention();
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = null;
    this.image = null;
    this.decision.clear();
    this.source = null;
    this.result = null;
    this.targetId = null;
    this.unresolvedTargetId = null;
    this.focusedIndex = null;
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
    if (!this.result || !this.provider || !this.targetId) return {};
    if (isVisualTopicEnd(message)) {
      this.freshUntil = 0;
      this.followUntil = 0;
      this.followTurns = 0;
      this.topicQuestion = null;
      this.decision.clear();
      return {};
    }
    const region = visualRegionReference(message);
    const now = performance.now();
    const comparison = isHistoricalStillComparison(message) && now < Math.max(this.freshUntil, this.followUntil);
    const explicit = REFER_IMAGE.test(visualUtterance(message)) || region?.qualified === true || comparison;
    const followUp = !explicit && now < this.followUntil && this.followTurns < 3
      && (region !== null || FOLLOW_UP.test(visualUtterance(message)));
    const color = isColorQuestion(message);
    // A current confirmed still is enough for a clear first directional colour question, not a bare 「左は？」.
    const first = !explicit && !followUp && Boolean(region && color && now < this.freshUntil);
    if (!explicit && !followUp && !first) return {};
    if (this.provider === "openai" && !this.consent.checked) return { unavailable: true };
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
      this.provider !== null && this.url !== null && (this.provider !== "openai" || this.consent.checked));
  }

  public isCurrentVisible(context: TurnVisualContext | undefined): context is TurnVisualContext {
    return this.isCurrent(context) && context.observation.visibility === "visible"
      && this.unresolvedTargetId !== context.target_id;
  }

  public showAttention(stage: HTMLElement, context: TurnVisualContext | undefined): { x: number; y: number } | null {
    if (!this.url || !this.isCurrentVisible(context) || document.hidden) return null;
    const region = observedRegion(context);
    this.scenePreview.dataset["region"] = region ?? "image";
    const { naturalWidth, naturalHeight } = this.preview;
    if (this.preview.currentSrc !== this.url || !(naturalWidth > 0 && naturalHeight > 0)) return null;
    this.scenePreview.style.setProperty("--shared-focus-ratio", String(naturalWidth / naturalHeight));
    if (this.sceneImage.getAttribute("src") !== this.url) this.sceneImage.src = this.url;
    if (this.scenePreview.parentElement !== stage) stage.append(this.scenePreview);
    const projected = projectedAttention(this.scenePreview.getBoundingClientRect(), stage.getBoundingClientRect(), region);
    if (!projected) this.hideAttention();
    return projected;
  }

  public hideAttention(): void {
    this.scenePreview.remove();
    this.sceneImage.removeAttribute("src");
    this.scenePreview.style.removeProperty("--shared-focus-ratio");
  }

  public dispose(): void {
    this.events.abort();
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

  private async analyze(source: AnalysisSource): Promise<void> {
    const external = source === "external";
    const image = this.image;
    if (!image || this.pending || this.capture || !this.dialog.open || document.hidden
      || (external && !this.externalConfigured)) return;
    if (external && !this.externalConsent.checked) return;
    const request = { controller: new AbortController(), source };
    this.pending = request;
    const canAccept = (): boolean => this.pending === request && this.dialog.open && !document.hidden;
    if (this.result) this.rotateTarget();
    this.result = null;
    this.focusedIndex = null;
    this.followUntil = 0;
    this.followTurns = 0;
    this.consent.checked = false;
    this.externalConsent.checked = false;
    this.status.textContent = external ? "OpenAIで画像を確認中…" : "ローカルで画像を確認中…";
    this.render();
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
          this.pending = null;
          this.render();
        } else this.abortAnalysis("画像の確認を中止しました。");
      }
    }
  }

  private rotateTarget(): void {
    this.decision.clear();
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
  }

  private cancelUnfinished(): void {
    this.decision.close();
    this.cancelDisplayCapture();
    this.abortAnalysis("画像の確認を中止しました。");
    this.invalidateAvailability();
    if (this.preparation) this.clear();
    else this.render();
  }

  private render(): void {
    for (const element of [this.preview, this.thumbnail]) {
      element.hidden = this.url === null;
      if (this.url) element.src = this.url;
      else element.removeAttribute("src");
    }
    this.preview.alt = this.source === "display" ? "共有した画面の静止画" : "共有する画像";
    const busy = this.pending !== null || this.capture !== null || this.preparation !== null;
    this.display.disabled = busy;
    this.observe.disabled = this.image === null || busy;
    this.externalRow.hidden = !this.externalConfigured || this.image === null;
    this.externalConsent.disabled = busy;
    this.externalObserve.disabled = this.image === null || !this.externalConsent.checked || busy;
    this.clearButton.disabled = this.source === null;
    this.get("#vision-openai-row").hidden = this.provider !== "openai" || this.result === null;
    const objects = this.result?.objects ?? [];
    this.get("#vision-focus-row").hidden = objects.length === 0;
    this.focus.replaceChildren(new Option("画像全体", ""),
      ...observedObjectLabels(objects).map((label, index) => new Option(label, String(index))));
    this.focus.value = this.focusedIndex === null ? "" : String(this.focusedIndex);
    this.get("#vision-open-label").textContent = this.cameraActive ? "カメラ中" : this.image ? "共有中" : "見せる";
  }

  private get<T extends HTMLElement>(selector: string): T {
    const el = this.root.querySelector<T>(selector);
    if (!el) throw new Error("Missing vision element: " + selector);
    return el;
  }
}
