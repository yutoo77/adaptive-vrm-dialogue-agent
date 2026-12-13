from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.conversation import ConversationMemoryStore, DialogueContext
from app.living_policy import MemoryQuery, plan_memory_query
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider

_NOW = datetime(2026, 6, 19, tzinfo=UTC)
_START_CURRENT = "2026-06-12T00:00:00+09:00"
_QUESTION = "水鏡標の色は何色？"


def _new_store() -> PersistentMemoryStore:
    return PersistentMemoryStore(":memory:", clock=lambda: _NOW)


def _state(topic: str = "水鏡標", **bounds: str) -> MemoryTimeline:
    return MemoryTimeline.model_validate({"topic": topic, "attribute": "色", "horizon": "ongoing", **bounds})


def _find(retriever: MemoryRetriever, query: str = _QUESTION, **timing):
    return asyncio.run(retriever.retrieve(query, plan=MemoryQuery(query, "literal", "general", **timing)))


def test_approved_states_use_japanese_calendar_day_and_keep_current_distinct() -> None:
    store = _new_store()
    old, _ = store.create("緑色です。", timeline=_state(valid_until=_START_CURRENT))
    late, _ = store.create("紫色です。", timeline=_state(valid_from=_START_CURRENT))
    store.create("白色です。", timeline=_state(valid_from="2026-07-01T00:00:00+09:00"))
    store.create("水鏡標台の色は黄色です。", timeline=_state("水鏡標台"))
    store.create("照明: 水鏡標台の色は黒色です。")
    store.create("水鏡標は百枚出荷した。", timeline=MemoryTimeline(topic="水鏡標"))
    retriever = MemoryRetriever(store)

    current = _find(retriever, temporal="current")
    assert [row.id for row in current.hits] == [late.id]
    assert current.snippets[0].provenance is not None
    assert current.snippets[0].provenance.valid_from == "2026-06-11T15:00:00+00:00"
    assert current.snippets[0].provenance.attribute == "色"
    assert [row.id for row in _find(retriever, temporal="past").hits] == [old.id]
    assert [row.id for row in _find(retriever, on_date=date(2026, 6, 11)).hits] == [old.id]
    assert [row.id for row in _find(retriever, on_date=date(2026, 6, 12)).hits] == [late.id]
    assert [row.id for row in _find(retriever, temporal="comparison").hits] == [old.id, late.id]
    assert not _find(retriever, on_date=date(2026, 7, 1)).hits


@pytest.mark.parametrize("query", (
    "前回と今回で変わった？", "当時の色が変わったのは今週？", "以前の説明で「今と比較」と言った？",
))
def test_comparison_requires_a_current_time_reference(query: str) -> None:
    assert plan_memory_query(query, (), "general").temporal != "comparison"


@pytest.mark.parametrize("comparison", (
    "以前と今を比べるとどう違う？", "当時といまではどう違う？",
    "以前と今でどう変わったっけ？", "前回といまでの変化は？",
))
def test_natural_then_and_now_comparison_resolves_both_approved_states(comparison: str) -> None:
    store = _new_store()
    try:
        old, _ = store.create("緑色です。", timeline=_state(valid_until=_START_CURRENT))
        current, _ = store.create("紫色です。", timeline=_state(valid_from=_START_CURRENT))
        query = f"水鏡標の色は{comparison}"
        plan = plan_memory_query(query, (), "general")
        assert plan.temporal == "comparison"
        result = asyncio.run(MemoryRetriever(store).retrieve(query, plan=plan))
        assert [item.id for item in result.hits] == [old.id, current.id]
    finally:
        store.close()


def test_same_topic_overlap_abstains_after_enrichment_without_removing_other_slots() -> None:
    store = _new_store()
    before, _ = store.create("紫色です。", timeline=_state(valid_from=_START_CURRENT))
    store.create("土台の組み立てを終えた。", timeline=MemoryTimeline(topic="水鏡標", attribute="組み立て"))
    retriever = MemoryRetriever(store)
    before_generation = _find(retriever, temporal="current")
    assert [hit.id for hit in before_generation.hits] == [before.id]

    store.create("緑色です。", timeline=_state(valid_from=_START_CURRENT))
    assert not retriever.revalidate(before_generation).hits
    conflicted = _find(retriever, temporal="current")
    assert not conflicted.hits and conflicted.selection == "ambiguous"
    assert [hit.content for hit in _find(retriever, "水鏡標の組み立ては今どうなった？").snippets] == [
        "土台の組み立てを終えた。",
    ]


