import type { ProactiveOffer, ProactiveUpdate } from "./types";

export const isInitiativeToken = (value: unknown): value is string =>
  typeof value === "string" && /^[a-f0-9]{32}$/u.test(value);

const EVERYDAY_LINES = new Set([
  "よかったら、今日ちょっと心に残ったこと、ひとつ聞かせてくれる？",
  "ひと息つける時間、いいね。今はゆっくり話そうか？",
]);
export const QUIET_GAP_MS = 30_000;
const DIRECTIVE = /入力して|押して|クリック|ログイン|送信して|教えてください|答えてください|今すぐ|必ず|しなさい/u;

export function isModernInitiativeLine(value: unknown): value is string {
  if (typeof value !== "string" || value.trim() !== value) return false;
  const length = [...value].length;
  const line = value.normalize("NFKC");
  return length >= 6 && length <= 76 && !/(?:https?:|www\.|[@#<>]|\p{Nd}|\p{C})/iu.test(line) && !DIRECTIVE.test(line);
}

const isPreviewQuestion = (value: unknown, label: string): value is string => {
  if (typeof value !== "string" || !/^[ぁ-ヿ一-龯㐀-䶿々a-zA-Z0-9 「」『』、…・（）()]{6,75}[?？]$/u.test(value)
    || DIRECTIVE.test(value)) return false;
  const question = value.normalize("NFKC").replace(/^(?:よかったら|もしよければ|よければ)、/u, "");
  const anchor = label.normalize("NFKC");
  return [`「${anchor}」`, anchor].some((prefix) =>
    question.startsWith(prefix) && /^(?:は|の|について|、)/u.test(question.slice(prefix.length)));
};

export function parseProactiveUpdate(value: unknown): ProactiveUpdate | null {
  if (!value || typeof value !== "object") return null;
  const state = value as Record<string, unknown>;
  if (state.action === "pending" && isInitiativeToken(state.plan_offer)) {
    if (state.reason === "model_pending") {
      const pending = { action: "pending", reason: "model_pending", plan_offer: state.plan_offer } as const;
      if (state.quiet_gap === true && state.retry_after_ms == null) return { ...pending, quiet_gap: true };
      if (state.quiet_gap === true && typeof state.retry_after_ms === "number" && Number.isSafeInteger(state.retry_after_ms)
        && state.retry_after_ms > 0 && state.retry_after_ms <= QUIET_GAP_MS) {
        return { ...pending, quiet_gap: true, retry_after_ms: state.retry_after_ms };
      }
      return state.quiet_gap !== true && state.retry_after_ms == null ? pending : null;
    }
    if (state.reason === "model_later" && typeof state.retry_after_ms === "number"
      && Number.isSafeInteger(state.retry_after_ms) && state.retry_after_ms > 0 && state.retry_after_ms <= 12_000) {
      return { action: "pending", reason: "model_later", plan_offer: state.plan_offer, retry_after_ms: state.retry_after_ms };
    }
  }
  const verify = state.verify_display === true;
  const display = isInitiativeToken(state.display_offer) ? state.display_offer : null;
  const speech = isInitiativeToken(state.speech_offer) ? state.speech_offer : null;
  if (state.action === "suggest" && state.reason === "everyday" && state.label === "ひとこと"
    && (state.presentation === "visible" || verify)) {
    if (verify && (display || speech)) return {
      action: "suggest", reason: "everyday", label: "ひとこと", presentation: "visible", verify_display: true,
      ...(display ? { display_offer: display } : {}), ...(speech ? { speech_offer: speech } : {}),
    };
    if (!verify && typeof state.preview === "string" && EVERYDAY_LINES.has(state.preview) && display) {
      return { action: "suggest", reason: "everyday", label: "ひとこと", preview: state.preview,
        presentation: "visible", display_offer: display, ...(speech ? { speech_offer: speech } : {}) };
    }
  }
  if (state.action !== "suggest" || state.reason !== "related_goal" || !isInitiativeToken(state.memory_id)
    || typeof state.revision !== "number" || !Number.isSafeInteger(state.revision) || state.revision < 1
    || typeof state.label !== "string" || !state.label.trim() || state.label.length > 64) return null;
  const intent = state.intent;
  const hasIntent = intent === "continue_topic" || intent === "check_in" || intent === "plan_next_step";
  const presentation = state.presentation;
  const hasPresentation = hasIntent &&
    (presentation === "prepared" || presentation === "visible" || presentation === "deferred");
  const isPrepared = hasPresentation && presentation === "prepared";
  const textOnly = isPrepared || (hasPresentation && presentation === "deferred");
  if (verify && (!display && !speech || state.label !== "ひとこと")) return null;
  return {
    action: "suggest", reason: "related_goal", memory_id: state.memory_id,
    revision: state.revision, label: state.label,
    ...(!textOnly && speech ? { speech_offer: speech } : {}),
    ...(display && (verify || !isPrepared) ? { display_offer: display } : {}),
    ...(verify ? { verify_display: true } : {}),
    ...(hasIntent ? { intent } : {}),
    ...(hasPresentation ? { presentation } : {}),
    ...(!verify && hasIntent && !isPrepared && isPreviewQuestion(state.preview, state.label) ? { preview: state.preview } : {}),
  };
}

export function parseAuthorizedPresentation(value: unknown, planned: ProactiveOffer): ProactiveOffer | null {
  if (!planned.verify_display || !planned.display_offer || !value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  if (typeof row.label !== "string" || !row.label.trim() || row.label.length > 64) return null;
  if (planned.reason === "everyday") {
    return row.label === "ひとこと" && row.presentation === "visible" && isModernInitiativeLine(row.preview)
      ? { ...planned, preview: row.preview } : null;
  }
  const { intent, presentation } = row;
  if (!(intent === "continue_topic" || intent === "check_in" || intent === "plan_next_step")
    || (planned.intent && planned.intent !== intent)
    || !(presentation === "prepared" || presentation === "visible" || presentation === "deferred")) return null;
  const namedTopic = row.label !== "前の話の続きを話す";
  if (presentation !== "prepared" && (!isModernInitiativeLine(row.preview) ||
    (namedTopic && !row.preview.normalize("NFKC").includes(row.label.normalize("NFKC").trim())))) return null;
  return {
    ...planned, intent, presentation, label: row.label,
    ...(presentation !== "prepared" && typeof row.preview === "string" ? { preview: row.preview } : {}),
  };
}
