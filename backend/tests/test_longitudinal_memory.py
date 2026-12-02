from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.longitudinal_memory import (
    ConsolidationCandidate,
    GroundingExcerpt,
    MemoryTimeline,
    SemanticConsolidation,
    consolidate_memories,
)
from app.longitudinal_memory_routes import consolidation_router
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import MemoryRevisionError, PersistentMemoryStore

_DAY_1 = datetime(2026, 11, 29, 6, tzinfo=UTC)
_DAY_2 = _DAY_1 + timedelta(days=1)
_APPROVED_TEXT = "白波プロジェクト：地図の配色を選び、翌日ルート表示を追加した。"


class _Clock:
    tick = _DAY_2

    def __call__(self) -> datetime:
        return self.tick


def _create_example(store: PersistentMemoryStore) -> tuple[str, str]:
    first, _ = store.create(
        "架空の白波プロジェクトで地図の配色を選んだ。",
        kind="episodic",
        facet="project",
        timeline=MemoryTimeline(horizon="episode", occurred_at=_DAY_1, topic="白波", scope="試作"),
    )
    second, _ = store.create(
        "架空の白波プロジェクトでルート表示を追加した。",
        facet="project",
        timeline=MemoryTimeline(horizon="ongoing", occurred_at=_DAY_2, topic="白波", scope="試作"),
    )
    return first.id, second.id


def test_multi_day_review_reopen_recall_and_correction(tmp_path: Path) -> None:
    path = tmp_path / "episodes.sqlite3"
    clock = _Clock()
    with_close = PersistentMemoryStore(path, clock=clock)
    first, second = _create_example(with_close)
    proposal = consolidate_memories(with_close, (second, first))
    assert with_close.count() == 2
    assert [row.id for row in proposal.evidence] == [first, second]
    assert "2026-11-29の出来事" in proposal.content
    assert "2026-11-30の出来事" in proposal.content
    assert proposal.timeline.topic == "白波"
    assert proposal.timeline.scope == "試作"
    summary, created = with_close.create_consolidated(_APPROVED_TEXT, proposal.sources, timeline=proposal.timeline)
    assert created
    assert set(summary.lineage) == set(proposal.sources)
    with_close.write_embedding_cache("fixture", 2, [(summary, bytes(8))])
    with_close.close()

    clock.tick += timedelta(days=3)
    reopened = PersistentMemoryStore(path, clock=clock)
    assert reopened.get(summary.id) == summary
    assert reopened.get(first) == proposal.evidence[0]
    retriever = MemoryRetriever(reopened)
    retrieval = asyncio.run(retriever.retrieve(_APPROVED_TEXT))
    assert retrieval.hits[0].id == summary.id
    assert summary.id in reopened.read_embedding_cache("fixture", 2)
    assert reopened.update(first, "訂正：地図の配色はまだ決まっていない。", expected_revision=1)
    assert reopened.get(summary.id) is None
    assert summary.id not in {hit.id for hit in retriever.revalidate(retrieval).hits}
    assert not reopened.read_embedding_cache("fixture", 2)
    reopened.write_embedding_cache("fixture", 2, [(summary, bytes(8))])
    assert not reopened.read_embedding_cache("fixture", 2)
    with pytest.raises(MemoryRevisionError):
        reopened.create_consolidated(_APPROVED_TEXT, proposal.sources, timeline=proposal.timeline)
    reopened.close()

    with sqlite3.connect(path) as sqlite_connection:
        assert sqlite_connection.execute("SELECT COUNT(*) FROM memory_lineage").fetchone() == (0,)
        assert sqlite_connection.execute(
            "SELECT COUNT(*) FROM memories WHERE id = ?", (summary.id,),
        ).fetchone() == (0,)


@pytest.mark.parametrize("action", ["disable", "delete"])
def test_withdrawal_cannot_resurrect_derived_memory(action: str) -> None:
    store = PersistentMemoryStore.in_memory()
    ids = _create_example(store)
    proposal = consolidate_memories(store, ids)
    summary, _ = store.create_consolidated(_APPROVED_TEXT, proposal.sources, timeline=proposal.timeline)
    if action == "disable":
        store.set_enabled(ids[0], False, expected_revision=1)
        store.set_enabled(ids[0], True, expected_revision=2)
    else:
        store.delete(ids[0])
        store.create(proposal.evidence[0].content)
    assert summary.id not in {row.id for row in store.active()}
    assert summary.id not in {row.id for row in store.list()}
    with pytest.raises(MemoryRevisionError):
        store.create_consolidated(_APPROVED_TEXT, proposal.sources, timeline=proposal.timeline)


def test_sources_are_distinct_active_roots_not_temporary() -> None:
    clock = _Clock()
    store = PersistentMemoryStore(":memory:", clock=clock)
    first, second = _create_example(store)
    with pytest.raises(ValueError, match="異なる"):
        consolidate_memories(store, (first, first))
    temp, _ = store.create(
        "今日だけ白波の急ぎの打ち合わせがあります。",
        timeline=MemoryTimeline(horizon="temporary", expires_at=_DAY_2 + timedelta(hours=1)),
    )
    with pytest.raises(MemoryRevisionError):
        consolidate_memories(store, (first, temp.id))
    proposal = consolidate_memories(store, (first, second))
    summary, _ = store.create_consolidated(proposal.content, proposal.sources, timeline=proposal.timeline)
    with pytest.raises(MemoryRevisionError):
        consolidate_memories(store, (first, summary.id))
    clock.tick += timedelta(hours=1)
    assert temp.id not in {row.id for row in store.active()}
    assert not store.current_versions({temp.id: (temp.revision, temp.content)})
    assert store.get(temp.id) == temp  # the owner may still inspect/delete it


