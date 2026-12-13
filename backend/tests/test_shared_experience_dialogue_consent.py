from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import httpx2
import pytest

import app.main as main_module
from app.automatic_evidence import AutomaticMemoryEvidence, OwnerMemorySignal
from app.config import Settings
from app.conversation import ConversationMemoryStore
from app.longitudinal_memory import MemoryTimeline, shared_decision_content
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.personal_openai import build_personal_openai

_NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
_TOPIC = "紙模型展示の目印"
_CHOICE = "雨色の紙札"
_REASON = "通路をふさがず読みやすかった"
_QUOTE = "合成の元発言は送信しない、うんこれにしよう"
_REPLY_MARKER = "合成の過去返答は再送しない"
_QUESTION = f"昨日一緒に決めた{_TOPIC}は何を選んだんだっけ？理由もじっくり確認したい。"
_SESSION = "synthetic_shared_dialogue"
_PURPOSE = "shared_experience_dialogue"


def _seed(store: PersistentMemoryStore):
    at = _NOW - timedelta(days=1)
    row, _ = store.save_automatic(
        shared_decision_content(_TOPIC, _CHOICE, _REASON),
        AutomaticMemoryEvidence(
            origin="owner_decision", decision_provenance="local_visual_grounded", date_precision="turn",
            signals=(OwnerMemorySignal(request_id="a" * 32, recorded_at=at, quote=_QUOTE),),
        ),
        kind="episodic", facet="detail",
        timeline=MemoryTimeline(horizon="episode", attribute="shared_decision", topic=_TOPIC, occurred_at=at),
    )
    return row


class _Wire:
    def __init__(self):
        self.payloads = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.block = False
        self.offline = False

    async def respond(self, request):
        assert str(request.url) == "https://api.openai.com/v1/responses"
        payload = json.loads(request.content)
        self.payloads.append(payload)
        if self.offline:
            raise httpx2.ConnectError("synthetic outage", request=request)
        if self.block:
            self.entered.set()
            await self.release.wait()
        text = json.dumps(payload["input"], ensure_ascii=False)
        output = {
            "reply": f"{_CHOICE}だったね。{_REPLY_MARKER}。" if _CHOICE in text else "確認できる記憶はないよ。",
            "performance": {
                "emotion": "gentle", "intensity": .4, "gesture": "none", "voice_style": "warm", "cues": [],
            },
            "direction": {
                "scene": "general", "intent": "reflection", "delivery": "steady",
                "focus": "partner", "topic_changed": False,
            },
        }
        return httpx2.Response(200, json={
            "object": "response", "id": "synthetic_response", "created_at": 0,
            "model": payload["model"], "status": "completed",
            "output": [{
                "id": "synthetic_message", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": json.dumps(output), "annotations": []}],
            }],
            "usage": {"input_tokens": 40, "output_tokens": 20, "total_tokens": 60},
        })


@asynccontextmanager
async def _app(tmp_path: Path, monkeypatch, *, conversation=None, learning=False, reopen=False):
    wire = _Wire()

    def factory(settings, **options):
        return build_personal_openai(settings, transport=httpx2.MockTransport(wire.respond), **options)

    monkeypatch.setattr("app.providers.build_personal_openai", factory)
    for component in ("openai_experience", "openai_semantic_memory", "openai_semantic_adaptation"):
        monkeypatch.setattr(f"app.{component}.build_personal_openai", factory)
    settings = Settings(
        provider="openai", openai_api_key="synthetic-only", openai_max_retries=0,
        experience_reflection_model="gpt-6-luna" if learning else None,
        openai_organization_id="org-syntheticTest", openai_project_id="proj_syntheticTest",
        openai_deep_model="gpt-6.2-astra", openai_deep_daily_calls=12, openai_deep_daily_usd=20,
    )
    store = PersistentMemoryStore(tmp_path / "synthetic.sqlite3", clock=lambda: _NOW)
    row = store.list()[0] if reopen else _seed(store)
    app = create_app(settings, persistent_memory_store=store, conversation_store=conversation)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
    ) as client:
        yield client, store, row, wire


