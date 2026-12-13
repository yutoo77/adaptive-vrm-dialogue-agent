import { expect, it } from "vitest";
import { normalizePresentationAcknowledgment, parseReviewJob } from "./ContinuousReflectionPanel";

const JOB = "1".repeat(32);
const PROPOSAL = "2".repeat(32);
const TURN_1 = "3".repeat(32);
const TURN_2 = "4".repeat(32);
const SAVED = "5".repeat(32);
const proposal = {
  id: PROPOSAL,
  operation: "update",
  content: "相談中は表情を控えめに",
  kind: "semantic",
  facet: "preference",
  source: "rules",
  evidence: [
    { turn_id: TURN_1, quote: "相談のときは静かな表情が好み", start: 0, end: 13 },
    { turn_id: TURN_2, quote: "やっぱり表情も控えめがいい", start: 0, end: 13 },
  ],
  rules: [{ scene: "consultation", axis: "expression", level: "less" }],
  target_id: SAVED,
  matches: [{ id: SAVED, revision: 2, content: "相談中は表情を豊かに" }],
  decision: "pending",
  memory_id: null,
};

it("renders multi-turn evidence and a typed update as an independent review", () => {
  const result = parseReviewJob({ job_id: JOB, status: "ready", proposals: [proposal] });
  expect(result).toEqual({
    id: JOB,
    status: "ready",
    proposals: [{
      id: PROPOSAL,
      content: proposal.content,
      evidence: proposal.evidence.map(({ quote }) => quote),
      operation: "update",
      targetId: SAVED,
      rules: ["相談：表情 控えめ"],
      matches: [{ id: SAVED, content: "相談中は表情を豊かに" }],
    }],
  });
});

it("does not treat running/cancelled/failed jobs or already reviewed rows as approvable", () => {
  for (const status of ["queued", "running", "cancelled", "failed"]) {
    expect(parseReviewJob({ job_id: JOB, status, proposals: [proposal] })?.proposals).toEqual([]);
  }
  const result = parseReviewJob({
    job_id: JOB, status: "ready", proposals: [
      { ...proposal, decision: "approved" },
      { ...proposal, decision: "rejected" },
      { ...proposal, target_id: null },
      { ...proposal, evidence: [{ quote: "a".repeat(501) }] },
    ],
  });
  expect(result?.proposals).toEqual([]);
});

it("rejects invalid job identifiers and unknown states", () => {
  expect(parseReviewJob({ job_id: "../memory", status: "ready", proposals: [] })).toBeNull();
  expect(parseReviewJob({ job_id: JOB, status: "finished", proposals: [] })).toBeNull();
});

it("does not present a local fallback as an external model result", () => {
  const result = parseReviewJob({
    job_id: JOB, status: "ready", proposals: [], code: "extractor_timeout", model_run: null,
  });
  expect(result?.details).toBe("外部モデルの処理が時間切れのため、端末内の規則に戻りました。");
});

it("labels only recognized background triggers and keeps selected performance separate from execution", () => {
  const job = parseReviewJob({
    job_id: JOB, status: "ready", proposals: [], trigger: "explicit_correction",
    presentation: [
      { turn_id: TURN_1, generated_reply: true, text_displayed: true, selected: ["nod"], motions_started: [] },
      {
        turn_id: TURN_2, generated_reply: true, text_displayed: false, selected: ["listen"], motions_started: ["listen"],
        speech: [{ milestone: "started", segment: 0 }, { milestone: "stopped", segment: 0 }],
        speech_delivery: { started: 1, completed: 0, interrupted: 1, failed: 0, pending: 0, unconfirmed: 0 },
      },
    ],
  });
  expect(job?.automatic).toBe("explicit_correction");
  expect(job?.presentation).toBe("返答：生成 2・全文表示 1 ／ 音声区間：開始 1・完了 0・中断 1 ／ 演技：選択 2・開始 1");
  expect(parseReviewJob({ job_id: JOB, status: "ready", proposals: [], trigger: "anything" })?.automatic).toBeUndefined();
});

