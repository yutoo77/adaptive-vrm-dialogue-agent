from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation import ConversationMemoryStore
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.tool_agent import BoundedToolAgent, PlannerStep

_SESSION = "session-tool-agent-test"
_REQUEST = "資料を調べて：SQLiteのトランザクション"


@pytest.mark.parametrize("stream", [False, True])
def test_learning_cards_are_opt_in_and_only_final_reply_enters_the_stream(stream: bool) -> None:
    with TestClient(
        create_app(settings=Settings(), persistent_memory_store=PersistentMemoryStore.in_memory())
    ) as client:
        disabled_response = client.post("/api/dialogue", json={
            "message": _REQUEST, "session_id": _SESSION,
        })
        assert disabled_response.status_code == 200
        assert "ロールバック" not in disabled_response.json()["reply"]

        endpoint = "/api/dialogue/stream" if stream else "/api/dialogue"
        response = client.post(endpoint, json={
            "message": _REQUEST, "session_id": _SESSION, "learning_tools": True,
        })
        assert response.status_code == 200
        if stream:
            events = [json.loads(line) for line in response.text.splitlines()]
            assert events[0]["type"] == "start"
            assert events[-1]["type"] == "complete"
            assert set(event["type"] for event in events) <= {"start", "text_delta", "complete"}
            payload = events[-1]["response"]
            assert "".join(event["delta"] for event in events if event["type"] == "text_delta") == payload["reply"]
        else:
            payload = response.json()

    assert "ロールバック" in payload["reply"]
    assert "local_learning_cards_v1" not in payload["reply"]
    assert payload["memory_turns"] == 2
    assert payload["saved_memory"] is None
    assert payload["ai_context"]["tools"]["tool_names"] == ["search_learning_cards", "read_learning_card"]
    assert payload["ai_context"]["tools"]["planner_calls"] == 2


@pytest.mark.parametrize("stream", [False, True])
def test_stopping_tool_planner_prevents_final_reply_and_commit(stream: bool) -> None:
    class BlockingPlanner:
        started = Event()
        cancelled = Event()

        async def choose(self, task: str, evidence: str | None, request_id: str, step: int) -> PlannerStep:
            self.started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            raise AssertionError("Planner should have been cancelled.")

    planner = BlockingPlanner()
    conversation_store = ConversationMemoryStore()
    memory_store = PersistentMemoryStore.in_memory()
    app = create_app(
        settings=Settings(),
        conversation_store=conversation_store,
        persistent_memory_store=memory_store,
        tool_agent=BoundedToolAgent(planner),
    )
    endpoint = "/api/dialogue/stream" if stream else "/api/dialogue"
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(client.post, endpoint, json={
            "message": _REQUEST, "session_id": _SESSION, "learning_tools": True, "suggest_memory": True,
        })
        assert planner.started.wait(timeout=3)
        stopped = client.delete(f"/api/dialogue/sessions/{_SESSION}/active")
        response = pending.result(timeout=6)
        assert stopped.json()["cancelled"] is True

    if stream:
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()]
        assert [event["type"] for event in events] == ["start", "error"]
        assert events[-1]["error"]["code"] == "dialogue_cancelled"
    else:
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "dialogue_cancelled"
    assert planner.cancelled.is_set()
    assert conversation_store.history(_SESSION) == ()
    assert memory_store.count() == 0
