from __future__ import annotations

import pytest

from app.context_builder import build_context
from app.conversation import ConversationMemoryStore, MemorySnippet
from app.turn_brief import interpret_turn


def _append_interleaved(store: ConversationMemoryStore, count: int) -> None:
    for number in range(count):
        store.append_turn("fixture", f"空模様についての別の話 {number} 件目。", "夜には晴れるといいね。")


@pytest.mark.parametrize("recent_window", (3, 10))
def test_delayed_exact_numeric_correction_crosses_archive_boundary(recent_window: int) -> None:
    store = ConversationMemoryStore(max_turns=recent_window)
    store.append_turn("fixture", "星窓計画の稽古は45分。", "時間を揃えておくとよさそう。")
    store.append_turn("fixture", "星窓計画二号の稽古は45分。", "一号とは別の話だね。")
    store.append_turn("fixture", "星窓計画の休憩は45分。", "練習時間と取り違えないようにしよう。")
    _append_interleaved(store, 4)
    store.append_turn("fixture", "訂正、星窓計画の稽古は45分じゃなくて70分だった。", "承知しました。")
    store.append_turn("fixture", "訂正、星窓計画二号の稽古は45分じゃなくて15分だった。", "二号の訂正だね。")
    _append_interleaved(store, 7)
    query = "前に話した星窓計画の稽古は今何分？　最初は何分と言った？"
    ready = build_context(store.context("fixture"), query, "balanced", adapt=True)
    summary = ready.session_summary or ""
    assert "星窓計画の稽古は45分。" in summary
    assert "星窓計画の稽古は45分じゃなくて70分だった。" in summary
    assert "二号" not in summary and "15分" not in summary
    assert "利用者（1往復目への訂正候補）" in summary
    linked = {row.turn: (row.revises_turn, row.revision_kind) for row in ready.session_excerpts}
    assert linked[8] == (1, "correction")


def test_delayed_non_numeric_update_does_not_make_ai_proposal_owner_decision() -> None:
    store = ConversationMemoryStore(max_turns=3)
    store.append_turn("fixture", "潮鏡展の会場は第二講堂に決めたよ。", "提案としては南の広場もありそうね。")
    _append_interleaved(store, 3)
    store.append_turn("fixture", "潮鏡展の会場は第二講堂ではなく旧図書館に決め直したよ。", "了解。")
    _append_interleaved(store, 3)
    store.append_turn(
        "fixture", "『潮鏡展の会場は旧図書館ではなく南の広場』は例文。実際には訂正しないよ。", "例文だね。",
    )
    _append_interleaved(store, 8)
    ready = build_context(
        store.context("fixture"), "前に話した潮鏡展の会場、今はどこに決めた？", "balanced", adapt=True,
    )
    summary = ready.session_summary or ""
    assert "利用者（1往復目への訂正候補）: 潮鏡展の会場は第二講堂ではなく旧図書館" in summary
    assert "当時の応答（事実の根拠ではない）: 提案としては南の広場" in summary
    assert [row.turn for row in ready.session_excerpts if row.revises_turn] == [5]


def test_delayed_bare_number_and_cross_sentence_number_are_not_linked() -> None:
    store = ConversationMemoryStore(max_turns=3)
    store.append_turn("fixture", "空針行事の仕込みは27分。風見行事の仕込みは41分。", "両方の時間を聞いたよ。")
    _append_interleaved(store, 3)
    store.append_turn("fixture", "訂正。空針行事の仕込みは41分じゃなくて13分だった。", "うん。")
    _append_interleaved(store, 2)
    store.append_turn("fixture", "さっきの27分じゃなくて126分だった。", "うん。")
    _append_interleaved(store, 8)
    ready = build_context(store.context("fixture"), "前に話した空針行事の仕込みは何分？", "balanced", adapt=True)
    assert "126分" not in (ready.session_summary or "")
    assert not any(row.revises_turn for row in ready.session_excerpts)


