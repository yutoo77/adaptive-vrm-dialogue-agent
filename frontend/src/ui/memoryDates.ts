import type { MemoryTimeline, PersistentMemoryItem } from "../dialogue/types";

export const labels = {
  scope: "使う場面", occurred_at: "出来事の日時", expires_at: "会話で使う期限",
  topic: "話題", attribute: "変わった項目", valid_from: "状態の開始", valid_until: "状態の終了",
} as const;
export const kinds = { stable: "続く好み・事実", ongoing: "進行中", episode: "出来事", temporary: "一時的" };
export type DateField = keyof typeof labels;
export const keys = Object.keys(labels) as DateField[];
export type Entry = Pick<PersistentMemoryItem, "id" | "content" | "revision" | "enabled" | "kind" | "facet" | "lineage" | "automatic_evidence"> & { readonly timeline?: Partial<MemoryTimeline> };
export type PageDraft = { content: string; horizon: MemoryTimeline["horizon"] } & Record<DateField, string>;
export const isDate = (key: DateField) => key !== "topic" && key !== "attribute" && key !== "scope";
export const isPeriod = (key: DateField) => key === "valid_from" || key === "valid_until";
export const acceptsPeriod = (kind: PageDraft["horizon"]) => kind === "stable" || kind === "ongoing";
export const editable = (row: Entry) => !row.lineage?.length && row.revision !== undefined;

export function draftOf(row?: Entry): PageDraft {
  const t = row?.timeline;
  return {
    content: row?.content ?? "",
    horizon: t?.horizon ?? (row?.kind === "episodic" ? "episode" :
      row?.facet === "project" || row?.facet === "goal" ? "ongoing" : "stable"),
    scope: t?.scope ?? "", topic: t?.topic ?? "", attribute: t?.attribute ?? "",
    occurred_at: t?.occurred_at ?? "", expires_at: t?.expires_at ?? "",
    valid_from: t?.valid_from ?? "", valid_until: t?.valid_until ?? "",
  };
}

// Only convert an edited control. Untouched instants (including seconds and
// ambiguous local times around DST) round-trip unchanged through the API.
export function localTime(raw: string): string {
  if (!raw) return "";
  const date = new Date(raw);
  return new Date(date.valueOf() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 19).replace(/:00$/, "");
}
export function displayValue(key: DateField, value: string): string {
  return value && isDate(key) ? localTime(value).replaceAll("-", "/").replace("T", " ") : value;
}

const columns = ["content","horizon", ...keys] as const;
export function changed(a: PageDraft, b: PageDraft) {
  return columns.filter(key => a[key] !== b[key]);
}

// Only reapply explicit edits, never copy a stale whole record over a new one.
export function rebase(base: PageDraft, latest: PageDraft, draft: PageDraft): PageDraft {
  return { ...latest, ...Object.fromEntries(changed(base, draft).map(key => [key, draft[key]])) };
}

export function checkDraft(d: PageDraft): string {
  if (!d.content.trim()) return "覚えておく一文を入力してください。";
  if (d.horizon === "temporary" && !d.expires_at) return "一時的な記憶には、会話で使う期限が必要です。";
  if (d.attribute && !d.topic) return "変わった項目には、話題も追加してください。";
  if ((d.valid_from || d.valid_until) && !acceptsPeriod(d.horizon))
    return "この種類には状態の期間を付けられません。種類を戻すか、期間を解除してください。";
  if (Date.parse(d.valid_from) >= Date.parse(d.valid_until)) return "状態の終了は開始より後にしてください。";
  if (Date.parse(d.occurred_at) >= Date.parse(d.expires_at)) return "期限は出来事より後にしてください。";
  if (Date.parse(d.valid_from) >= Date.parse(d.expires_at)) return "期限は状態の開始より後にしてください。";
  if (Date.parse(d.expires_at) <= Date.now()) return "期限にはこれからの日時を選んでください。";
  return "";
}

export function payload(d: PageDraft, row?: Entry) {
  const timeline = { horizon: d.horizon, ...Object.fromEntries(keys.map(key => [key, d[key] || null])) };
  const common = { content: d.content.trim(), timeline };
  return row ? { ...common, expected_revision: row.revision } : {
    ...common, kind: d.horizon === "episode" ? "episodic" : "semantic",
    facet: d.horizon === "ongoing" ? "project" : d.horizon === "episode" ? "detail" : "general",
  };
}
