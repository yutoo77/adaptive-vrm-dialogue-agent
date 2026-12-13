import { unquotedText } from "./unquotedText";

export type InitiativePauseCommand = "focus" | "quiet" | "resume";

const FOCUS = /^(?:今は|いまは)?[、,\s]*作業に集中(?:したい|する|させて)(?:んだけど|ので|から)?(?=$|[。!、,\n])/u;
const QUIET = /^(?:(?:今は|いまは|今日は|しばらく|少しの間|[0-9]{1,3}\s*(?:分|時間)(?:間|だけ|くらい|ぐらい|は|後まで)?)?[、,\s]*)(?:静かにして|話しかけないで|黙っていて)(?:ね|ほしい(?:んだけど)?)?(?=$|[。!、,\n])/u;
const RESUME = /^(?:(?:もう)?[、,\s]*話しかけて(?:も)?(?:大丈夫|いい)(?:よ)?|(?:声かけ|提案)を再開して|集中モードを解除して)[。!\s]*$/u;

export function initiativePauseCommand(message: string): InitiativePauseCommand | null {
  const text = unquotedText(message);
  if (RESUME.test(text)) return "resume";
  if (FOCUS.test(text)) return "focus";
  return QUIET.test(text) ? "quiet" : null;
}

export function focusPauseDuration(value: string): number {
  return (value === "5" ? 5 : value === "30" ? 30 : 15) * 60_000;
}

/** Null means explicit resume only; no guessed timeout for "今は静かにして". */
export function initiativeQuietDuration(message: string, now = new Date()): number | null {
  const text = unquotedText(message);
  if (initiativePauseCommand(text) !== "quiet") return null;
  if (text.startsWith("今日は")) {
    const tomorrow = new Date(now);
    tomorrow.setHours(24, 0, 0, 0);
    return tomorrow.getTime() - now.getTime();
  }
  const duration = /^(\d{1,3})\s*(分|時間)/u.exec(text);
  if (!duration) return null;
  return Math.max(1, Math.min(1_440, Number(duration[1]) * (duration[2] === "時間" ? 60 : 1))) * 60_000;
}
