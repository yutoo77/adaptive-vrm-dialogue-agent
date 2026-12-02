from __future__ import annotations

import asyncio
import json

from fastapi.routing import APIRoute
from starlette.requests import Request

from app.config import Settings
from app.main import create_app
from app.schemas import DialogueRequest


def test_cancel_before_stream_pump_starts_still_closes_stream_and_releases_session() -> None:
    async def exercise() -> None:
        app = create_app(Settings(memory_db_path=":memory:"))
        routes = {route.path: route.endpoint for route in app.routes if isinstance(route, APIRoute)}
        stream_dialogue = routes["/api/dialogue/stream"]
        cancel_dialogue = routes["/api/dialogue/sessions/{session_id}/active"]
        session_id = "session-test-cancel-first-pump"
        transport = Request({"type": "http", "headers": []})

        response = await stream_dialogue(
            DialogueRequest(session_id=session_id, message="停止する架空の入力"), transport,
        )
        events = response.body_iterator
        try:
            assert json.loads(await anext(events))["type"] == "start"
            # FIFO scheduling: next_event schedules the pump, but stop is already
            # queued ahead of it and cancels it before its first instruction.
            next_event = asyncio.create_task(anext(events))
            stop = asyncio.create_task(cancel_dialogue(session_id))
            assert (await stop).cancelled is True
            terminal = json.loads(await asyncio.wait_for(next_event, timeout=2))
            assert terminal["type"] == "error"
            assert terminal["error"]["code"] == "dialogue_cancelled"
            assert [event async for event in events] == []
        finally:
            await events.aclose()

        retry = await stream_dialogue(
            DialogueRequest(session_id=session_id, message="停止後の架空の入力"), transport,
        )
        received = [json.loads(event) async for event in retry.body_iterator]
        assert received[-1]["type"] == "complete"
        assert received[-1]["response"]["memory_turns"] == 1

    asyncio.run(exercise())
