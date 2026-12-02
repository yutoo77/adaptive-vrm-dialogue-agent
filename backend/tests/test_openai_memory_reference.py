from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation import ConversationMemoryStore, ConversationMessage, DialogueContext
from app.interaction import ResponseStyle
from app.living_policy import is_memory_reference, plan_memory_query
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.openai_memory_reference import (
    ReferenceAttempt,
    ReferenceChoice,
    ReferenceResolution,
    grounded_reference,
    reference_candidates,
    retrieve_for_turn,
    weak_lexical_reference,
)
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider, ProviderReply


def test_only_user_clauses_ground_a_reference_and_a_second_local_lookup():
    history = (
        ConversationMessage("user", "北斗観測会の支度を始めたんだ。"),
        ConversationMessage("assistant", "銀河観測会のことかな？"),
        ConversationMessage("user", "うん、そうなんだね。"),
    )
    candidates = reference_candidates(history)
    assert candidates == ("北斗観測会の支度を始めたんだ。", "うん、そうなんだね。")
    assert grounded_reference(ReferenceChoice(topic_index=0, quote="銀河観測会"), candidates) is None
    assert grounded_reference(ReferenceChoice(topic_index=-1, quote="うん"), candidates) is None
    quote = grounded_reference(ReferenceChoice(topic_index=0, quote="北斗観測会"), candidates)
    assert quote == "北斗観測会"
    question = "あれの目印は何色だった？"
    assert is_memory_reference(question)
    assert not is_memory_reference("ところで新しい計画を立てたい")
    with_store = PersistentMemoryStore.in_memory()
    try:
        match, _ = with_store.create(
            "北斗観測会の目印は紫のリボンだった。", kind="episodic", timeline=MemoryTimeline(topic="北斗観測会"),
        )
        with_store.create(
            "天の川展示の目印は黄色のリボンだった。", kind="episodic", timeline=MemoryTimeline(topic="天の川展示"),
        )
        retriever = MemoryRetriever(with_store)
        plan = plan_memory_query(question, history, "general")
        initial = asyncio.run(retriever.retrieve(question, plan=plan))
        assert not initial.hits or weak_lexical_reference(initial)
        expanded = asyncio.run(retriever.retrieve(
            question, plan=replace(plan, text=f"{question}\n会話中の対象: {quote}", mode="semantic_referent"),
        ))
        assert [hit.id for hit in expanded.hits] == [match.id]
        assert not weak_lexical_reference(expanded)
        with_store.delete(match.id)
        assert not retriever.revalidate(expanded).hits
    finally:
        with_store.close()


class _Planner:
    def __init__(self, status: str, anchors: tuple[tuple[int, str], ...] = ()) -> None:
        self.choice = ReferenceResolution.model_validate({
            "status": status,
            "anchors": [{"topic_index": index, "quote": text} for index, text in anchors],
        })
        self.calls = 0

    async def resolve(self, question: str, candidates: tuple[str, ...]) -> ReferenceAttempt:
        self.calls += 1
        return ReferenceAttempt(self.choice)


@pytest.fixture
def name_pair():
    store = PersistentMemoryStore.in_memory()
    try:
        short = store.create("オリオン灯の目印は紫。", timeline=MemoryTimeline(topic="オリオン灯"))[0]
        long = store.create("オリオン灯台の目印は黄色。", timeline=MemoryTimeline(topic="オリオン灯台"))[0]
        yield store, (short.id, long.id)
    finally:
        store.close()


def _hist(*texts: str) -> tuple[ConversationMessage, ...]:
    return tuple(ConversationMessage("user", msg) for msg in texts)


def _query(store, question, history, planner, *, shared=False):
    plan = plan_memory_query(question, history, "general", shared_visual=shared)
    return asyncio.run(retrieve_for_turn(
        MemoryRetriever(store), question, plan, reference_candidates(history),
        labels=tuple(item.timeline.topic for item in store.active() if item.timeline.topic),
        visible_count=len(store.active()), planner=planner, allow_history=not shared,
    ))


def test_unique_exact_local_anchor_survives_acknowledgements_without_extra_model(name_pair):
    store, (short_id, _) = name_pair
    history = _hist("オリオン灯を見せたいな。", "うん、そうなんだね。", "そうか。", "へえ。")
    planner = _Planner("ambiguous")
    recall = _query(store, "うん、あのとき一緒に選んだ目印は何色だった？", history, planner)
    assert recall.history_bound and planner.calls == recall.planner_calls == 0
    assert [hit.id for hit in recall.retrieval.hits] == [short_id]


