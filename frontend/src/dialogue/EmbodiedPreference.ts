import type { PersistentMemoryItem } from "./types";

export interface EmbodiedPreference {
  readonly waveScale: number;
  readonly waveSource: "default" | "approved" | "current" | "conflict";
  readonly memoryIds: readonly string[];
}

const SELF = String.raw`(?:(?:私は|わたしは|僕は|ぼくは|自分は)(?:、)?\s*)?`;
const WAVE = String.raw`手(?:を)?振`;
const AMOUNT = String.raw`(?:(?:もう少し|少し|ちょっと)\s*)?`;
const LIKES = String.raw`(?:方|ほう|とき|時)?(?:が)?(?:好き|好み)(?:です|だよ|だな)?`;
const AFTER_WAVE = String.raw`(?:に)?(?:して|振って)(?:ほしい|欲しい|もらえると嬉しい|くれると助かる)(?:です)?`;

// The stored exact-text approval grammar mirrors backend/app/embodied_feedback.py.
const STYLES = [
  { strength: `${AMOUNT}(?:小さく|小さめ(?:に)?|控えめ(?:に)?)`, scale: 0.72 },
  { strength: `${AMOUNT}(?:大きく|大きめ(?:に)?)`, scale: 1.2 },
] as const;

const WAVE_PREFERENCES = STYLES.map(({ strength, scale }) => ({
  scale,
  pattern: new RegExp(
    String.raw`^${SELF}(?:${strength}\s*${WAVE}って(?:くれる|もらう)?${LIKES}`
    + String.raw`|${WAVE}る(?:とき|時)(?:は|に)\s*${strength}(?:${AFTER_WAVE}|(?:な)?${LIKES})`
    + String.raw`|${WAVE}り(?:は|が)\s*${strength}(?:の)?${LIKES})$`,
    "u",
  ),
}));

const ONE_TURN_PREFIX = String.raw`(?:(?:今回は|今は|今だけ|今日は)[、\s]*)?`;
const REQUEST_SUFFIX = "(?:(?:くれる|ください)|(?:ほしい|欲しい)(?:です)?)?";
const SIMPLE_REQUEST = new RegExp(
  `^${ONE_TURN_PREFIX}${WAVE}って${REQUEST_SUFFIX}$`, "u",
);
const WAVE_OVERRIDES = STYLES.map(({ strength, scale }) => ({
  scale,
  pattern: new RegExp(
    String.raw`^${ONE_TURN_PREFIX}(?:${strength}\s*${WAVE}って${REQUEST_SUFFIX}`
    + String.raw`|${WAVE}り(?:は|を)\s*${strength}(?:に)?して(?:ください|ほしい)?)$`,
    "u",
  ),
}));

function cleanSentence(message: string): string {
  return message.normalize("NFKC").trim().replace(/[。!]+$/u, "").trimEnd();
}

/** Returns a per-turn numeric override, not a durable preference. */
export function resolveWaveRequest(message: string): number | null {
  const text = cleanSentence(message);
  return WAVE_OVERRIDES.find(({ pattern }) => pattern.test(text))?.scale ?? null;
}

export function isWaveRequest(message: string): boolean {
  return resolveWaveRequest(message) !== null || SIMPLE_REQUEST.test(cleanSentence(message));
}

/**
 * Project only explicitly saved, active preference rows into one bounded motion
 * parameter. Conflicts default to the character's existing expressiveness.
 */
export function resolveEmbodiedPreference(
  items: readonly PersistentMemoryItem[],
  currentMessage = "",
): EmbodiedPreference {
  const current = resolveWaveRequest(currentMessage);
  if (current !== null) return { waveScale: current, waveSource: "current", memoryIds: [] };

  const scales = new Set<number>();
  const memoryIds: string[] = [];
  for (const item of items) {
    if (item.facet !== "preference" || item.kind !== "semantic" || item.enabled !== true) continue;
    const content = cleanSentence(item.content);
    const match = WAVE_PREFERENCES.find(({ pattern }) => pattern.test(content));
    if (!match) continue;
    scales.add(match.scale);
    memoryIds.push(item.id);
  }
  const scale = scales.values().next().value;
  if (scales.size === 1 && scale !== undefined) {
    return { waveScale: scale, waveSource: "approved", memoryIds };
  }
  return { waveScale: 1, waveSource: scales.size ? "conflict" : "default", memoryIds };
}
