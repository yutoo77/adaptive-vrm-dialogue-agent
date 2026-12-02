import type {
  AIContextTrace,
  DialogueOptions,
  DialoguePurpose,
  MemoryCandidate,
  ResponseStyle,
} from "../dialogue/types";

const PURPOSE_LABEL: Record<DialoguePurpose, string> = {
  general: "一般", learning: "学習", consultation: "相談", casual: "雑談", development: "開発",
};
const STYLE_LABEL: Record<ResponseStyle, string> = {
  balanced: "ふつう", concise: "短め", detailed: "詳しく", beginner: "やさしく",
};
const RETRIEVAL_LABEL: Record<AIContextTrace["retrieval"], string> = {
  off: "使わない", lexical: "文字の一致", hybrid: "意味と文字の一致",
};

interface AppliedDialoguePanelActions {
  readonly setOptions: (options: DialogueOptions) => void;
  readonly approve: (candidate: MemoryCandidate, content: string, replacementId?: string) => void;
}

/** Settings only: the dialogue scene never renders candidate or tool payloads. */
export class AppliedDialoguePanel {
  private candidate: MemoryCandidate | null = null;
  private trace: AIContextTrace | null = null;

  public constructor(
    private readonly root: HTMLElement,
    private readonly actions: AppliedDialoguePanelActions,
    signal: AbortSignal,
  ) {
    this.required("#applied-dialogue-options").addEventListener("change", () => {
      this.actions.setOptions({
        use_persistent_memory: this.checked("#use-persistent-memory"),
        suggest_memory: this.checked("#suggest-memory"),
        adaptive_context: this.checked("#adaptive-context"),
        learning_tools: this.checked("#learning-tools"),
      });
    }, { signal });
    this.required("#memory-candidate-target").addEventListener("change", () => this.renderReplacement(), { signal });
    this.required("#memory-candidate-form").addEventListener("submit", (event) => {
      event.preventDefault();
      if (!this.candidate) return;
      const target = this.required<HTMLSelectElement>("#memory-candidate-target").value;
      const content = this.required<HTMLTextAreaElement>("#memory-candidate-content").value;
      this.actions.approve(this.candidate, content, target || undefined);
    }, { signal });
    this.required("#memory-candidate-reject").addEventListener("click", () => this.setCandidate(null), { signal });
  }

  public setCandidate(candidate: MemoryCandidate | null): void {
    this.candidate = candidate;
    const review = this.required("#memory-candidate-review");
    if (!candidate && review.contains(document.activeElement)) {
      this.required("#settings-memory").focus();
    }
    review.hidden = !candidate;
    this.required<HTMLTextAreaElement>("#memory-candidate-content").value = candidate?.content ?? "";
    const replacement = this.required("#memory-candidate-replacement");
    replacement.hidden = !candidate?.conflicts.length;
    const target = this.required<HTMLSelectElement>("#memory-candidate-target");
    target.replaceChildren(new Option("新しい記憶にする", ""));
    candidate?.conflicts.forEach(({ id, content }) => {
      target.add(new Option(`更新：${content.slice(0, 40)}${content.length > 40 ? "…" : ""}`, id));
    });
    this.required("#memory-candidate-note").textContent = candidate?.duplicate
      ? "同じ内容がすでにあります。編集して保存するか、候補を閉じられます。"
      : candidate?.conflicts.length
        ? "同じ種類の記憶があります。新たに保存するか、置き換える記憶を選んでください。"
        : "内容を確認してから保存できます。";
    this.renderReplacement();
    this.setError(null);
  }

  public reviewed(candidate: MemoryCandidate): void {
    if (this.candidate === candidate) this.setCandidate(null);
  }

  public setBusy(disabled: boolean): void {
    this.required<HTMLFieldSetElement>("#applied-dialogue-options").disabled = disabled;
    this.root.querySelectorAll<HTMLInputElement | HTMLButtonElement | HTMLTextAreaElement | HTMLSelectElement>(
      "#memory-candidate-form textarea, #memory-candidate-form select, #memory-candidate-form button",
    ).forEach((control) => { control.disabled = disabled; });
  }

  public setProvider(provider: string | undefined): void {
    this.required("#applied-openai-note").hidden = provider !== "openai";
  }

  public setError(message: string | null): void {
    const error = this.required("#memory-operation-error");
    error.hidden = !message;
    error.textContent = message;
  }