async def _grant(client: httpx.AsyncClient, allowed: bool):
    before = await client.get("/api/learning-consents")
    assert before.status_code == 200
    current = before.json()[_PURPOSE]
    assert current["available"]
    response = await client.patch("/api/learning-consents", json={
        "purpose": _PURPOSE, "allowed": allowed, "expected_revision": current["revision"],
    })
    assert response.status_code == 200, response.text
    assert response.json()[_PURPOSE]["allowed"] is allowed
    return response.json()


async def _say(client: httpx.AsyncClient, *, deep=False, **options):
    # The current server grant, not a caller-supplied revision, authorizes dialogue reuse.
    return await client.post("/api/dialogue", json={
        "session_id": _SESSION, "message": _QUESTION, "deep_reasoning": deep, **options,
    })


def _assert_wire(payload, *, contains: str | None):
    text = json.dumps(payload, ensure_ascii=False)
    assert payload["store"] is False
    assert all(isinstance(item["content"], str) for item in payload["input"])
    assert not any(marker in text for marker in (_QUOTE, _REPLY_MARKER, "input_image", "image_url", "data:image"))
    if contains is not None:
        assert contains in text
    else:
        assert _CHOICE not in text and _REASON not in text
    return text


@pytest.mark.parametrize("deep", [False, True])
def test_actual_dialogue_transport_requires_current_independent_shared_grant(tmp_path, monkeypatch, deep):
    async def exercise():
        async with _app(tmp_path, monkeypatch) as (client, store, row, wire):
            assert (await _say(client, deep=deep)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=None)
            grants = await _grant(client, True)
            assert not grants["memory"]["allowed"] and not grants["adaptation"]["allowed"]
            for _ in range(2):
                response = await _say(client, deep=deep)
                assert response.status_code == 200, response.text
                text = _assert_wire(wire.payloads[-1], contains=_CHOICE)
                assert _REASON in text and "relevant_long_term_memories" in text
                assert wire.payloads[-1]["model"] == ("gpt-6.2-astra" if deep else "gpt-6.2-sol")
            assert (await _say(client, deep=deep, use_persistent_memory=False)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=None)
            assert store.get(row.id).revision == row.revision
            assert store.count() == 1  # Dialogue reuse is not learning or an additional write.

    asyncio.run(exercise())


def test_offline_provider_does_not_block_one_revocation_and_restart_keeps_the_others(tmp_path, monkeypatch):
    """A model outage is neither loss of Core nor a change of destination."""
    async def exercise():
        path = "/api/learning-consents"
        async with _app(tmp_path, monkeypatch, learning=True) as (client, _store, saved, wire):
            grants = await _grant(client, True)
            for purpose in ("memory", "adaptation"):
                reply = await client.patch(path, json={
                    "purpose": purpose, "allowed": True, "expected_revision": grants[purpose]["revision"],
                })
                assert reply.status_code == 200
                grants = reply.json()
            assert all(value["allowed"] for value in grants.values())
            assert (await _say(client)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=_CHOICE)
            wire.offline = True
            outage = await _say(client)
            assert outage.status_code == 503 and outage.json()["detail"]["code"] == "provider_unreachable"
            assert (await client.get(path)).json() == grants
            sent = len(wire.payloads)
            updated = await _grant(client, False)
            assert updated[_PURPOSE]["revision"] != grants[_PURPOSE]["revision"]
            for purpose in ("memory", "adaptation"):
                assert updated[purpose] == grants[purpose]
            assert len(wire.payloads) == sent

        async with _app(tmp_path, monkeypatch, learning=True, reopen=True) as (client, store, same, wire):
            assert same.id == saved.id and store.count() == 1
            assert (await client.get(path)).json() == updated
            assert not wire.payloads
            for deep in (False, True):
                assert (await _say(client, deep=deep)).status_code == 200
                _assert_wire(wire.payloads[-1], contains=None)
            assert len(wire.payloads) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("change", ["edit", "disable", "delete", "revoke"])