def test_consolidation_never_extends_source_expiry() -> None:
    clock = _Clock()
    store = PersistentMemoryStore(":memory:", clock=clock)
    original, _ = _create_example(store)
    expiry = _DAY_2 + timedelta(days=1)
    source, _ = store.create("時限付きの白波計画は今週まで。", timeline=MemoryTimeline(expires_at=expiry))
    proposal = consolidate_memories(store, (original, source.id))
    assert proposal.timeline.expires_at == expiry
    with pytest.raises(ValueError, match="延長"):
        store.create_consolidated(proposal.content, proposal.sources, timeline=MemoryTimeline())
    item, _ = store.create_consolidated(proposal.content, proposal.sources, timeline=proposal.timeline)
    clock.tick = expiry
    assert not store.get(item.id)
    assert not store.current_versions({item.id: (item.revision, item.content)})


def test_legacy_write_then_revert_does_not_restore_derivative(tmp_path: Path) -> None:
    path = tmp_path / "legacy-edit.sqlite3"
    store = PersistentMemoryStore(path)
    first, second = _create_example(store)
    proposal = consolidate_memories(store, (first, second))
    summary, _ = store.create_consolidated(proposal.content, proposal.sources, timeline=proposal.timeline)
    store.write_embedding_cache("fixture", 2, [(summary, bytes(8))])
    with sqlite3.connect(path) as legacy:
        legacy.execute("UPDATE memories SET content = '旧アプリから編集' WHERE id = ?", (first,))
        legacy.execute("UPDATE memories SET content = ? WHERE id = ?", (proposal.evidence[0].content, first))
    assert store.get(first).revision == 3
    assert not store.get(summary.id)
    assert not store.current_versions({summary.id: (summary.revision, summary.content)})
    assert not store.read_embedding_cache("fixture", 2)
    with pytest.raises(MemoryRevisionError):
        store.create_consolidated(proposal.content, proposal.sources, timeline=proposal.timeline)


def test_route_requires_approval_and_returns_evidence_provenance() -> None:
    store = PersistentMemoryStore.in_memory()
    first, second = _create_example(store)
    app = FastAPI()
    app.include_router(consolidation_router(store))
    with TestClient(app) as client:
        response = client.post("/api/memory-consolidation/propose", json={"source_ids": [second, first]})
        assert response.status_code == 200
        proposal = response.json()
        assert [row["id"] for row in proposal["evidence"]] == [first, second]
        assert proposal["origin"] == "extractive"
        assert store.count() == 2
        body = {name: proposal[name] for name in ("timeline", "sources")}
        body["content"] = _APPROVED_TEXT
        approved = client.post("/api/memory-consolidation/approve", json=body)
        assert approved.status_code == 200
        assert approved.json()["created"]
        assert approved.json()["item"]["content"] == _APPROVED_TEXT
        assert {row["id"] for row in approved.json()["item"]["lineage"]} == {first, second}
        assert not client.post("/api/memory-consolidation/approve", json=body).json()["created"]
        store.set_enabled(second, False)
        assert client.post("/api/memory-consolidation/approve", json=body).status_code == 409


@pytest.mark.parametrize("correct_quotes", [True, False])
def test_semantic_planner_requires_explicit_opt_in_and_exact_coverage(correct_quotes: bool) -> None:
    store = PersistentMemoryStore.in_memory()
    ids = _create_example(store)

    class Planner:
        calls = 0

        async def synthesize(self, candidate: ConsolidationCandidate) -> SemanticConsolidation:
            self.calls += 1
            return SemanticConsolidation(
                content=_APPROVED_TEXT,
                evidence=[GroundingExcerpt(
                    source_id=source.id, quote=source.content if correct_quotes else "存在しない引用",
                ) for source in candidate.evidence],
            )

    planner = Planner()
    app = FastAPI()
    app.include_router(consolidation_router(store, planner=planner))
    with TestClient(app) as client:
        no_consent = client.post("/api/memory-consolidation/propose", json={"source_ids": ids})
        assert no_consent.json()["origin"] == "extractive"
        assert planner.calls == 0
        opted_in = client.post("/api/memory-consolidation/propose", json={"source_ids": ids, "allow_external": True})
        expected = "semantic" if correct_quotes else "extractive"
        assert opted_in.json()["origin"] == expected
        assert opted_in.json()["fallback"] == (None if correct_quotes else "proposal_failed")
        assert planner.calls == 1
        assert store.count() == 2


def test_semantic_proposal_cannot_return_after_its_source_is_withdrawn() -> None:
    async def run() -> None:
        store = PersistentMemoryStore.in_memory()
        first, second = _create_example(store)
        started, resume = asyncio.Event(), asyncio.Event()

        class Planner:
            async def synthesize(self, candidate: ConsolidationCandidate) -> SemanticConsolidation:
                started.set()
                await resume.wait()
                return SemanticConsolidation(
                    content=_APPROVED_TEXT,
                    evidence=[
                        GroundingExcerpt(source_id=source.id, quote=source.content) for source in candidate.evidence
                    ],
                )

        app = FastAPI()
        app.include_router(consolidation_router(store, planner=Planner()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            task = asyncio.create_task(client.post(
                "/api/memory-consolidation/propose", json={"source_ids": [first, second], "allow_external": True},
            ))
            await asyncio.wait_for(started.wait(), timeout=2)
            assert store.delete(first)
            resume.set()
            assert (await asyncio.wait_for(task, timeout=2)).status_code == 409
            assert store.count() == 1

    asyncio.run(run())
