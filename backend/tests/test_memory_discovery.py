from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.longitudinal_memory import (
    DISCOVERY_TEXT_CHARS,
    DiscoveryEvidence,
    DiscoveryGroup,
    MemoryTimeline,
    SemanticMemoryDiscovery,
    suggested_groups,
    verified_groups,
)
from app.longitudinal_memory_routes import consolidation_router
from app.openai_consolidation import OpenAIConsolidationPlanner
from app.persistent_memory import PersistentMemory, PersistentMemoryStore


@dataclass
class _Planner:
    result: SemanticMemoryDiscovery
    seen: tuple[PersistentMemory, ...] = ()

    async def discover(self, records: tuple[PersistentMemory, ...]) -> SemanticMemoryDiscovery:
        self.seen = records
        return self.result


def _evidence(row: PersistentMemory, quote: str | None = None) -> DiscoveryEvidence:
    return DiscoveryEvidence(id=row.id, revision=row.revision, quote=quote or row.content[:100])


def _group(*items: DiscoveryEvidence, relation: str = "related") -> DiscoveryGroup:
    return DiscoveryGroup.model_validate({"topic": "夜の道案内", "relation": relation, "evidence": list(items)})


def _seeds(*records: PersistentMemory) -> list[dict[str, object]]:
    return [{"id": row.id, "revision": row.revision} for row in records]


def test_discovery_is_opt_in_scope_bounded_grounded_and_read_only() -> None:
    store = PersistentMemoryStore.in_memory()
    first, _ = store.create("宵路プロジェクトで青い経路線を試した", facet="project")
    second, _ = store.create("夜道案内の試作で曲がり角の目印を加えた", facet="project")
    omitted, _ = store.create("紙の地図帳のページを修理した")
    unsafe, _ = store.create("本文は普通の試作記録", timeline=MemoryTimeline(scope="秘密鍵"))
    planner = _Planner(SemanticMemoryDiscovery(groups=[
        _group(_evidence(first), _evidence(second)),
        _group(_evidence(first), _evidence(omitted)),
        _group(_evidence(first), _evidence(second, "原文に存在しない言葉")),
    ]))
    app = FastAPI()
    app.include_router(consolidation_router(store, planner=planner))
    with TestClient(app) as client:
        seeds = _seeds(first, second, unsafe)
        assert client.get("/api/memory-consolidation/suggested").json() == []
        for consent in (False, 1, "true"):
            assert client.post("/api/memory-consolidation/discover", json={
                "sources": seeds, "allow_external": consent,
            }).status_code == 422
        assert not planner.seen
        response = client.post("/api/memory-consolidation/discover", json={
            "sources": seeds, "allow_external": True,
        })
        assert response.status_code == 200
        assert response.json()["attempted_sources"] == 2
        assert response.json()["groups"] == [planner.result.groups[0].model_dump(mode="json")]
        assert planner.seen == (first, second)
        assert store.count() == 4


def test_discovery_checks_prefix_scopes_distinctness_and_completed_sources() -> None:
    store = PersistentMemoryStore.in_memory()
    first, _ = store.create("説明のときはゆっくり話してほしい", timeline=MemoryTimeline(scope="技術"))
    second, _ = store.create("雑談ではテンポよく話したい", timeline=MemoryTimeline(scope="雑談"))
    third, _ = store.create("試作に使った言葉" * 40 + "入力しなかった末尾", timeline=MemoryTimeline(scope="技術"))
    source_pool = store.active()
    formatted = _group(_evidence(first), _evidence(second), relation="contrast")
    proposal = SemanticMemoryDiscovery(groups=[
        _group(_evidence(first), _evidence(second)),
        _group(_evidence(first), _evidence(third, "入力しなかった末尾")),
        formatted,
    ])
    assert verified_groups(proposal, source_pool, source_pool) == [formatted]
    dup = SemanticMemoryDiscovery(groups=[_group(_evidence(first), _evidence(first))])
    assert not verified_groups(dup, source_pool, source_pool)
    wrong_revision = _evidence(second).model_copy(update={"revision": second.revision + 1})
    assert not verified_groups(
        SemanticMemoryDiscovery(groups=[_group(_evidence(first), wrong_revision, relation="contrast")]),
        source_pool, source_pool,
    )


