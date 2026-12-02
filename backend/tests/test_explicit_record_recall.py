from __future__ import annotations

import asyncio

from app.living_policy import plan_memory_query
from app.longitudinal_memory import MemoryTimeline
from app.memory_retrieval import MemoryRetriever
from app.openai_memory_reference import TurnRecall, retrieve_for_turn
from app.persistent_memory import PersistentMemoryStore

_QUERY = "作業の休憩で飲むもの、何と登録していたか覚えてる？"


def _recall(store: PersistentMemoryStore, query: str) -> TurnRecall:
    active = store.active()
    return asyncio.run(retrieve_for_turn(
        MemoryRetriever(store), query, plan_memory_query(query, (), "general"), (),
        labels=tuple(row.timeline.topic for row in active if row.timeline.topic),
        visible_count=len(active), planner=None,
    ))


def test_specific_unlabelled_record_matches_without_generic_recording_words() -> None:
    store = PersistentMemoryStore.in_memory()
    try:
        tea, _ = store.create("作業の休憩で飲むものはほうじ茶。")
        store.create("銀色と登録したのは誤りだった。")
        result = _recall(store, _QUERY)
        assert not result.history_bound
        assert [hit.id for hit in result.retrieval.hits] == [tea.id]
    finally:
        store.close()


def test_stock_terms_and_disconnected_bigrams_do_not_replace_a_disabled_record() -> None:
    store = PersistentMemoryStore.in_memory()
    try:
        tea, _ = store.create(
            "作業の休憩で飲むものはほうじ茶と登録した。", timeline=MemoryTimeline(topic="休憩の飲み物"),
        )
        store.set_enabled(tea.id, False, expected_revision=tea.revision)
        store.create("星時計の針の現在の色は真珠色。銀色と登録したのは誤りだった。")
        store.create("作業が終わって片づけを済ませたあとに飲むのはジャスミン茶。")
        result = _recall(store, _QUERY)
        assert not result.history_bound
        assert result.retrieval.query_mode == "literal"
        assert result.retrieval.selection == "missing_evidence"
        assert result.retrieval.hits == result.retrieval.snippets == ()
    finally:
        store.close()


def test_declared_subject_keeps_its_existing_explicit_lookup_path() -> None:
    store = PersistentMemoryStore.in_memory()
    try:
        record, _ = store.create("備品は音叉。", timeline=MemoryTimeline(topic="七草通りの稽古場", attribute="備品"))
        store.create("備品は三脚。", timeline=MemoryTimeline(topic="七草通りの展示室", attribute="備品"))
        result = _recall(store, "七草通りの稽古場の備品は何と登録していたか覚えてる？")
        assert [hit.id for hit in result.retrieval.hits] == [record.id]
    finally:
        store.close()


def test_registered_fee_requires_amount_evidence_not_merely_same_event() -> None:
    store = PersistentMemoryStore.in_memory()
    try:
        store.create("第三会議室に集合する。", timeline=MemoryTimeline(topic="丘波講座", attribute="集合場所"))
        query = "丘波講座の受講料を確かに登録していたら教えて。"
        assert _recall(store, query).retrieval.selection == "missing_evidence"
        cost, _ = store.create("受講料は500円です。", timeline=MemoryTimeline(topic="丘波講座", attribute="受講料"))
        assert [item.id for item in _recall(store, query).retrieval.hits] == [cost.id]
    finally:
        store.close()
