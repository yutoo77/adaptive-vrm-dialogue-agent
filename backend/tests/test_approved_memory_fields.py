from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.living_policy import plan_memory_query
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import PersistentMemoryStore

NOW = datetime(2026, 6, 19, tzinfo=UTC)
TRANSITION = datetime(2026, 6, 12, tzinfo=UTC)


@pytest.fixture
def store():
    database = PersistentMemoryStore(":memory:", clock=lambda: NOW)
    yield database
    database.close()


def keep(store, topic, attr, text, **timeline):
    return store.create(text, timeline=MemoryTimeline(topic=topic, attribute=attr, **timeline))[0]


def retrieve(retriever, prompt, *, limit=3):
    return asyncio.run(retriever.retrieve(prompt, limit, plan=plan_memory_query(prompt, (), "general")))


def test_explicit_fields_are_bound_to_their_topics_and_keep_order(store):
    paper_format = keep(store, "白波通信", "ファイル形式", "タブで仕切った表です。")
    keep(store, "白波通信", "通知方法", "紙の封筒に入れて渡します。")
    other_format = keep(store, "白波通信実験室", "ファイル形式", "固定長のテキストです。")
    other_delivery = keep(store, "白波通信実験室", "通知方法", "掲示板の右上に出します。")
    keep(store, "白波通信室", "通知方法", "昼に口頭で申し送ります。")
    retriever = MemoryRetriever(store)

    separate = retrieve(retriever, "白波通信のファイル形式と白波通信実験室の通知方法を確認して。")
    assert [hit.id for hit in separate.hits] == [paper_format.id, other_delivery.id]
    assert [hit.reason for hit in separate.hits] == ["approved_field", "approved_field"]
    shared = retrieve(retriever, "白波通信と白波通信実験室、それぞれのファイル形式は？")
    assert [hit.id for hit in shared.hits] == [paper_format.id, other_format.id]
    assert not retrieve(retriever, "白波通信と白波通信実験室、ファイル形式は？").hits
    assert not retrieve(retriever, "白波通信のファイル形式ではなく通知方法を確認したい。").hits


def test_atomic_plan_does_not_pad_or_return_partial_results(store):
    first = keep(store, "藤野講座", "開催形式", "校舎の入口に集合です。")
    second = keep(store, "桐野講座", "開催形式", "パソコンから参加できます。")
    keep(store, "桐野講座", "担当者", "新田さんに決まった。")
    retriever = MemoryRetriever(store)
    prompt = "藤野講座と桐野講座、それぞれの開催形式を教えて。"
    result = retrieve(retriever, prompt)
    assert [hit.id for hit in result.hits] == [first.id, second.id]
    assert not retrieve(retriever, prompt, limit=1).hits
    assert not retrieve(retriever, "藤野講座と桐野講座、両方の担当者は？").hits

    store.set_enabled(second.id, False)
    checked = retriever.revalidate(result)
    assert checked.selection == "missing_evidence"
    assert checked.hits == checked.snippets == ()
    assert not retrieve(retriever, prompt).hits


def test_new_scope_does_not_turn_an_unscoped_result_into_a_false_statement(store):
    first = keep(store, "あけぼの会", "配布経路", "返却棚で渡す。", scope="資料班")
    retriever = MemoryRetriever(store)
    broad = retrieve(retriever, "あけぼの会の配布経路は？")
    scoped = retrieve(retriever, "資料班でのあけぼの会の配布経路は？")
    assert [hit.id for hit in broad.hits] == [first.id]
    assert [hit.id for hit in scoped.hits] == [first.id]

    second = keep(store, "あけぼの会", "配布経路", "帰り道で渡す。", scope="会計班")
    assert retriever.revalidate(broad).selection == "ambiguous"
    assert retriever.revalidate(scoped) == scoped
    query = "会計班でのあけぼの会の配布経路は？"
    assert [hit.id for hit in retrieve(retriever, query).hits] == [second.id]


def test_explicit_temporal_comparison_requires_two_approved_periods(store):
    previous = keep(store, "桃弓工房", "入稿形式", "圧縮フォルダに一つずつ入れる。", valid_until=TRANSITION)
    current = keep(store, "桃弓工房", "入稿形式", "ページごとに画像として保存する。", valid_from=TRANSITION)
    retriever = MemoryRetriever(store)
    question = "以前と今を比較したい。桃弓工房の入稿形式は？"
    result = retrieve(retriever, question)
    assert [hit.id for hit in result.hits] == [previous.id, current.id]

    store.delete(previous.id)
    assert not retriever.revalidate(result).hits
    assert not retrieve(retriever, question).hits
    assert [hit.id for hit in retrieve(retriever, "桃弓工房の入稿形式は？").hits] == [current.id]


def test_literal_scope_is_not_inferred_from_a_quotation(store):
    keep(store, "あけぼの会", "配布経路", "返却棚で渡す。", scope="資料班")
    keep(store, "あけぼの会", "配布経路", "帰り道で渡す。", scope="会計班")
    found = retrieve(MemoryRetriever(store), "『資料班』という例はいったん置いて、あけぼの会の配布経路は？")
    assert found.selection == "ambiguous"
    assert not found.hits


def test_dialogue_dispatch_uses_joint_binding_without_a_second_model_or_partial_context(store):
    first = keep(store, "白波通信", "帳票形式", "タブで仕切った表です。")
    keep(store, "白波通信", "通知方法", "封筒で渡します。")
    keep(store, "白波通信実験室", "帳票形式", "固定長のテキストです。")
    second = keep(store, "白波通信実験室", "通知方法", "掲示板に出します。")
    app = create_app(Settings(), persistent_memory_store=store)
    with TestClient(app) as client:
        def dispatch(prompt):
            response = client.post("/api/dialogue", json={
                "session_id": "synthetic-paired-evidence", "message": prompt, "adaptive_context": True,
            })
            assert response.is_success
            context = response.json()["ai_context"]
            assert context["retrieval_planner_calls"] == 0
            return context

        selected = dispatch("白波通信の帳票形式と、白波通信実験室の通知方法をまとめて。")
        assert [entry["id"] for entry in selected["memory_refs"]] == [first.id, second.id]
        assert [entry["method"] for entry in selected["memory_refs"]] == ["approved_field", "approved_field"]

        # One missing value is not grounds to quietly answer from its sibling or a lookalike.
        store.set_enabled(second.id, False)
        missing = dispatch("白波通信の帳票形式と、白波通信実験室の通知方法をまとめて。")
        assert missing["retrieval_selection"] == "missing_evidence"
        assert missing["memory_refs"] == missing["retrieved_memory_refs"] == []