def test_named_subject_skips_planner_and_does_not_select_extension(name_pair):
    store, (short_id, long_id) = name_pair
    history = _hist("オリオン灯台を作っている。", "オリオン灯もその近くにあります。")
    planner = _Planner("no_evidence")
    recall = _query(store, "オリオン灯の目印は何色だった？", history, planner)
    assert [hit.id for hit in recall.retrieval.hits] == [short_id]
    comparison = _query(store, "オリオン灯とオリオン灯台の目印はそれぞれ何色？", history, planner)
    assert {hit.id for hit in comparison.retrieval.hits} == {short_id, long_id}
    assert planner.calls == 0


def test_an_untagged_newer_topic_prevents_assuming_the_older_tag(name_pair):
    store, _ = name_pair
    history = _hist("オリオン灯の支度ができた。", "別の話だけど、風鈴を展示したよ。")
    planner = _Planner("no_evidence")
    recall = _query(store, "その目印は何色だった？", history, planner)
    assert recall.retrieval.selection == "ambiguous" and not recall.retrieval.hits
    assert planner.calls == recall.planner_calls == 1


def test_two_topics_need_evidence_not_just_recency(name_pair):
    store, (short_id, long_id) = name_pair
    history = _hist("オリオン灯を直した。", "オリオン灯台も直した。", "同じ夜だった。")
    planner = _Planner("ambiguous")
    undecided = _query(store, "あれの目印は何色だった？", history, planner)
    assert not undecided.retrieval.hits
    assert undecided.retrieval.selection == "ambiguous"

    invalid = _Planner("resolved", ((1, "オリオン灯"),))
    wrong = _query(store, "あれの目印は何色だった？", history, invalid)
    assert wrong.retrieval.selection == "ambiguous" and not wrong.retrieval.hits

    planner = _Planner("resolved", ((0, "オリオン灯"), (1, "オリオン灯台")))
    comparison = _query(store, "その二つの目印はそれぞれ何色だった？", history, planner)
    assert comparison.retrieval.query_mode == "semantic_referent"
    assert {hit.id for hit in comparison.retrieval.hits} == {short_id, long_id}
    assert planner.calls == comparison.planner_calls == 1
    only_one = _Planner("resolved", ((0, "オリオン灯"),))
    incomplete = _query(store, "その二つの目印はそれぞれ何色だった？", history, only_one)
    assert incomplete.retrieval.selection == "ambiguous" and not incomplete.retrieval.hits


def test_sensitive_and_visual_references_do_not_call_external_planner(name_pair):
    store, _ = name_pair
    history = _hist("オリオン灯とオリオン灯台について", "メールは someone@example.com です。")
    planner = _Planner("resolved", ((0, "オリオン灯"),))
    private = _query(store, "あれの目印は何色だった？", history, planner)
    separate_image = _query(store, "その物は何色？", history, planner, shared=True)
    assert planner.calls == 0
    assert not private.retrieval.hits and not separate_image.retrieval.hits
    assert separate_image.retrieval.query_mode == "no_retrieval"


def test_planner_is_cancellable_without_recovery():
    async def run():
        entered = asyncio.Event()
        released = asyncio.Event()

        class WaitingPlanner:
            async def resolve(self, question, candidates):
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    released.set()

        store = PersistentMemoryStore.in_memory()
        try:
            question = "あれの目印は何色だった？"
            history = _hist("オリオン灯の支度。", "オリオン灯台も見た。")
            task = asyncio.create_task(retrieve_for_turn(
                MemoryRetriever(store), question, plan_memory_query(question, history, "general"),
                reference_candidates(history), labels=("オリオン灯", "オリオン灯台"),
                visible_count=2, planner=WaitingPlanner(),
            ))
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert released.is_set()
        finally:
            store.close()

    asyncio.run(run())


def test_temporal_planner_distinguishes_current_comparison_and_japanese_dates():
    assert plan_memory_query("前の段階から今はどうなった？", (), "general").temporal == "current"
    timeline = plan_memory_query("前回と現行の違いを説明して", (), "general")
    assert timeline.temporal == "comparison"
    exact = plan_memory_query("2026年 10月 3日は何を使っていた？", (), "general")
    assert exact.on_date == date(2026, 10, 3)
    assert plan_memory_query("先週は何を使っていた？", (), "general").on_date is None
    advisory = "新しい電源なしで進めるには？前に決めた材料と電源の制約を踏まえて。"
    assert plan_memory_query(advisory, (), "development").temporal is None


