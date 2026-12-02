from __future__ import annotations

import asyncio
import json

import httpx2
import pytest

from app.config import Settings
from scripts.evaluate_applied_ai_openai import (
    MAX_ATTEMPTS,
    MAX_OUTPUT_TOKENS,
    MAX_REQUEST_BYTES,
    MODEL,
    PLANNED_MAX_USD,
    RequestGuard,
    evaluate,
)

_ENDPOINT = "https://api.openai.com/v1/responses"
_SAFE_BODY = {
    "model": MODEL, "store": False,
    "max_output_tokens": MAX_OUTPUT_TOKENS,
    "reasoning": {"effort": "low"},
}


def test_evaluation_is_preflight_bounded() -> None:
    async def exercise() -> None:
        guard = RequestGuard()
        for _ in range(MAX_ATTEMPTS):
            await guard.allow(httpx2.Request("POST", _ENDPOINT, json=_SAFE_BODY))
        with pytest.raises(ValueError):
            await guard.allow(httpx2.Request("POST", _ENDPOINT, json=_SAFE_BODY))
        assert guard.attempts == 6
        assert guard.rejections == 1

    asyncio.run(exercise())
    assert PLANNED_MAX_USD < 0.25


@pytest.mark.parametrize(
    ("endpoint", "changes"),
    [
        ("https://example.invalid/v1/responses", {}),
        (_ENDPOINT, {"model": "wrong-model"}),
        (_ENDPOINT, {"store": True}),
        (_ENDPOINT, {"service_tier": "priority"}),
        (_ENDPOINT, {"input": "x" * MAX_REQUEST_BYTES}),
        (_ENDPOINT, {"max_output_tokens": MAX_OUTPUT_TOKENS + 1}),
        (_ENDPOINT, {"tools": [{"type": "web_search"}]}),
        (_ENDPOINT, {"conversation": "old-conversation"}),
    ],
)
def test_evaluation_rejects_unsafe_transport_requests(endpoint: str, changes: dict[str, object]) -> None:
    guard = RequestGuard()
    with pytest.raises(ValueError):
        asyncio.run(guard.allow(httpx2.Request("POST", endpoint, json={**_SAFE_BODY, **changes})))
    assert guard.attempts == 0
    assert guard.rejections == 1


def test_actual_sdk_wire_requests_fit_and_do_not_retry_on_offline_503() -> None:
    # Use the SDK's real schema serializer against a private fake transport;
    # it catches budget changes before any real provider requests are attempted.
    sent = []

    def stub(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(503, json={"error": {"message": "synthetic provider error"}})

    guard = RequestGuard()
    result = asyncio.run(evaluate(Settings(openai_api_key="dummy-key"), guard, transport=httpx2.MockTransport(stub)))
    assert len(sent) == result["http_attempts"] == 5
    assert result["requests_blocked_by_guard"] == 0
    assert len(result["cases"]) == 4
    assert all(row["status"] != "complete" for row in result["cases"])
    assert result["usage_complete"] is False
    assert result["observed_usage_requests"] == 0