def test_contested_current_preference_does_not_reach_dialogue_guidance_or_history() -> None:
    class RecordingMock(MockProvider):
        name = "openai"  # Exercise semantic guidance with a local fake; no credential or network.
        seen: DialogueContext

        async def generate_reply(self, message, context, response_style, request_id):
            self.seen = context
            return await super().generate_reply(message, context, response_style, request_id)

    store = _new_store()
    timeline = MemoryTimeline(topic="話し方", attribute="分量", valid_from=datetime(2026, 6, 1, tzinfo=UTC))
    original, _ = store.create("説明は短めが好み", facet="preference", timeline=timeline)
    conversation = ConversationMemoryStore()
    session = "synthetic-contested-dialogue"
    marker = "古い好みを受け取った時の応答。"
    conversation.append_turn(
        session, "相談を始める。", marker, ((original.id, original.revision, original.content_hash),),
    )
    provider = RecordingMock()
    app = create_app(Settings(), provider=provider, conversation_store=conversation, persistent_memory_store=store)
    with TestClient(app) as client:
        def ask(message: str) -> dict:
            response = client.post("/api/dialogue", json={
                "session_id": session, "message": message, "adaptive_context": True,
            })
            assert response.is_success
            return response.json()

        ask("窓の照明をどう設置するか一緒に考えたい。")
        assert "detail=less" in (provider.seen.acting_preferences or "")
        assert any(row.content == marker for row in provider.seen.recent_messages)

        store.create("説明は詳しめが好み", facet="preference", timeline=timeline)
        after = ask("話し方の分量はいまどうだった？")
        assert after["ai_context"]["retrieval_selection"] == "ambiguous"
        assert provider.seen.acting_preferences is None
        assert not provider.seen.relevant_memories
        assert not any(row.content == marker for row in provider.seen.recent_messages)


def test_historical_window_is_not_a_consent_override_or_an_implicit_rollback() -> None:
    clock = [datetime(2026, 6, 11, 14, 59, 59, tzinfo=UTC)]
    store = PersistentMemoryStore(":memory:", clock=lambda: clock[0])
    old, _ = store.create(
        "緑色です。", timeline=_state(valid_until=_START_CURRENT, expires_at="2026-06-13T00:00:00+09:00"),
    )
    latest, _ = store.create("紫色です。", timeline=_state(valid_from=_START_CURRENT))
    retriever = MemoryRetriever(store)
    snapshot = _find(retriever, temporal="current")
    assert [hit.id for hit in snapshot.hits] == [old.id]

    clock[0] = datetime(2026, 6, 11, 15, 0, 0, tzinfo=UTC)
    assert [row.id for row in store.active()] == [latest.id]
    assert {row.id for row in store.active(include_historical=True)} == {old.id, latest.id}
    assert not retriever.revalidate(snapshot).hits
    assert store.delete(latest.id)
    assert not _find(retriever, temporal="current").hits
    history = _find(retriever, temporal="past")
    assert [hit.id for hit in history.hits] == [old.id]
    store.set_enabled(old.id, False)
    assert not retriever.revalidate(history).hits
    assert not _find(retriever, on_date=date(2026, 6, 10)).hits
    store.set_enabled(old.id, True)
    assert _find(retriever, on_date=date(2026, 6, 10)).hits
    clock[0] = datetime(2026, 6, 13, tzinfo=UTC)
    assert not _find(retriever, on_date=date(2026, 6, 10)).hits


