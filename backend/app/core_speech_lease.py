"""One in-process playback lane for authenticated, deadline-aware Core clients."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from math import ceil
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

CORE_SPEECH_LEASE_PATH = "/api/core/speech/lease"
CORE_SPEECH_ACTIVITY_PATH = "/api/core/speech/activity"
CORE_SPEECH_LEASE_CAPABILITY = "shared_speech_lease_v1"
SPEECH_LEASE_TTL_MS = 6_000
_MANUAL_GUARD_S = 5

_Kind = Literal["manual", "initiative"]
_Client = Literal["web", "desktop"]
_LeaseId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$", min_length=32, max_length=32)]


class _Acquire(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: _Kind


class _Renew(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_id: _LeaseId


class _Grant(BaseModel):
    lease_id: str
    ttl_ms: int


@dataclass(frozen=True, slots=True)
class _Lease:
    lease_id: str
    owner: _Client
    kind: _Kind
    deadline: float
    interrupted: bool = False


class SpeechLease:
    """Reserve playback, never force a remote player to stop.

    Grant deadlines must also be enforced at each client. An instance hold on
    startup lets any grant from a previous process expire before a new one can
    start. No waiter, text, session history or audio is retained across calls.
    """

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or monotonic
        self._startup_until: float | None = None
        self._manual_until: dict[_Client, float] = {}
        self._lease: _Lease | None = None
        self._lock = Lock()

    def start(self) -> None:
        with self._lock:
            self._startup_until = self._clock() + SPEECH_LEASE_TTL_MS / 1_000
            self._manual_until.clear()
            self._lease = None

    def stop(self) -> None:
        with self._lock:
            self._startup_until = None
            self._lease = None

    def _active(self, now: float) -> _Lease | None:
        if self._lease is not None and self._lease.deadline <= now:
            self._lease = None
        return self._lease

    def _record_manual(self, owner: _Client, now: float, active: _Lease | None) -> None:
        self._manual_until[owner] = now + _MANUAL_GUARD_S
        if active is not None and active.kind == "initiative" and not active.interrupted:
            self._lease = replace(active, interrupted=True)

    def manual_activity(self, owner: _Client) -> None:
        with self._lock:
            now = self._clock()
            self._record_manual(owner, now, self._active(now))

    def other_manual_activity(self, owner: _Client) -> bool:
        with self._lock:
            now = self._clock()
            active = self._active(now)
            return (active is not None and active.kind == "manual" and active.owner != owner) or any(
                role != owner and now < deadline for role, deadline in self._manual_until.items()
            )

    def owns_initiative(self, owner: _Client, lease_id: str) -> bool:
        with self._lock:
            active = self._active(self._clock())
            return bool(active is not None and active.owner == owner and active.lease_id == lease_id
                        and active.kind == "initiative" and not active.interrupted)

    def acquire(self, owner: _Client, kind: _Kind) -> _Grant:
        with self._lock:
            now = self._clock()
            remaining = (self._startup_until - now) if self._startup_until is not None else SPEECH_LEASE_TTL_MS / 1_000
            if remaining > 0:
                raise HTTPException(
                    409, detail="speech_lease_starting",
                    headers={"Retry-After": str(ceil(remaining))},
                )
            active = self._active(now)
            if kind == "manual":
                self._record_manual(owner, now, active)
            if active is not None or (kind == "initiative" and any(now < end for end in self._manual_until.values())):
                raise HTTPException(409, detail="speech_lease_busy", headers={"Retry-After": "1"})
            lease = _Lease(uuid4().hex, owner, kind, now + SPEECH_LEASE_TTL_MS / 1_000)
            self._lease = lease
            return _Grant(lease_id=lease.lease_id, ttl_ms=SPEECH_LEASE_TTL_MS)

    def renew(self, owner: _Client, lease_id: str) -> _Grant:
        with self._lock:
            now = self._clock()
            active = self._active(now)
            if active is None or active.owner != owner or active.lease_id != lease_id:
                raise HTTPException(409, detail="speech_lease_lost")
            if active.interrupted:
                # Do not reassign a preempted slot until playback has stopped
                # and the original owner releases, or its grant has expired.
                raise HTTPException(409, detail="speech_lease_interrupted")
            self._lease = replace(active, deadline=now + SPEECH_LEASE_TTL_MS / 1_000)
            return _Grant(lease_id=lease_id, ttl_ms=SPEECH_LEASE_TTL_MS)

    def release(self, owner: _Client, lease_id: str) -> None:
        with self._lock:
            active = self._active(self._clock())
            if active is not None and active.owner == owner and active.lease_id == lease_id:
                self._lease = None


def install_core_speech_lease(app: FastAPI, on_manual_activity: Callable[[_Client], None] | None) -> SpeechLease:
    lane = SpeechLease()

    @app.post(CORE_SPEECH_LEASE_PATH)
    async def acquire(body: _Acquire, request: Request) -> _Grant:
        owner = request.state.core_client
        if body.kind != "manual":
            return lane.acquire(owner, body.kind)
        try:
            return lane.acquire(owner, body.kind)
        finally:
            if on_manual_activity is not None:
                on_manual_activity(owner)

    @app.patch(CORE_SPEECH_LEASE_PATH)
    async def renew(body: _Renew, request: Request) -> _Grant:
        return lane.renew(request.state.core_client, body.lease_id)

    @app.delete(CORE_SPEECH_LEASE_PATH, status_code=204)
    async def release(
        request: Request,
        lease_id: Annotated[str, Header(alias="X-Adaptive-Speech-Lease", pattern=r"^[a-f0-9]{32}$",
                                        min_length=32, max_length=32)],
    ) -> Response:
        lane.release(request.state.core_client, lease_id)
        return Response(status_code=204)

    @app.post(CORE_SPEECH_ACTIVITY_PATH, status_code=204)
    async def manual_activity(request: Request) -> Response:
        # This signal carries no keystrokes, capture state, duration or other payload.
        if request.headers.get("content-length", "0") != "0":
            raise HTTPException(400, detail="speech_activity_requires_empty_body")
        async for chunk in request.stream():
            if chunk:
                raise HTTPException(400, detail="speech_activity_requires_empty_body")
        owner = request.state.core_client
        lane.manual_activity(owner)
        if on_manual_activity is not None:
            on_manual_activity(owner)
        return Response(status_code=204)

    return lane
