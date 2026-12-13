import { SCENE_LABELS } from "../dialogue/AdaptiveStage";
import { DIALOGUE_PURPOSES, type DialoguePurpose } from "../dialogue/types";

export function occasion(scene: DialoguePurpose): string {
  if (scene === "general") return "普段";
  return (scene === "learning" ? "勉強" : SCENE_LABELS[scene]) + "のとき";
}

// Display-only shorthand for the exact canonical records written by
// automatic_preferences.py. Never infer an axis from a user's own prose.
const shortWishes = new Map([
  ["この場面では普段の声より少しゆっくり話す", "少しゆっくり話す"],
  ["この場面では普段の声より少し速めに話す", "少し速めに話す"],
  ["個別の話速補正を使わない", "いつもの速さで話す"],
  ["身近な具体例から入り、必要なら短く原則につなげる", "身近な例から始める"],
  ["まず全体像か原則を短く示し、必要な具体例につなげる", "全体像や原則から始める"],
  ["一度に詰め込まず、小さな手順に分けて説明する", "小さな手順に分けて話す"],
  ["しずくらしい柔らかさの範囲で、少し親しみやすい話し方をする", "少し親しみやすく話す"],
  ["しずくらしい柔らかさを保ちつつ、踏み込みすぎず丁寧に話す", "踏み込みすぎず丁寧に話す"],
  ["まず話の要点を受け止め、求められていない助言は急がない", "まず話を聞く。助言は急がない"],
  ["判断を代行せず、必要なら少数の選択肢と違いを整理する", "選択肢と違いを整理する"],
]);

export function wishPresentation(content: string) {
  for (const scene of DIALOGUE_PURPOSES) {
    const prefix = SCENE_LABELS[scene] + "では";
    if (!content.startsWith(prefix) || !content.endsWith("。") || content.length <= prefix.length + 1) continue;
    const body = content.slice(prefix.length, -1);
    return { when: occasion(scene), text: shortWishes.get(body) ?? body };
  }
  return { when: "伝えた希望", text: content };
}

export function policySummary(when: string, text: string, paused = false): HTMLElement {
  const summary = document.createElement("summary");
  const context = document.createElement("small");
  context.textContent = paused ? when + " · 利用停止中" : when;
  const content = document.createElement("span");
  content.textContent = text;
  summary.append(context, content);
  return summary;
}

export function policyLead(when: string, text: string, paused = false): HTMLElement {
  const lead = document.createElement("div");
  lead.className = "policy-lead";
  const context = document.createElement("small");
  context.textContent = paused ? when + " · 利用停止中" : when;
  const content = document.createElement("p");
  content.textContent = text;
  lead.append(context, content);
  return lead;
}
