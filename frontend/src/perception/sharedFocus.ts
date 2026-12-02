import type { ObservedObject, TurnVisualContext, VisualObservation } from "../dialogue/types";
import { unquotedText } from "../dialogue/unquotedText";
import type { StageDeliveryCue } from "../vrm/stagecraftTypes";

type KnownRegion = Exclude<ObservedObject["position"], "unknown">;
const REGION_CENTER: Readonly<Record<KnownRegion, number>> = { left: 1 / 6, center: 1 / 2, right: 5 / 6 };
const POSITION_LABEL = { left: "左", center: "中央", right: "右", unknown: "" } as const;
const REGION_REFERENCE = /^(?:(?:じゃあ|じゃ|では|それなら|だったら|次は)[、,\s]*)?(?:(?:(?:この|その|いまの|今の)?(画像|写真|画面|図)の)\s*)?(左(?:側|端)?|右(?:側|端)?|中央|真ん中)\s*(の|にある|[をも](?=見|教)|(?=(?:は|も|って|だけ)?\s*(?:[?。!]*$|何色|何(?:が|だ|です|で|な|を|の|\?|$)|色|形|大きさ|明るさ|ど(?:っち|ちら|う|んな))))/u;
const ELLIPTICAL_END = /^(?:(?:の)?(?:ほう|方))?\s*(?:は|も|って|だけ)?\s*[?。!]*$/u;
const COLOR_QUESTION = /(?:何色|どんな色|どの色|色(?:は|を(?:教|知)|って))/u;
const VISUAL_TOPIC_END = /^(?:ところで|話は変わるけど|話を変え(?:て|る)|別の話(?:だけど|をしよう))|(?:画像|写真|画面).{0,6}(?:はもういい|は見なくて|抜きで|はここまで)/u;

export function visualUtterance(message: string): string {
  return unquotedText(message);
}

export function isVisualTopicEnd(message: string): boolean {
  return VISUAL_TOPIC_END.test(visualUtterance(message));
}

export function isColorQuestion(message: string): boolean {
  return COLOR_QUESTION.test(visualUtterance(message));
}

export function isEllipticalRegionQuestion(message: string): boolean {
  const text = visualUtterance(message);
  const match = REGION_REFERENCE.exec(text);
  return match !== null && ELLIPTICAL_END.test(text.slice(match[0].length));
}

export function visualRegionReference(message: string): { readonly region: KnownRegion; readonly qualified: boolean } | null {
  const match = REGION_REFERENCE.exec(visualUtterance(message));
  if (!match?.[2]) return null;
  return { region: match[2].startsWith("左") ? "left" : match[2].startsWith("右") ? "right" : "center", qualified: !!match[1] };
}

/** Positions are coarse; a region only selects an object when it has exactly one observed match. */
export function uniqueRegionalFocus(objects: readonly ObservedObject[], region: KnownRegion): number | null {
  const indices = objects.flatMap((item, index) => item.position === region ? [index] : []);
  return indices.length === 1 ? indices[0] ?? null : null;
}

export function observedObjectLabels(objects: readonly ObservedObject[]): string[] {
  const key = (label: string): string => label.normalize("NFKC").trim().replaceAll(/\s+/gu, " ").toLowerCase();
  const labels = objects.map((item, index) => {
    const repeatedName = objects.some((other, i) => index !== i && key(other.label) === key(item.label));
    const detail = [POSITION_LABEL[item.position], item.color].filter(Boolean).join("・");
    return repeatedName && detail ? `${item.label.trim()}（${detail}）` : item.label.trim();
  });
  const totals = new Map<string, number>();
  for (const label of labels) {
    const normalized = key(label);
    totals.set(normalized, (totals.get(normalized) ?? 0) + 1);
  }
  const seen = new Map<string, number>();
  return labels.map((label) => {
    const normalized = key(label);
    if (totals.get(normalized) === 1) return label;
    const count = (seen.get(normalized) ?? 0) + 1;
    seen.set(normalized, count);
    return `${label}の候補${count}`;
  });
}

/** Identity and consent both belong to the observation the turn actually used. */
export function isCurrentObservation(
  context: TurnVisualContext | undefined, targetId: string | null, observation: VisualObservation | null,
  focusIndex: number | null, allowed: boolean,
): context is TurnVisualContext {
  return Boolean(allowed && context?.target_id && context.target_id === targetId
    && context.observation === observation
    && context.focus_index === (focusIndex ?? undefined));
}

export function observedRegion(context: TurnVisualContext): KnownRegion | null {
  if (context.observation.visibility !== "visible" || !Number.isSafeInteger(context.focus_index)) return null;
  if (context.focus_index === undefined || context.focus_index < 0) return null;
  const position = context.observation.objects?.[context.focus_index]?.position;
  return position === "left" || position === "center" || position === "right" ? position : null;
}

/** Only gaze at a shared object when that exact target is still visible and allowed. */
export function guardSharedFocus<T extends StageDeliveryCue>(direction: T | null, hasCurrentTarget: boolean): T | null {
  return direction?.focus === "shared" && !hasCurrentTarget ? { ...direction, focus: "partner" } : direction;
}

export function projectedAttention(
  image: Pick<DOMRect, "left" | "top" | "width" | "height">,
  viewport: Pick<DOMRect, "left" | "top" | "width" | "height">,
  region: KnownRegion | null,
): { x: number; y: number } | null {
  if (![image.left, image.top, image.width, image.height, viewport.left, viewport.top, viewport.width, viewport.height]
    .every(Number.isFinite) || !(image.width > 0 && image.height > 0 && viewport.width > 0 && viewport.height > 0)) return null;
  if (image.left + image.width <= viewport.left || image.left >= viewport.left + viewport.width
    || image.top + image.height <= viewport.top || image.top >= viewport.top + viewport.height) return null;
  // Project the coarse region into the bounded range used by the gaze and stage controllers.
  const clamp = (n: number, limit: number) => Math.max(-limit, Math.min(limit, n));
  return {
    x: clamp(((image.left + image.width * (region ? REGION_CENTER[region] : .5) - viewport.left) / viewport.width * 2 - 1) * .35, .35),
    y: clamp((1 - (image.top + image.height / 2 - viewport.top) / viewport.height * 2) * .25, .25),
  };
}
