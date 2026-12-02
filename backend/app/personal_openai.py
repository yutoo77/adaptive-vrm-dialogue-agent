"""One outbound identity boundary for the Adaptive process, independent of shell credentials."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal

import httpx2
from openai import AsyncOpenAI

from app.config import Settings, personal_scope_is_valid
from app.evaluation_ledger import EvaluationLedger, request_ledger

OPENAI_ORIGIN = "https://api.openai.com"
OPENAI_API_URL = OPENAI_ORIGIN + "/v1"
_PERMITTED_HEADERS = frozenset({
    "accept", "accept-encoding", "connection", "content-length", "content-type", "user-agent",
})
_MODEL_PATH = re.compile(r"/v1/models/[a-z0-9_.-]{1,100}")


class _PersonalOpenAI(AsyncOpenAI):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # SDK 3.0 also reads OPENAI_CUSTOM_HEADERS when with_options copies a client.
        # Clear before request construction, when headers could still change body encoding.
        self._custom_headers = {}


class _UsageStream(httpx2.AsyncByteStream):
    def __init__(self, source: httpx2.AsyncByteStream, ledger: EvaluationLedger, attempt: int, status: int) -> None:
        self.source, self.ledger, self.attempt, self.status = source, ledger, attempt, status

    async def __aiter__(self) -> AsyncIterator[bytes]:
        tail, observed = b"", False
        async for chunk in self.source:
            if not observed:
                lines = (tail + chunk).split(b"\n")
                tail = lines.pop()[-131_072:]
                for line in lines:
                    if not line.startswith(b"data:") or len(line) > 131_072:
                        continue
                    if b"response.completed" not in line and b"response.incomplete" not in line:
                        continue
                    try:
                        raw = json.loads(line[5:])
                        result = raw.get("response")
                        if (
                            raw.get("type") in {"response.completed", "response.incomplete"}
                            and isinstance(result, dict)
                        ):
                            self.ledger.observe(self.attempt, self.status, result.get("usage"))
                            observed = True
                    except (AttributeError, ValueError):
                        continue
            yield chunk

    async def aclose(self) -> None:
        await self.source.aclose()


def personal_request_headers(settings: Settings, *, test_transport: bool = False) -> dict[str, str]:
    key = settings.openai_api_key
    org = settings.openai_organization_id or ""
    project = settings.openai_project_id or ""
    if not key or (not test_transport and not personal_scope_is_valid(org, project)):
        raise ValueError("Adaptive requires a personal key, Organization and Project.")
    headers = {"Authorization": f"Bearer {key}"}
    if org and project:
        headers.update({"OpenAI-Organization": org, "OpenAI-Project": project})
    return headers


def build_personal_openai(
    settings: Settings, *, timeout: float | None = None, max_retries: int = 0,
    transport: httpx2.AsyncBaseTransport | None = None,
    request_guard: Callable[[httpx2.Request], Awaitable[None]] | None = None,
) -> AsyncOpenAI:
    key = settings.openai_api_key
    if not key:
        raise ValueError("An explicit Adaptive API key is required.")
    org = settings.openai_organization_id or ""
    project = settings.openai_project_id or ""
    # The SDK's OPENAI_LOG can enable body/debug logging process-wide. Adaptive never needs it.
    logging.getLogger("openai").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    async def enforce(request: httpx2.Request) -> None:
        path = request.url.path
        if (request.url.scheme != "https" or request.url.host != "api.openai.com"
                or request.url.port not in {None, 443} or request.url.userinfo or request.url.query
                or not (request.method == "POST" and path == "/v1/responses" or
                        request.method == "GET" and _MODEL_PATH.fullmatch(path))):
            raise ValueError("Adaptive blocked an OpenAI request outside its configured endpoint.")
        credentials = personal_request_headers(settings, test_transport=transport is not None)
        # Reconstruct security headers at the final boundary. Neither SDK defaults nor callers can
        # replace identity or smuggle an unrelated header through a case variant.
        for name in tuple(request.headers.keys()):
            if name not in _PERMITTED_HEADERS:
                del request.headers[name]
        request.headers["Host"] = "api.openai.com"
        request.headers["User-Agent"] = "Adaptive-Character-Lab"
        request.headers["Accept"] = "text/event-stream, application/json"
        if request.method == "POST":
            request.headers["Content-Type"] = "application/json"
        request.headers.update(credentials)
        if request_guard is not None:
            await request_guard(request)
        if request.method == "POST":
            ledger = request_ledger()
            if ledger is not None:
                request.extensions["adaptive_evaluation_attempt"] = (ledger, ledger.reserve(request.content))

    async def meter(response: httpx2.Response) -> None:
        reservation = response.request.extensions.get("adaptive_evaluation_attempt")
        if reservation is None:
            return
        ledger, attempt = reservation
        ledger.observe(attempt, response.status_code)
        if not response.is_success:
            return
        if "text/event-stream" in response.headers.get("content-type", ""):
            if isinstance(response.stream, httpx2.AsyncByteStream):
                response.stream = _UsageStream(response.stream, ledger, attempt, response.status_code)
            return
        await response.aread()
        try:
            body = response.json()
        except ValueError:
            return
        if isinstance(body, dict):
            ledger.observe(attempt, response.status_code, body.get("usage"))

    deadline = timeout if timeout is not None else settings.request_timeout_seconds
    http = httpx2.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=deadline, transport=transport,
        event_hooks={"request": [enforce], "response": [meter]},
    )
    return _PersonalOpenAI(
        api_key=key, organization=org, project=project, admin_api_key="", webhook_secret="",
        base_url=OPENAI_API_URL, timeout=deadline, max_retries=max_retries, http_client=http,
    )


OpenAIFailure = Literal["authentication", "permissions", "model_unavailable", "quota", "rate_limit",
                        "request_rejected", "upstream_failure"]
_QUOTA_CODES = frozenset({
    "insufficient_quota", "billing_hard_limit_reached", "credit_balance_exhausted", "billing_not_active",
    "organization_spend_limit_exceeded", "project_spend_limit_exceeded", "organization_usage_limit_exceeded",
})


def classify_openai_failure(status: int, code: object = None) -> OpenAIFailure:
    if status == 401:
        return "authentication"
    if status == 403:
        return "permissions"
    if status == 404:
        return "model_unavailable"
    if status == 402 or (status == 429 and isinstance(code, str) and code in _QUOTA_CODES):
        return "quota"
    if status == 429:
        return "rate_limit"
    return "upstream_failure" if status >= 500 else "request_rejected"