def test_canonical_topic_local_suggestions_do_not_merge_scopes() -> None:
    store = PersistentMemoryStore.in_memory()
    first, _ = store.create("作業台の配色を試した", timeline=MemoryTimeline(
        horizon="episode", topic="Ｓｅａ　Ｆｏａｍ", scope="作業用", occurred_at="2026-01-01T00:00:00Z",
    ))
    second, _ = store.create("作業台の目印をそろえた", timeline=MemoryTimeline(
        horizon="episode", topic="sea foam", scope="作業用", occurred_at="2026-01-02T00:00:00Z",
    ))
    store.create("絵についての雑談", timeline=MemoryTimeline(
        horizon="episode", topic="Sea Foam", scope="雑談", occurred_at="2026-01-03T00:00:00Z",
    ))
    suggested = suggested_groups(store)
    assert len(suggested) == 1
    assert suggested[0][1] == (second.id, first.id)


def test_discovery_drops_stale_snapshot_before_and_after_model_work() -> None:
    async def run() -> None:
        store = PersistentMemoryStore.in_memory()
        first, _ = store.create("以前は短い説明を希望した")
        second, _ = store.create("現在は事情の詳しい整理を希望する")
        start, finish = asyncio.Event(), asyncio.Event()

        class Planner:
            async def discover(self, records: tuple[PersistentMemory, ...]) -> SemanticMemoryDiscovery:
                start.set()
                await finish.wait()
                return SemanticMemoryDiscovery(groups=[_group(*(_evidence(row) for row in records), relation="change")])

        app = FastAPI()
        app.include_router(consolidation_router(store, planner=Planner()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = "/api/memory-consolidation/discover"
            body = {"sources": _seeds(first, second), "allow_external": True}
            pending = asyncio.create_task(client.post(path, json=body))
            await asyncio.wait_for(start.wait(), timeout=2)
            store.update(first.id, "以前は長い説明を希望した", expected_revision=first.revision)
            finish.set()
            assert (await asyncio.wait_for(pending, timeout=2)).status_code == 409
            start.clear()
            assert (await client.post(path, json=body)).status_code == 409
            assert not start.is_set()
            selected = await client.post("/api/memory-consolidation/propose", json={
                "source_ids": [first.id, second.id], "expected_sources": body["sources"],
            })
            assert selected.status_code == 409

    asyncio.run(run())


def test_openai_discovery_adapter_sends_one_bounded_structured_request_without_storage() -> None:
    store = PersistentMemoryStore.in_memory()
    first, _ = store.create("合成記録で確かめた同じ模様" * 30)
    second, _ = store.create("合成資料の図案を別表記で使った")
    proposal = SemanticMemoryDiscovery(groups=[_group(_evidence(first), _evidence(second))])
    call = AsyncMock(return_value=SimpleNamespace(
        status="completed", output_parsed=proposal, model="gpt-6-luna", usage=None,
    ))
    with patch("app.openai_consolidation.build_personal_openai", return_value=SimpleNamespace(
        responses=SimpleNamespace(parse=call),
    )) as client:
        adapter = OpenAIConsolidationPlanner(Settings(
            openai_api_key="test", experience_consolidation_model="gpt-6-luna",
        ))
        result = asyncio.run(adapter.discover((first, second)))
    assert result.proposal == proposal
    assert result.run.calls == 1
    assert client.call_args.kwargs["max_retries"] == 0
    call.assert_awaited_once()
    sent = call.call_args.kwargs
    assert sent["text_format"] is SemanticMemoryDiscovery and sent["store"] is False
    assert sent["max_output_tokens"] == 1400
    payload = json.loads(sent["input"])
    assert payload[0]["text"] == first.content[:DISCOVERY_TEXT_CHARS]
    assert payload[0]["revision"] == first.revision
    assert payload[0]["timeline"]["horizon"] == "stable"


@pytest.mark.parametrize("wrong_count", [1, 13])
def test_discovery_count_is_bounded(wrong_count: int) -> None:
    store = PersistentMemoryStore.in_memory()
    first, _ = store.create("合成資料を比較した")
    app = FastAPI()
    planner = _Planner(SemanticMemoryDiscovery(groups=[]))
    app.include_router(consolidation_router(store, planner=planner))
    with TestClient(app) as client:
        assert client.post("/api/memory-consolidation/discover", json={
            "sources": _seeds(first) * wrong_count, "allow_external": True,
        }).status_code == 422
    assert not planner.seen