it("validates bounded presentation acknowledgments without making claims from an empty event", () => {
  expect(normalizePresentationAcknowledgment({ speech: "failed" })).toEqual({ speech: "failed", segment: 0 });
  expect(normalizePresentationAcknowledgment({ speech: "started", segment: 32 })).toBeNull();
  expect(normalizePresentationAcknowledgment({ displayed: true, segment: 0 })).toBeNull();
  expect(normalizePresentationAcknowledgment({ displayed: false, motions: ["unknown"] })).toBeNull();
  expect(normalizePresentationAcknowledgment({ motions: ["idleShift", "nod", "NOD", "unknown"] }))
    .toEqual({ motions: ["idleshift", "nod"] });
  expect(normalizePresentationAcknowledgment({ speech: "started", segment: 1, rate_percent: 88, cadence_wait_ms: 175 }))
    .toEqual({ speech: "started", segment: 1, rate_percent: 88, cadence_wait_ms: 175 });
  expect(normalizePresentationAcknowledgment({ speech: "failed", segment: 1, rate_percent: 88, cadence_wait_ms: 175 }))
    .toEqual({ speech: "failed", segment: 1 });
  expect(normalizePresentationAcknowledgment({ speech: "started", segment: 0, rate_percent: 192, cadence_wait_ms: 2001 }))
    .toEqual({ speech: "started", segment: 0 });
});

it("shows explicit feedback scope and real voice receipts without reading selected values as played", () => {
  const result = parseReviewJob({
    job_id: JOB, status: "ready", trigger: "explicit_feedback",
    presentation: [
      { turn_id: TURN_1, selected_speed_percent: 108, selected_gap_ms: 360 },
      { turn_id: TURN_2, voice: [{ segment: 0, rate_percent: 88 }, { segment: 1, cadence_wait_ms: 140 }] },
    ],
    proposals: [{ ...proposal, review: { kind: "change_request", scope: "ongoing", target: "speech_speed" } }],
  });
  expect(result?.automatic).toBe("explicit_feedback");
  expect(result?.proposals[0]?.review).toBe("話速への変更の希望（今後も）");
  expect(result?.presentation).toContain("再生区間の合成速度 88% ／ 追加の待ち時間 140ms");
  expect(result?.presentation).not.toMatch(/108%|360ms/);
});

it("shows only supported scene guidance and distinguishes reservation from an observed cost", () => {
  const result = parseReviewJob({
    job_id: JOB, status: "ready", trigger: "turn_threshold",
    code: "extractor_timeout", reserved_usd: .0056, model_run: null,
    proposals: [{
      ...proposal, rules: [],
      guidance: [{ scene: "learning", mode: "example_first" }, { scene: "any", mode: "unknown" }],
    }],
  });
  expect(result?.proposals[0]?.rules).toEqual(["学習：具体例から"]);
  expect(result?.details).toContain("費用枠 $0.005600");
  expect(result?.details).not.toContain("推定");
});

it("distinguishes actual verification from a timed-out attempt or reserved budget", () => {
  const payload = {
    job_id: JOB, status: "ready", proposals: [],
    model_run: { model: "gpt-6-luna", elapsed_ms: 55, input_tokens: 120, output_tokens: 30 },
    verification_run: { model: "gpt-6-luna", elapsed_ms: 144, input_tokens: 260, output_tokens: 50 },
    reserved_usd: .0112,
  };
  const completed = parseReviewJob({ ...payload, verification: "completed" });
  expect(completed?.details).toContain("再確認（gpt-6-luna ／ 144 ms ／ 入出力 260 / 50トークン）");
  const failed = parseReviewJob({ ...payload, verification: "timeout", code: "verification_incomplete" });
  expect(failed?.details).toContain("外部モデルの候補を使いませんでした");
  expect(failed?.details).not.toContain("再確認（");
  expect(failed?.details).toContain("費用枠 $0.011200");
});
