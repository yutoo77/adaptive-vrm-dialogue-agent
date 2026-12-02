import { unquotedText } from "./unquotedText";

export type InitiativePauseCommand = "focus" | "quiet" | "resume";

const FOCUS = /^(?:今は|いまは)?[、,\s]*作業に集中(?:したい|する|させて)(?:んだけど|ので|から)?(?=$|[。!、,\n])/u;
const QUIET = /^(?:今は|いまは|しばらく|少しの間)?[、,\s]*(?:静かにして|話しかけないで|黙っていて)(?:ね|ほしい)?(?=$|[。!、,\n])/u;
const RESUME = /^(?:(?:もう)?[、,\s]*話しかけて(?:も)?いい(?:よ)?|提案を再開して|集中モードを解除して)[。!\s]*$/u;

export function initiativePauseCommand(message: string): InitiativePauseCommand | null {
  const text = unquotedText(message);
  if (RESUME.test(text)) return "resume";
  if (FOCUS.test(text)) return "focus";
  return QUIET.test(text) ? "quiet" : null;
}

export function focusPauseDuration(value: string): number {
  return (value === "5" ? 5 : value === "30" ? 30 : 15) * 60_000;
}