def test_short_text_value_requires_an_exact_word_in_named_slot() -> None:
    store = ConversationMemoryStore(max_turns=2)
    store.append_turn("fixture", "環灯館の受付は東門で決めた。", "北口も提案できるよ。")
    store.append_turn("fixture", "環灯館の受付は東門前も候補。", "別の選択肢だね。")
    store.append_turn("fixture", "環灯館の受付は中東門も候補。", "その案もあるね。")
    _append_interleaved(store, 4)
    store.append_turn("fixture", "環灯館の受付は東門ではなく旧時計台に決め直した。", "了解。")
    _append_interleaved(store, 8)
    ready = build_context(store.context("fixture"), "前に話した環灯館の受付は今どこ？", "balanced", adapt=True)
    corrections = [row for row in ready.session_excerpts if row.revises_turn]
    assert len(corrections) == 1 and corrections[0].revises_turn == 1


def test_changed_state_coexists_with_previous_state_without_inventing_an_effective_date() -> None:
    store = ConversationMemoryStore(max_turns=3)
    store.append_turn("fixture", "霞鈴会の開場は9時。その時点では他に案はなかった。", "朝の9時ね。")
    _append_interleaved(store, 5)
    store.append_turn("fixture", "霞鈴会の開場は11時に変更したよ。", "午前11時になったんだね。")
    _append_interleaved(store, 7)
    ready = build_context(
        store.context("fixture"), "前に話した霞鈴会の開場は今と最初でどう違う？", "balanced", adapt=True,
    )
    summary = ready.session_summary or ""
    assert "霞鈴会の開場は9時" in summary
    assert "利用者（1往復目への時点の異なる変更候補）: 霞鈴会の開場は11時" in summary
    revisions = [(item.revises_turn, item.revision_kind) for item in ready.session_excerpts]
    assert revisions == [(None, None), (1, "state_change")]


@pytest.mark.parametrize("lead", ("星浜演習の休憩時間のこと、ごめん。", "この件のこと、ごめん。"))
def test_same_turn_subject_can_ground_explicit_numeric_typo(lead: str) -> None:
    store = ConversationMemoryStore(max_turns=3)
    store.append_turn("fixture", "星浜演習の休憩時間は12分。", "そうなんだね。")
    store.append_turn("fixture", "星浜演習二号の休憩時間は12分。", "別の演習だね。")
    _append_interleaved(store, 5)
    store.append_turn("fixture", lead + "12分は打ち間違いで、18分が正しい。", "分かったよ。")
    _append_interleaved(store, 7)
    ready = build_context(store.context("fixture"), "前に話した星浜演習の休憩時間は何分？", "balanced", adapt=True)
    linked = [(row.turn, row.revises_turn) for row in ready.session_excerpts if row.revises_turn]
    assert linked == ([(8, 1)] if lead.startswith("星浜演習") else [])


def test_closing_does_not_reopen_earlier_topic_and_is_not_a_quoted_command() -> None:
    store = ConversationMemoryStore(max_turns=1)
    store.append_turn("fixture", "雲砂展について相談したい。", "聞いてるよ。")
    store.append_turn("fixture", "もう遅いね。", "夜も深くなってきたね。")
    snapshot = store.context("fixture", (MemorySnippet("fixture", "以前の雲砂展の記憶"),))
    message = "前に話した雲砂展のこともありがとう。今日はここまでにしよう。"
    assert interpret_turn(message).skip_personal_recall
    ready = build_context(snapshot, message, "balanced", adapt=True, historical_recall=True)
    assert ready.turn_intent == "closing" and ready.purpose == "casual"
    assert ready.recent_messages == ready.relevant_memories == () and ready.session_summary is None
    assert interpret_turn("『今日はここまで』と言われた。雲砂展はどうだった？").intent is None
    assert interpret_turn("今日はここまでと言ったけど、まだ続けたい。").intent is None


@pytest.mark.parametrize("message", (
    "今日はここまで。その前に、前に話した雲砂展の開始時刻は何時？",
    "前に話した雲砂展の開始時刻は何時？ それだけ教えて。今日はここまでにしよう。",
    "最後に、前に話した雲砂展の開始時刻を確認して。それじゃまた明日。",
    "ありがとう。今日はここまで？",
))
def test_closing_does_not_discard_a_request_or_assume_a_question_is_a_goodbye(message: str) -> None:
    note = MemorySnippet("fixture", "以前の雲砂展の開始は12時。")
    snapshot = ConversationMemoryStore().context("fixture", (note,))
    assert interpret_turn(message).intent != "closing"
    assert build_context(snapshot, message, "balanced", adapt=True).relevant_memories == (note,)