def test_exact_topic_beats_a_containing_name_and_keeps_both_when_each_is_named() -> None:
    store = _new_store()
    actual, _ = store.create("紫色です。", timeline=_state())
    decoy, _ = store.create("水鏡標台の塗り直し後は黄色です。", timeline=_state("水鏡標台"))
    retriever = MemoryRetriever(store)
    assert [hit.id for hit in _find(retriever).hits] == [actual.id]
    assert [hit.id for hit in _find(retriever, "水鏡標台の色は何色？").hits] == [decoy.id]
    both = _find(retriever, "水鏡標と水鏡標台、それぞれの色は何色？")
    assert {hit.id for hit in both.hits} == {actual.id, decoy.id}
    per_anchor = _find(
        retriever, "水鏡標と水鏡標台、それぞれの色は何色？", required_topics=("水鏡標",),
    )
    assert [hit.id for hit in per_anchor.hits] == [actual.id]
    assert store.delete(actual.id)
    assert not _find(retriever).hits


def test_corrupt_timeline_is_repairable_but_not_retrievable(tmp_path) -> None:
    path = tmp_path / "timeline.sqlite3"
    first = PersistentMemoryStore(path)
    archived, _ = first.create("緑色です。", timeline=_state(valid_until=_START_CURRENT))
    first.close()
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE memories SET timeline_json = ? WHERE id = ?", ('{"valid_until":"bad"}', archived.id))
    store = PersistentMemoryStore(path)
    row = store.get(archived.id)
    assert row is not None
    assert not store.active(include_historical=True)
    assert not store.current_versions({row.id: (row.revision, row.content)}, include_historical=True)


def test_interval_metadata_rejects_ambiguous_or_invalid_registration() -> None:
    with pytest.raises(ValidationError):
        MemoryTimeline(attribute="組み立て")
    with pytest.raises(ValidationError):
        MemoryTimeline(horizon="episode", valid_until=datetime.fromisoformat(_START_CURRENT))
    with pytest.raises(ValidationError):
        _state(valid_from="2026-06-12T00:00:00")
    with pytest.raises(ValidationError):
        _state(valid_from=_START_CURRENT, valid_until=_START_CURRENT)


def test_tuning_past_palette_can_read_a_labeled_nonstandard_color() -> None:
    store = _new_store()
    old, _ = store.create(
        "2025年11月1日時点、オリオン灯の色設定は琥珀色で、まだ未完成だった。",
        timeline=MemoryTimeline.model_validate({
            "topic": "オリオン灯", "attribute": "配色", "horizon": "stable",
            "valid_from": "2025-11-01T00:00:00+09:00", "valid_until": "2025-11-10T00:00:00+09:00",
            "occurred_at": "2025-11-01T12:00:00+09:00",
        }),
    )
    question = "オリオン灯について、2025年11月3日時点では何色の予定だった？当時の話だけ。"
    result = asyncio.run(MemoryRetriever(store).retrieve(question, plan=plan_memory_query(question, (), "general")))
    assert [hit.id for hit in result.hits] == [old.id]


def test_dated_color_uses_exact_declared_component_even_without_a_common_palette_word() -> None:
    store = _new_store()
    topic = "北窓の星時計"

    def record(attribute: str, value: str, *, present: bool = False):
        return store.create(value, timeline=MemoryTimeline.model_validate({
            "topic": topic, "attribute": attribute, "valid_from": (
                "2025-04-06T00:00:00+09:00" if present else "2025-04-01T00:00:00+09:00"
            ), "valid_until": None if present else "2025-04-06T00:00:00+09:00",
        }))[0]

    needle = record("針の色", f"{topic}は以前、針を青銅色にしていた。")
    seconds = record("秒針の色", "秒針は焦茶色にしていた。")
    record("枠の色", "木枠は朱色だった。")
    previous_revision = record("針の色", "今の針は銀色。", present=True)
    revised = store.update(
        previous_revision.id, "真珠色。", expected_revision=previous_revision.revision,
    )
    assert revised is not None
    current_seconds = record("秒針の色", "藍色。", present=True)
    question = f"{topic}は2025年4月3日時点で針は何色だった？当時だけ。"
    query = f"{topic}は2025年4月3日時点で秒針は何色だった？"
    retriever = MemoryRetriever(store)
    current = f"{topic}の針の現在の色は？色だけ。"
    current_result = _find(retriever, current, temporal="current")
    assert [(hit.id, hit.revision) for hit in current_result.hits] == [(revised.id, revised.revision)]
    assert [snippet.content for snippet in current_result.snippets] == ["真珠色。"]
    current_second = f"{topic}の秒針の今の色は？"
    assert [hit.id for hit in _find(retriever, current_second, temporal="current").hits] == [current_seconds.id]
    past = f"{topic}の針の当時の色は？"
    assert [hit.id for hit in _find(retriever, past, temporal="past").hits] == [needle.id]
    assert [hit.id for hit in _find(retriever, question, on_date=date(2025, 4, 3)).hits] == [needle.id]
    assert [hit.id for hit in _find(retriever, query, on_date=date(2025, 4, 3)).hits] == [seconds.id]
    assert not _find(retriever, f"{topic}全体は当時何色だった？", on_date=date(2025, 4, 3)).hits
    assert store.delete(seconds.id)
    assert not _find(retriever, query, on_date=date(2025, 4, 3)).hits
    assert store.delete(current_seconds.id)
    assert not _find(retriever, current_second, temporal="current").hits
    possessive = _find(retriever, f"{topic}の針は当時何色？", on_date=date(2025, 4, 3))
    assert [hit.id for hit in possessive.hits] == [needle.id]


