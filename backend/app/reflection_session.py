from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.adaptive_contract import AdaptivePolicy, Scene
from app.adaptive_policy import resolve_policy_from_snapshot
from app.persistent_memory import MemoryRevisionError, PersistentMemoryStore
from app.turn_reflection import (
    ReflectionExtractor,
    ReflectionResult,
    ReflectionSnapshot,
    approve_reflection,
    reflect_turn,
)

_SCENES: tuple[Scene, ...] = ("general", "casual", "consultation", "learning", "development")
_SESSION_LIMIT = 16
_TICKET_SECONDS = 300
SessionId = Annotated[str, StringConstraints(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
TicketId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
ActionName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class ReflectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: TicketId
    performed: tuple[ActionName, ...] = Field(default=(), max_length=6)


class ReflectionApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: TicketId
    index: int = Field(ge=0, le=5)
    edited_content: str | None = Field(default=None, min_length=1, max_length=500)
    replace_id: TicketId | None = None


@dataclass
class _Review:
    request_id: str
    snapshot: ReflectionSnapshot
    started_at: float
    result: ReflectionResult | None = None
    task: asyncio.Task[ReflectionResult] | None = None
    reviewed: set[int] | None = None
    expiry: asyncio.TimerHandle | None = None


class ReflectionSession:
    """Latest-only, RAM-only review tickets. No lock or SQLite transaction spans inference."""

    def __init__(
        self, store: PersistentMemoryStore, extractor: ReflectionExtractor | None = None,
        inference_lane: asyncio.Lock | None = None,
    ) -> None:
        self.store = store
        self.extractor = extractor
        self.tickets: OrderedDict[str, _Review] = OrderedDict()
        self.lane = inference_lane if inference_lane is not None and extractor is not None else asyncio.Lock()

    def invalidate(self, session_id: str, request_id: str | None = None) -> None:
        ticket = self.tickets.get(session_id)
        if ticket is not None and (request_id is None or ticket.request_id == request_id):
            self.tickets.pop(session_id, None)
            if ticket.task is not None and not ticket.task.done():
                ticket.task.cancel()
            if ticket.expiry is not None:
                ticket.expiry.cancel()

    def record(self, session_id: str, request_id: str, snapshot: ReflectionSnapshot) -> None:
        self.invalidate(session_id)
        if len(self.tickets) >= _SESSION_LIMIT:
            self.invalidate(next(iter(self.tickets)))
        ticket = _Review(request_id, snapshot, monotonic())
        ticket.expiry = asyncio.get_running_loop().call_later(
            _TICKET_SECONDS, self.invalidate, session_id, request_id,
        )
        self.tickets[session_id] = ticket

    def latest(self, session_id: str, request_id: str) -> _Review:
        ticket = self.tickets.get(session_id)
        if ticket is not None and monotonic() - ticket.started_at > _TICKET_SECONDS:
            self.invalidate(session_id)
            ticket = None
        if ticket is None or ticket.request_id != request_id:
            raise HTTPException(409, "この振り返りは終了しました。最新の会話を使ってください。")
        return ticket

    def close(self) -> None:
        for ident in list(self.tickets):
            self.invalidate(ident)

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/api")

        @router.get("/adaptation/policies")
        async def policies() -> dict[Scene, AdaptivePolicy]:
            snapshot = self.store.active(include_behavior=True)
            return {scene: resolve_policy_from_snapshot(snapshot, scene) for scene in _SCENES}

        @router.post("/dialogue/sessions/{session_id}/reflection", response_model=ReflectionResult)
        async def review(session_id: SessionId, body: ReflectionRequest, request: Request) -> ReflectionResult:
            ticket = self.latest(session_id, body.request_id)
            if ticket.result is not None:
                return ticket.result
            if self.lane.locked():
                raise HTTPException(409, "別のローカル処理が実行中です。")
            async with self.lane:
                snapshot = ticket.snapshot.model_copy(update={"performed": body.performed})
                task = asyncio.create_task(reflect_turn(snapshot, self.store, self.extractor))
                ticket.task = task
                try:
                    while not task.done():
                        if await request.is_disconnected():
                            self.invalidate(session_id, body.request_id)
                            raise HTTPException(499, "振り返りを中止しました。")
                        await asyncio.wait({task}, timeout=0.15)
                    self.latest(session_id, body.request_id)
                    ticket.result = task.result()
                    ticket.reviewed = set()
                    return ticket.result
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    ticket.task = None

        @router.post("/dialogue/sessions/{session_id}/reflection/approve")
        async def approve(session_id: SessionId, body: ReflectionApproval) -> dict[str, str]:
            ticket = self.latest(session_id, body.request_id)
            if ticket.result is None or ticket.reviewed is None or body.index >= len(ticket.result.candidates):
                raise HTTPException(409, "確認できる候補がありません。")
            if body.index in ticket.reviewed:
                raise HTTPException(409, "この候補は確認済みです。")
            try:
                row, _ = approve_reflection(
                    self.store, ticket.result.candidates[body.index],
                    edited_content=body.edited_content, replace_id=body.replace_id,
                )
            except MemoryRevisionError:
                raise HTTPException(409, "記憶が変更されました。次の会話で確認し直してください。") from None
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            ticket.reviewed.add(body.index)
            return {"memory_id": row.id}

        @router.delete("/dialogue/sessions/{session_id}/reflection/{request_id}", status_code=204)
        async def discard(session_id: SessionId, request_id: TicketId) -> None:
            self.invalidate(session_id, request_id)

        return router
