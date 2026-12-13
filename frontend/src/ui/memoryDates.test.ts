import { describe, expect, it } from "vitest";
import { changed, checkDraft, draftOf, localTime, payload, rebase, type Entry } from "./memoryDates";

const source: Entry = {
  id: "tea", content: "本を読むときはお茶", enabled: true, revision: 2,
  timeline: {
    horizon: "ongoing", scope: "夜", topic: "読書", attribute: "飲み物",
    occurred_at: "2024-04-01T08:32:11.763+09:00", expires_at: "2099-04-05T08:00:00+09:00",
    valid_from: "2024-04-02T11:00:00+09:00", valid_until: "2024-04-09T12:00:00+09:00",
  },
};

describe("one memory, optional dates", () => {
  it("preserves untouched instants and independent conditions across type changes", () => {
    const d = draftOf(source);
    expect(checkDraft(d)).toBe("");
    expect(localTime(d.occurred_at)).toMatch(/:11$/);
    d.horizon = "episode";
    expect(checkDraft(d)).toMatch(/期間/);
    d.horizon = "ongoing";
    expect(changed(draftOf(source), d)).toEqual([]);
    expect(payload(d,source)).toMatchObject({timeline:source.timeline, expected_revision:2});
    expect(payload({...d, scope:""},source).timeline).toMatchObject({scope:null,topic:"読書"});
  });
  it("does not silently remove incompatible dates or assign an implicit expiry", () => {
    const d = {...draftOf(), content:"読書の予定"};
    expect(checkDraft({...d,horizon:"temporary"})).toMatch(/期限/);
    expect(checkDraft({...d,attribute:"飲み物"})).toMatch(/話題/);
    expect(checkDraft({...d,expires_at:"2024-01-01T00:00Z"})).toMatch(/これから/);
    expect(checkDraft({...d,expires_at:"2091-01-01",occurred_at:"2092-01-01"})).toMatch(/出来事/);
    expect(checkDraft({...d,expires_at:"2091-01-01",valid_from:"2092-01-01"})).toMatch(/開始/);
  });
  it("only carries owner edits over a second change, including explicit clears", () => {
    const original = draftOf(source);
    const external = {...original,content:"別の一文",topic:"勉強"};
    const first = rebase(original,external,{...original,expires_at:""});
    const second = rebase(external,{...external,scope:"休日"},first);
    expect(second).toEqual({...external,scope:"休日",expires_at:""});
  });
});