def test_historical_history_is_time_scoped_and_revocation_clears_it():
    class RecordingMock(MockProvider):
        context: DialogueContext

        async def generate_reply(
            self, message: str, context: DialogueContext, response_style: ResponseStyle, request_id: str,
        ) -> ProviderReply:
            self.context = context
            return await super().generate_reply(message, context, response_style, request_id)

    store = PersistentMemoryStore.in_memory()
    former, _ = store.create(
        "試作ランプは紫色だった。", timeline=MemoryTimeline(
            topic="試作ランプ", attribute="配色", valid_from=datetime(2024, 11, 1, tzinfo=UTC),
            valid_until=datetime(2024, 11, 5, tzinfo=UTC),
        ),
    )
    store.create(
        "試作ランプはいま黄色。", timeline=MemoryTimeline(
            topic="試作ランプ", attribute="配色", valid_from=datetime(2024, 11, 5, tzinfo=UTC),
        ),
    )
    marker = "この返信は古い承認内容を参照した。"
    session = "synthetic-history-window"
    conversation = ConversationMemoryStore()
    conversation.append_turn(
        session, "試作ランプの亜種を見た。", marker,
        ((former.id, former.revision, former.content_hash),),
    )
    provider = RecordingMock()
    app = create_app(Settings(), provider=provider, conversation_store=conversation, persistent_memory_store=store)
    with TestClient(app) as client:
        def context_has_marker(message: str) -> bool:
            response = client.post("/api/dialogue", json={
                "session_id": session, "message": message, "adaptive_context": True,
            })
            assert response.status_code == 200
            return any(row.content == marker for row in provider.context.recent_messages)

        previous = "2024年11月2日の試作ランプの配色は？"
        assert context_has_marker(previous)
        assert not context_has_marker("試作ランプの現在の配色は？")
        assert client.delete(f"/api/memories/{former.id}").is_success
        assert not context_has_marker(previous)


def test_past_follow_up_keeps_owner_subject_but_not_current_assistant_evidence():
    store = PersistentMemoryStore.in_memory()
    topic = "オリオン灯"
    store.create(
        "2025年11月1日時点、オリオン灯の色設定は琥珀色で、まだ未完成だった。",
        timeline=MemoryTimeline(
            topic=topic, attribute="配色", valid_from=datetime(2025, 11, 1, tzinfo=UTC),
            valid_until=datetime(2025, 11, 10, tzinfo=UTC),
        ),
    )
    current, _ = store.create(
        "2025年11月10日にオリオン灯が完成。最終的な色設定は群青色になった。",
        timeline=MemoryTimeline(
            topic=topic, attribute="配色", valid_from=datetime(2025, 11, 10, tzinfo=UTC),
        ),
    )
    constraint, _ = store.create(
        "オリオン灯はUSB給電だけに制限する。電源の増設はしない。",
        timeline=MemoryTimeline(
            topic=topic, attribute="電源", valid_from=datetime(2025, 11, 3, tzinfo=UTC),
        ),
    )
    store.create(
        "別作品のオリオン灯台は、最終的な色を黄色に決めた。",
        timeline=MemoryTimeline(topic="オリオン灯台", attribute="配色"),
    )
    decision, _ = store.create(
        "オリオン灯の光をやわらげるため、しずくと半透明の紙を重ねる案を選んだ。",
        kind="episodic",
        timeline=MemoryTimeline(topic=topic, horizon="episode", occurred_at=datetime(2025, 11, 6, tzinfo=UTC)),
    )
    session = "synthetic-scope-reference"
    conversation = ConversationMemoryStore()
    conversation.append_turn(
        session, "次はオリオン灯について、光をやわらげた工夫のことを聞くね。", "群青色で完成したよ。",
        (
            (current.id, current.revision, current.content_hash),
            (constraint.id, constraint.revision, constraint.content_hash),
        ),
    )
    app = create_app(Settings(), conversation_store=conversation, persistent_memory_store=store)
    with TestClient(app) as client:
        response = client.post("/api/dialogue", json={
            "session_id": session, "message": "うん、あのとき一緒に選んだ工夫、何だった？", "adaptive_context": True,
        })
        assert response.status_code == 200
        trace = response.json()["ai_context"]
        assert trace["retrieval_mode"] == "recent_referent"
        ids = [ref["id"] for ref in trace["memory_refs"]]
        assert ids and ids[0] == decision.id
        assert current.id not in ids and constraint.id not in ids
        assert trace["retrieval_planner_calls"] == 0
