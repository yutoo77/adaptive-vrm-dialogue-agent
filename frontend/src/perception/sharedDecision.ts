import type { SharedDecisionDraft } from "../dialogue/types";

export const DECISION_LIMITS = { topic: 64, choice: 100, reason: 240 } as const;

const QUOTED_OR_CONDITIONAL = /[「」『』“”"？?]|(?:もし|たとえば|例えば|だとしたら|という例|って言っ)/u;

export function decisionQuote(message: string): string {
  const text = message.trim();
  return text.length <= 180 ? text : "";
}

export function decisionPrefill(quote: string): Partial<SharedDecisionDraft> {
  if (QUOTED_OR_CONDITIONAL.test(quote) || /(?:やっぱり|ではなく|じゃなく|選ばない)/u.test(quote)) return {};
  const line = quote.replace(/^(?:この(?:画像|写真|画面|図)について|この(?:画像|写真|画面|図)では)[、,\s]+/u, "");
  // Only copy complete, explicitly connected clauses from the user's text; never supply missing details.
  const reasonFirst = /^([^。、，,\n]+?)(?:から|ので)[、，,]\s*([^。、，,\n]+?)(?:を選(?:ぶ|んだ)|に(?:する|した)|に決め(?:る|た))[。！!]?$/u.exec(line);
  const choiceFirst = /^([^。、，,\n]+?)(?:を選(?:ぶ|んだ)|に(?:する|した)|に決め(?:る|た))[。！!、，,]\s*(?:理由は|だって)[、，,]?\s*([^。、，,\n]+?)(?:から(?:です)?|ため(?:です)?)[。！!]?$/u.exec(line);
  const choice = (reasonFirst?.[2] ?? choiceFirst?.[1])?.trim();
  const reason = (reasonFirst?.[1] ?? choiceFirst?.[2])?.trim();
  if (!choice || !reason || choice.length > DECISION_LIMITS.choice || reason.length > DECISION_LIMITS.reason) return {};
  return { choice, reason };
}

export function isHistoricalStillComparison(message: string): boolean {
  if (/[「」『』“”"\n]|(?:もし|たとえば|例えば|比べない|比較しない|比較せず)/u.test(message)) return false;
  const text = message.trim();
  const historical = /(?:昨日|前回|この前|前に|先日)/u.test(text);
  const comparison = /(?:比べ|比較|どっち|どちら|違い|違う)/u.test(text);
  const current = /(?:(?:いま|今)(?:見せ|映(?:って|し)|の(?:画像|写真|候補))|今回の候補|この(?:画像|写真|候補))/u.test(text);
  const previousWith = /(?:昨日|前回|この前|先日)(?:の(?:もの|やつ)?|[^。！？!?]{0,24}(?:選んだ|決めた)(?:もの|の))と[、,\s]*(?:(?:今|いま)の[、,\s]*)?(?:どっち|どちら|比べ|比較)/u.test(text);
  return historical && comparison && (current || previousWith);
}
