from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from ipaddress import ip_address
from secrets import compare_digest
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.config import ConfigurationError
from app.core_speech_lease import (
    CORE_SPEECH_ACTIVITY_PATH,
    CORE_SPEECH_LEASE_CAPABILITY,
    CORE_SPEECH_LEASE_PATH,
    SpeechLease,
    install_core_speech_lease,
)

_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
_SESSION_PATH = re.compile(r"/api/dialogue/sessions/([^/]+)(?:/.*)?\Z")
_DESKTOP_SESSION_PATH = re.compile(r"/api/dialogue/sessions/desk-[a-f0-9]{32}(?:/active)?\Z")
_DESKTOP_SESSION = re.compile(r"desk-[a-f0-9]{32}\Z")
_MEMORY_PATH = re.compile(r"/api/memories/[a-f0-9]{32}\Z")
_SPEECH_COORDINATION_PATHS = {CORE_SPEECH_LEASE_PATH, CORE_SPEECH_ACTIVITY_PATH}
DESKTOP_PROACTIVE_CAPABILITY = "desktop_proactive_v1"
DESKTOP_PROACTIVE_HEADER = "x-adaptive-desktop-proactive"
_DESKTOP_PROACTIVE_PATHS = frozenset(
    f"/api/proactive/{action}" for action in ("offer", "presentation", "claim", "delivery", "cancel")
)
_DESKTOP_ROUTES = {
    ("GET", "/api/core/status"), ("GET", "/api/health"),
    ("POST", "/api/dialogue"), ("POST", "/api/dialogue/stream"),
    ("GET", "/api/memories"), ("POST", "/api/memories"),
    ("POST", CORE_SPEECH_LEASE_PATH), ("PATCH", CORE_SPEECH_LEASE_PATH), ("DELETE", CORE_SPEECH_LEASE_PATH),
    ("POST", CORE_SPEECH_ACTIVITY_PATH),
    *(("POST", path) for path in _DESKTOP_PROACTIVE_PATHS),
}
CORE_CAPABILITIES = (
    "desktop_dialogue_stream_v1", "desktop_turn_pacing_v1",
    "shared_decisions_v1", "approved_personalization_v1",
    CORE_SPEECH_LEASE_CAPABILITY,
    DESKTOP_PROACTIVE_CAPABILITY,
)


@dataclass(frozen=True, slots=True)
class CoreCredentials:
    web: str = field(repr=False)
    desktop: str = field(repr=False)

    def __post_init__(self) -> None:
        if not (_TOKEN.fullmatch(self.web) and _TOKEN.fullmatch(self.desktop)) or self.web == self.desktop:
            raise ConfigurationError("Shared Core requires two distinct URL-safe tokens of 32–128 characters.")

    @classmethod
    def from_env(cls) -> CoreCredentials | None:
        web = os.getenv("ADAPTIVE_CORE_WEB_TOKEN", "")
        desktop = os.getenv("ADAPTIVE_CORE_DESKTOP_TOKEN", "")
        return cls(web, desktop) if web or desktop else None


def _loopback(peer: str) -> bool:
    try:
        return ip_address(peer).is_loopback
    except ValueError:
        return False


def _origin(authority: str) -> tuple[str, int] | None:
    try:
        parsed = urlsplit(authority)
        if (
            parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment
        ):
            return None
        return parsed.hostname, parsed.port or 80
    except ValueError:
        return None


def require_session_owner(request: Request, session_id: str) -> None:
    client = getattr(request.state, "core_client", None)
    if (client == "desktop" and not _DESKTOP_SESSION.fullmatch(session_id)) or (
        client == "web" and session_id.lower().startswith("desk-")
    ):
        raise HTTPException(403, detail="session_outside_client_scope")


def require_memory_revision(request: Request, revision: int | None) -> None:
    if getattr(request.state, "core_client", None) == "desktop" and revision is None:
        raise HTTPException(428, detail="expected_revision_required")


def install_core_auth(
    app: FastAPI, credentials: CoreCredentials | None,
    on_manual_activity: Callable[[Literal["web", "desktop"]], None] | None = None,
) -> SpeechLease | None:
    instance = uuid4().hex
    speech_lease = None
    if credentials is not None:
        speech_lease = install_core_speech_lease(app, on_manual_activity)

        @app.middleware("http")
        async def authorize(request: Request, call_next):
            if not (request.url.path == "/api" or request.url.path.startswith("/api/")):
                return await call_next(request)
            host = _origin(f"http://{request.headers.get('host', '')}")
            origin = request.headers.get("origin")
            if (request.client is None or not _loopback(request.client.host) or host is None
                    or (origin is not None and _origin(origin) != host)
                    or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}):
                return JSONResponse({"detail": "loopback_origin_required"}, status_code=403)
            header = request.headers.get("authorization", "")
            token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
            if not _TOKEN.fullmatch(token):
                return JSONResponse({"detail": "core_authorization_required"}, status_code=401)
            if compare_digest(token, credentials.web):
                client = "web"
            elif compare_digest(token, credentials.desktop):
                client = "desktop"
            else:
                return JSONResponse({"detail": "core_authorization_required"}, status_code=401)
            path = request.url.path
            session = _SESSION_PATH.fullmatch(path)
            if client == "desktop" and not (
                (request.method, path) in _DESKTOP_ROUTES
                or (request.method == "DELETE" and _DESKTOP_SESSION_PATH.fullmatch(path))
                or (request.method == "PATCH" and _MEMORY_PATH.fullmatch(path))
            ):
                return JSONResponse({"detail": "core_route_not_allowed"}, status_code=403)
            expected_instance = request.headers.get("x-adaptive-expected-instance")
            desktop_proactive = client == "desktop" and path in _DESKTOP_PROACTIVE_PATHS
            if desktop_proactive and request.headers.get(DESKTOP_PROACTIVE_HEADER) != DESKTOP_PROACTIVE_CAPABILITY:
                return JSONResponse({"detail": "desktop_proactive_capability_required"}, status_code=403)
            if (path in _SPEECH_COORDINATION_PATHS or desktop_proactive) and expected_instance is None:
                return JSONResponse({"detail": "expected_core_instance_required"}, status_code=428)
            if (path in _SPEECH_COORDINATION_PATHS or client == "desktop") and (
                expected_instance is not None and expected_instance != instance
            ):
                return JSONResponse({"detail": "core_instance_changed"}, status_code=409)
            request.state.core_client = client
            if session is not None:
                try:
                    require_session_owner(request, session[1])
                except HTTPException as error:
                    return JSONResponse({"detail": error.detail}, status_code=error.status_code)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

    @app.get("/api/core/status")
    async def core_status(request: Request):
        if credentials is None:
            raise HTTPException(503, detail="shared_core_disabled")
        return JSONResponse({
            "protocol": 1,
            "instance": instance,
            "client": request.state.core_client,
            "history": "separate_volatile_sessions",
            "approved_memories": "shared_sqlite",
            "capabilities": CORE_CAPABILITIES,
        }, headers={"Cache-Control": "no-store"})

    return speech_lease