  public setTrace(trace: AIContextTrace | null): void {
    this.trace = trace;
    const panel = this.required("#applied-context-trace");
    const summary = document.createElement("p");
    summary.className = "persistent-memory-note";
    panel.replaceChildren(summary);
    this.refreshReferences();
    if (!trace) {
      summary.textContent = "対話が終わると表示します。";
      return;
    }
    summary.textContent = `目的：${PURPOSE_LABEL[trace.purpose]} ／ 話し方：${STYLE_LABEL[trace.effective_style]}`;
    const details = document.createElement("p");
    details.className = "persistent-memory-note";
    details.textContent = `記憶検索：${RETRIEVAL_LABEL[trace.retrieval]} ／ 資料検索：${trace.tools.calls}回（${toolStatusLabel(trace.tools.status)}） ／ 入力：${trace.input_chars}文字`;
    if (trace.retrieval_mode === "recent_referent") details.textContent += " ／ 直前の話題で補完";
    if (trace.retrieval_mode === "semantic_referent") details.textContent += " ／ 会話中の話題で再検索";
    if (trace.retrieval_mode === "no_retrieval") details.textContent += " ／ 今回は検索しない";
    if (trace.retrieved_memory_refs) {
      details.textContent += ` ／ 記憶候補 ${trace.retrieved_memory_refs.length}件・入力 ${trace.memory_refs.length}件`;
    }
    if (trace.retrieval_selection === "ambiguous") details.textContent += " ／ 対象を特定できず";
    panel.append(details);
    if (trace.model_run) {
      const run = trace.model_run;
      const line = document.createElement("p");
      line.className = "persistent-memory-note";
      const tokens = run.input_tokens !== null && run.output_tokens !== null
        ? ` ／ 入出力 ${run.input_tokens} / ${run.output_tokens}トークン` : "";
      const cost = run.estimated_usd !== null ? ` ／ 推定 $${run.estimated_usd.toFixed(6)}` : "";
      line.textContent = `対話：${run.model} ／ ${run.calls}回・${run.elapsed_ms} ms${tokens}${cost}`;
      if (trace.depth_route === "explicit_complexity") line.textContent += " ／ 上位モデルを使用";
      if (trace.depth_route === "daily_budget") line.textContent += " ／ 日次上限のため通常モデル";
      details.after(line);
    }
    if (trace.memory_refs.length) {
      const disclaimer = document.createElement("p");
      disclaimer.className = "persistent-memory-note";
      disclaimer.textContent = "応答の入力に含めた記憶です。回答が実際に参照したかは分かりません。";
      const refs = document.createElement("ul");
      trace.memory_refs.forEach(({ id, score }) => {
        const item = document.createElement("li");
        item.textContent = `記憶 #${shortMemoryId(id)}（関連度 ${score.toFixed(3)}）`;
        refs.append(item);
      });
      panel.append(disclaimer, refs);
    }
  }

  public refreshReferences(): void {
    const referencedIds = new Set(this.trace?.memory_refs.map(({ id }) => id));
    this.root.querySelectorAll<HTMLElement>("[data-memory-reference]").forEach((label) => {
      const id = label.dataset["memoryReference"] ?? "";
      label.textContent = referencedIds.has(id) ? `直前の入力に使用 #${shortMemoryId(id)}` : "";
      label.hidden = !referencedIds.has(id);
    });
  }

  private renderReplacement(): void {
    const target = this.required<HTMLSelectElement>("#memory-candidate-target").value;
    const current = this.candidate?.conflicts.find(({ id }) => id === target);
    const previous = this.required("#memory-candidate-previous");
    previous.hidden = !current;
    previous.textContent = current ? `更新前：${current.content}` : "";
    this.required("#memory-candidate-approve").textContent = current ? "更新を承認" : "承認して保存";
  }

  private checked(selector: string): boolean {
    return this.required<HTMLInputElement>(selector).checked;
  }

  private required<T extends HTMLElement = HTMLElement>(selector: string): T {
    const element = this.root.querySelector<T>(selector);
    if (!element) throw new Error(`Missing applied dialogue element: ${selector}`);
    return element;
  }
}

function shortMemoryId(id: string): string {
  return id.slice(0, 12);
}

function toolStatusLabel(status: string): string {
  if (["off", "disabled"].includes(status)) return "未使用";
  if (["skipped", "not_requested", "direct", "not_needed"].includes(status)) return "資料は不要";
  if (["success", "used", "completed"].includes(status)) return "完了";
  if (status === "limit_reached") return "上限まで実行";
  if (status === "no_match") return "該当なし";
  if (status === "timeout") return "時間切れ";
  return "未完了";
}