def test_api_memory_changes_remove_old_shared_context_and_dependent_history(tmp_path, monkeypatch, change):
    async def exercise():
        async with _app(tmp_path, monkeypatch) as (client, store, row, wire):
            await _grant(client, True)
            assert (await _say(client)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=_CHOICE)
            if change in {"edit", "disable"}:
                content = row.content.replace(_CHOICE, "生成りの紙札") if change == "edit" else row.content
                response = await client.patch(f"/api/memories/{row.id}", json={
                    "content": content, "expected_revision": row.revision, "enabled": change != "disable",
                })
                assert response.status_code == 200, response.text
            elif change == "delete":
                response = await client.delete(f"/api/memories/{row.id}?expected_revision={row.revision}")
                assert response.status_code == 200
            else:
                await _grant(client, False)
            assert (await _say(client)).status_code == 200
            text = _assert_wire(wire.payloads[-1], contains="生成りの紙札" if change == "edit" else None)
            assert _CHOICE not in text
            if change == "revoke":
                assert store.get(row.id) is not None  # Revocation does not silently delete the owner's memory.

    asyncio.run(exercise())


@pytest.mark.parametrize("boundary", ["prepare", "transport"])
def test_revocation_cannot_dispatch_or_commit_stale_shared_context(tmp_path, monkeypatch, boundary):
    async def exercise():
        async with _app(tmp_path, monkeypatch) as (client, store, row, wire):
            await _grant(client, True)
            wire.block = boundary == "transport"
            if boundary == "prepare":
                retrieve = main_module.retrieve_for_turn

                async def delayed_retrieve(*args, **kwargs):
                    result = await retrieve(*args, **kwargs)
                    wire.entered.set()
                    await wire.release.wait()
                    return result

                monkeypatch.setattr(main_module, "retrieve_for_turn", delayed_retrieve)
            pending = asyncio.create_task(_say(client))
            try:
                async with asyncio.timeout(5):
                    await wire.entered.wait()
                await _grant(client, False)
                wire.release.set()
                async with asyncio.timeout(5):
                    response = await pending
                assert response.status_code == 409, response.text
                assert len(wire.payloads) == (0 if boundary == "prepare" else 1)
            finally:
                wire.release.set()
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
            wire.block = False
            assert (await _say(client)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=None)
            assert store.get(row.id).revision == row.revision

    asyncio.run(exercise())


def test_compacted_visual_reply_is_never_retransmitted_mid_grant_or_after_regrant(tmp_path, monkeypatch):
    async def exercise():
        history = ConversationMemoryStore(max_turns=1)
        async with _app(tmp_path, monkeypatch, conversation=history) as (client, _store, _row, wire):
            await _grant(client, True)
            assert (await _say(client)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=_CHOICE)
            assert (await _say(client, use_persistent_memory=False)).status_code == 200
            assert _REPLY_MARKER in history.summary(_SESSION)
            assert (await _say(client)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=_CHOICE)
            await _grant(client, False)
            assert (await _say(client)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=None)
            await _grant(client, True)
            assert (await _say(client)).status_code == 200
            _assert_wire(wire.payloads[-1], contains=_CHOICE)
    asyncio.run(exercise())


def test_relevant_ordinary_named_topic_can_use_grant_but_inventory_and_unrelated_cannot(tmp_path, monkeypatch):
    async def exercise():
        async with _app(tmp_path, monkeypatch) as (client, _store, _row, wire):
            await _grant(client, True)
            assert (await _say(client, message=f"{_TOPIC}の雰囲気に合う入口の案内文を考えたい。")).status_code == 200
            _assert_wire(wire.payloads[-1], contains=_CHOICE)
            for message in ("覚えていることを一覧で見せて", "電子回路の周波数って何？"):
                assert (await _say(client, message=message)).status_code == 200
                _assert_wire(wire.payloads[-1], contains=None)
    asyncio.run(exercise())
