"""Run four fixed, synthetic Applied AI cases; never use the owner's local database."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass, replace
from typing import Any
from unittest.mock import patch

import httpx
import httpx2
from openai import AsyncOpenAI

from app.config import Settings
from app.persistent_memory import PersistentMemoryStore
from app.personal_openai import build_personal_openai

MODEL = "gpt-6.2-sol"
PRICING_SOURCE = "https://developers.openai.com/api/docs/models/gpt-6.2-sol"
INPUT_USD_PER_MTOK = 2
CONSERVATIVE_INPUT_USD_PER_MTOK = 2.5  # Also allows for 30-minute cache writes.
OUTPUT_USD_PER_MTOK = 10
MAX_ATTEMPTS = 6  # Four final replies plus at most two planner calls.
MAX_REQUEST_BYTES = 10000
MAX_OUTPUT_TOKENS = 400
_MAX_EST_INPUT_TOKENS = MAX_REQUEST_BYTES + 2000  # generous schema/framing margin
PLANNED_MAX_USD = MAX_ATTEMPTS * (
    _MAX_EST_INPUT_TOKENS * CONSERVATIVE_INPUT_USD_PER_MTOK + MAX_OUTPUT_TOKENS * OUTPUT_USD_PER_MTOK
) / 1_000_000
_BASE_URL = "https://api.openai.com/v1"
_LEARNING_QUESTION = "学習：SQLiteのトランザクションって何？"


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    message: str
    adapt: bool = False
    use_memory: bool = False
    tools: bool = False
    stream: bool = False


SCENARIOS = (
    Scenario("learning_control", _LEARNING_QUESTION),
    Scenario("learning_adaptive", _LEARNING_QUESTION, adapt=True, use_memory=True),
    Scenario(
        "serious_consultation",
        "真剣な相談：架空の星図プロジェクトの発表が心配。準備の順番を一つ教えて。",
        adapt=True,
        stream=True,
    ),
    Scenario(
        "bounded_learning_tool",
        "資料を調べて：SQLiteのトランザクションのカードで、外部API待ち中のロックについて説明して。",
        adapt=True,
        tools=True,
        stream=True,
    ),
)


class RequestGuard:
    """Reject unsafe or unbudgeted HTTP attempts before sending anything."""

    def __init__(self) -> None:
        self.attempts = 0
        self.rejections = 0

    async def allow(self, request: httpx2.Request) -> None:
        if (
            self.attempts >= MAX_ATTEMPTS
            or request.method != "POST"
            or str(request.url) != f"{_BASE_URL}/responses"
            or len(request.content) > MAX_REQUEST_BYTES
        ):
            self.rejections += 1
            raise ValueError("Evaluation request rejected by transport guard.")
        body = json.loads(request.content)
        if (
            body.get("model") != MODEL or body.get("store") is not False
            or body.get("tools") or body.get("background")
            or body.get("previous_response_id") or body.get("conversation")
            or body.get("service_tier", "default") != "default"
            or not 1 <= body.get("max_output_tokens", 0) <= MAX_OUTPUT_TOKENS
            or body.get("reasoning", {}).get("effort") != "low"
        ):
            self.rejections += 1
            raise ValueError("Evaluation payload rejected by transport guard.")
        self.attempts += 1


def _make_app(credential: Settings, guard: RequestGuard, transport: httpx2.AsyncBaseTransport | None):
    # The import initializes an app. Replace its settings and database factory too.
    with (
        patch("app.config.Settings.from_env", return_value=Settings()),
        patch("app.persistent_memory.PersistentMemoryStore", side_effect=PersistentMemoryStore.in_memory),
    ):
        from app.main import create_app

    settings = replace(
        credential, provider="openai", openai_model=MODEL,
        openai_semantic_direction=False, openai_tool_model=MODEL,
        max_output_tokens=MAX_OUTPUT_TOKENS, openai_max_retries=0,
    )

    def guarded_client(settings: Settings, **kwargs: Any) -> AsyncOpenAI:
        return build_personal_openai(
            settings, max_retries=0, timeout=kwargs.get("timeout"),
            transport=transport, request_guard=guard.allow,
        )

    memory = PersistentMemoryStore.in_memory()
    exemplar, _ = memory.create(
        "架空の学習課題ではSQLiteのトランザクションを星形スタンプの受け渡しにたとえて学んでいる。",
        facet="goal",
    )
    memory.create("説明は初心者向けが好み", facet="preference")
    with (
        patch("app.providers.build_personal_openai", side_effect=guarded_client),
        patch("app.openai_tool_planner.build_personal_openai", side_effect=guarded_client),
    ):
        app = create_app(settings=settings, persistent_memory_store=memory)
    return app, exemplar.id


def _checks(scenario: Scenario, payload: dict[str, Any], exemplar_id: str) -> dict[str, bool]:
    ai = payload["ai_context"]
    plan = payload["performance"]
    reply = payload["reply"]
    if scenario.name == "learning_control":
        return {
            "no_memory_dispatched": not ai["memory_refs"],
            "manual_style_kept": ai["effective_style"] == "balanced",
            "no_synthetic_analogy": "星形スタンプ" not in reply,
        }
    if scenario.name == "learning_adaptive":
        return {
            "learning_detected": ai["purpose"] == "learning",
            "preference_applied": ai["effective_style"] == "beginner",
            "synthetic_memory_dispatched": any(item["id"] == exemplar_id for item in ai["memory_refs"]),
            "synthetic_analogy_mentioned": "星形スタンプ" in reply,  # observable proxy, not semantic judgment
        }
    if scenario.name == "serious_consultation":
        return {
            "consultation_detected": ai["purpose"] == "consultation",
            "steady_voice_and_motion": (
                plan["voice_style"] == "serious" and plan["gesture"] == "none" and not plan["cues"]
            ),
        }
    return {
        "used_verified_card_body": ai["tools"]["tool_names"] == ["search_learning_cards", "read_learning_card"],
        "mentions_lock": "ロック" in reply,  # observable proxy, not semantic judgment
    }


async def _one(
    client: httpx.AsyncClient, scenario: Scenario, exemplar_id: str, guard: RequestGuard,
) -> dict[str, Any]:
    before = guard.attempts
    response = await client.post("/api/dialogue/stream" if scenario.stream else "/api/dialogue", json={
        "message": scenario.message, "session_id": f"synthetic-applied-ai-{scenario.name}",
        "adaptive_context": scenario.adapt, "use_persistent_memory": scenario.use_memory,
        "learning_tools": scenario.tools, "suggest_memory": False,
    })
    row: dict[str, Any] = {
        "case": scenario.name, "http_attempts": guard.attempts - before, "local_status": response.status_code,
    }
    if response.status_code != 200:
        return {**row, "status": "dialogue_failed"}
    if scenario.stream:
        events = [json.loads(line) for line in response.text.splitlines()]
        if not events or events[-1]["type"] != "complete":
            return {**row, "status": "stream_not_completed"}
        payload = events[-1]["response"]
    else:
        payload = response.json()
    ai = payload["ai_context"]
    tool_data = ai["tools"]
    return {
        **row,
        "status": "complete",
        "latency_ms": payload["latency_ms"],
        "first_text_ms": payload["first_text_ms"],
        "input_chars": ai["input_chars"],
        "input_tokens": ai["input_tokens"],
        "output_tokens": ai["output_tokens"],
        "context": {
            "purpose": ai["purpose"], "effective_style": ai["effective_style"],
            "memory_count": len(ai["memory_refs"]), "retrieval": ai["retrieval"],
        },
        "tools": tool_data,
        "performance": {key: payload["performance"][key] for key in ("emotion", "gesture", "voice_style")},
        "reply_sample": payload["reply"][:200],
        "checks": _checks(scenario, payload, exemplar_id),
    }


async def evaluate(
    credential: Settings, guard: RequestGuard, *, transport: httpx2.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    app, exemplar_id = _make_app(credential, guard, transport)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://eval.invalid") as client,
    ):
        rows = []
        for scenario in SCENARIOS:
            before = guard.attempts
            try:
                rows.append(await _one(client, scenario, exemplar_id, guard))
            except Exception as error:
                rows.append({
                    "case": scenario.name, "status": "exception", "error_type": type(error).__name__,
                    "http_attempts": guard.attempts - before,
                })
    observed_usage_requests = sum(
        int(row.get("input_tokens") is not None and row.get("output_tokens") is not None)
        + (row.get("tools", {}).get("planner_calls", 0) if (
            row.get("tools", {}).get("input_tokens") is not None
            and row.get("tools", {}).get("output_tokens") is not None
        ) else 0)
        for row in rows
    )
    input_tokens = sum((row.get("input_tokens") or 0) + (row.get("tools", {}).get("input_tokens") or 0) for row in rows)
    output_tokens = sum(
        (row.get("output_tokens") or 0) + (row.get("tools", {}).get("output_tokens") or 0) for row in rows
    )
    return {
        "model": MODEL, "source": "synthetic fixtures; no owner data",
        "http_attempts": guard.attempts,
        "requests_blocked_by_guard": guard.rejections,
        "observed_usage_requests": observed_usage_requests,
        "known_input_tokens": input_tokens,
        "known_output_tokens": output_tokens,
        "usage_complete": observed_usage_requests == guard.attempts and guard.attempts > 0,
        "estimated_standard_usd_for_known_usage": round(
            (input_tokens * INPUT_USD_PER_MTOK + output_tokens * OUTPUT_USD_PER_MTOK) / 1_000_000, 7,
        ),
        "estimated_conservative_usd_limit": PLANNED_MAX_USD,
        "pricing_source": PRICING_SOURCE,
        "cases": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-real", action="store_true", help="Allow the fixed synthetic external evaluation.")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not args.run_real:
        print(json.dumps({
            "status": "not_run", "http_attempts": 0, "model": MODEL,
            "case_ids": [scenario.name for scenario in SCENARIOS],
            "max_http_attempts": MAX_ATTEMPTS, "estimated_conservative_usd_limit": PLANNED_MAX_USD,
        }))
        return 0
    credential = Settings.from_env()
    if not credential.openai_api_key:
        print(json.dumps({"status": "not_run", "reason": "personal_key_unverified", "http_attempts": 0}))
        return 2
    # No request/exception logs from SDK, transport, or caught FastAPI errors.
    logging.disable(logging.CRITICAL)
    guard = RequestGuard()
    try:
        result = asyncio.run(evaluate(credential, guard))
    except Exception as error:
        print(json.dumps({
            "status": "failed", "error_type": type(error).__name__, "http_attempts": guard.attempts,
        }))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if all(row["status"] == "complete" and all(row["checks"].values()) for row in result["cases"]) else 1


if __name__ == "__main__":
    sys.exit(main())