def test_constraint_alias_and_confirmed_effect_do_not_retrieve_a_same_topic_color() -> None:
    store = _new_store()
    topic = "北窓の星時計"
    power, _ = store.create(f"{topic}には単四電池一つを使う。電池は増やさない。", timeline=MemoryTimeline(
        topic=topic, attribute="電源",
    ))
    store.create(f"{topic}の針の色は銀色に決定した。", timeline=MemoryTimeline(topic=topic, attribute="針の色"))
    episode = MemoryTimeline(topic=topic, horizon="episode")
    light, _ = store.create(
        f"しずくと相談し、{topic}は半透明フィルムで光を弱める方法にした。", timeline=episode,
    )
    store.create(f"{topic}は振動を抑えるため敷き板を追加する方法にした。", timeline=episode)
    retriever = MemoryRetriever(store)
    query = f"{topic}について、電池の制約と明るさを調整する工夫を一緒に確認したい。"
    assert [hit.id for hit in _find(retriever, query).hits] == [light.id, power.id]
    opposite = f"{topic}について、電池の制約と光量を上げる工夫を確認したい。"
    assert [hit.id for hit in _find(retriever, opposite).hits] == [power.id]


@pytest.mark.parametrize(("topic", "purpose", "decision", "field", "constraint", "use_case"), [
    ("オリオン灯", "光をやわらげる", "半透明の紙を重ねる案を選んだ", "電源", "USB給電だけ", "決めた材料"),
    ("静影パネル", "反響を抑える", "壁側に厚い布を付ける案を採用した", "予算", "四千五百円", "採用した方法"),
])
def test_compound_advice_needs_existing_constraint_and_relevant_decision(
    topic: str, purpose: str, decision: str, field: str, constraint: str, use_case: str,
) -> None:
    store = _new_store()
    store.create(f"{topic}の{field}の旧上限は八千円だった。", timeline=MemoryTimeline.model_validate({
        "topic": topic, "attribute": field, "valid_until": _START_CURRENT,
    }))
    state, _ = store.create(f"{topic}の{field}は{constraint}に制限する。", timeline=MemoryTimeline.model_validate({
        "topic": topic, "attribute": field, "valid_from": _START_CURRENT,
    }))
    episode = MemoryTimeline(horizon="episode", topic=topic)
    prior, _ = store.create(f"{topic}の{purpose}ため、しずくと{decision}。", timeline=episode)
    store.create(f"{topic}の外観では、仕上げの青を選んだ。", timeline=episode)
    store.create(f"{topic}の{purpose}案として透明な板を選んだわけではない。", timeline=episode)
    store.create(f"{topic}の高さは一メートル。", timeline=MemoryTimeline(topic=topic, attribute="高さ"))
    query = f"{topic}の{purpose}案を進めるには？前に{use_case}と{field}の条件を踏まえて。"
    plan = plan_memory_query(query, (), "general")
    result = asyncio.run(MemoryRetriever(store).retrieve(query, plan=plan))
    assert {hit.id for hit in result.hits} == {state.id, prior.id}
