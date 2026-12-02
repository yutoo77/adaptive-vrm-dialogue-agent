import type { ProactiveUpdate } from "./types";

export const isInitiativeToken = (value: unknown): value is string =>
  typeof value === "string" && /^[a-f0-9]{32}$/u.test(value);

const isPreviewQuestion = (value: unknown, label: string): value is string => {
  if (typeof value !== "string" || !/^[ぁ-ヿ一-龯㐀-䶿々a-zA-Z0-9 「」『』、…・（）()]{6,71}[?？]$/u.test(value)
    || /入力して|押して|クリック|ログイン|送信して|教えてください|答えてください|今すぐ|必ず|しなさい/u.test(value)) return false;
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
      return { action: "pending", reason: "model_pending", plan_offer: state.plan_offer };
    }
    if (state.reason === "model_later" && typeof state.retry_after_ms === "number"
      && Number.isSafeInteger(state.retry_after_ms) && state.retry_after_ms > 0 && state.retry_after_ms <= 12_000) {
      return { action: "pending", reason: "model_later", plan_offer: state.plan_offer, retry_after_ms: state.retry_after_ms };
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
  return {
    action: "suggest", reason: "related_goal", memory_id: state.memory_id,
    revision: state.revision, label: state.label,
    ...(!textOnly && isInitiativeToken(state.speech_offer) ? { speech_offer: state.speech_offer } : {}),
    ...(hasIntent ? { intent } : {}),
    ...(hasPresentation ? { presentation } : {}),
    ...(hasIntent && !isPrepared && isPreviewQuestion(state.preview, state.label) ? { preview: state.preview } : {}),
  };
}
