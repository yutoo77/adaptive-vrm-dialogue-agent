from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from app import openai_tool_planner, tool_agent
from app.config import Settings
from app.openai_tool_planner import OpenAIToolPlanner
from app.tool_agent import BoundedToolAgent, MockToolPlanner, PlannerStep, ToolChoice


def _plan(action: str, *, query: str | None = None, card_id: str | None = None) -> PlannerStep:
    return PlannerStep({"action": action, "query": query, "card_id": card_id}, input_tokens=71, output_tokens=15)


class ScriptedPlanner:
    def __init__(self, *steps: PlannerStep) -> None:
        self.steps = steps
        self.inputs: list[tuple[str, str | None, str, int]] = []

    async def choose(self, task: str, evidence: str | None, request_id: str, step: int) -> PlannerStep:
        self.inputs.append((task, evidence, request_id, step))
        return self.steps[step - 1]


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("SQLiteって何？", "not_requested"),
        ("次は『資料を調べて：SQLite』と入力するね", "not_requested"),
        ("資料を調べて：", "invalid_task"),
        ("資料を調べて：" + "長" * 401, "invalid_task"),
    ],
)
def test_unrequested_or_unbounded_task_does_not_call_planner(message: str, reason: str) -> None:
    planner = ScriptedPlanner()
    result = asyncio.run(BoundedToolAgent(planner).run(message, "request-test"))
    assert result.context is None
    assert result.diagnostics.reason == reason
    assert planner.inputs == []


def test_direct_answer_requires_no_tool() -> None:
    planner = ScriptedPlanner(_plan("answer"))
    result = asyncio.run(BoundedToolAgent(planner).run("資料を調べて：こんばんは", "request-test"))
    assert result.context is None
    assert result.diagnostics.reason == "direct"
    assert result.diagnostics.planner_calls == 1
    assert result.diagnostics.tools == ()


def test_mock_searches_and_reads_a_vetted_card() -> None:
    result = asyncio.run(
        BoundedToolAgent(MockToolPlanner()).run("資料を調べて：ＳＱＬｉｔｅのトランザクション", "request-test")
    )
    assert result.context is not None
    payload = json.loads(result.context)
    assert payload["source"] == "local_learning_cards_v1"
    assert payload["cards"][0]["id"] == "sqlite-transactions"
    assert "ロールバック" in payload["cards"][0]["text"]
    assert result.diagnostics.reason == "limit_reached"
    assert result.diagnostics.tools == ("search_learning_cards", "read_learning_card")
    assert result.diagnostics.planner_calls == 2
    assert result.diagnostics.input_tokens is None


def test_no_match_does_not_send_retrieved_data_to_final_reply() -> None:
    result = asyncio.run(
        BoundedToolAgent(MockToolPlanner()).run("資料を調べて：人工衛星の軌道", "request-test")
    )
    assert result.context is None
    assert result.diagnostics.reason == "no_match"
    assert result.diagnostics.tools == ("search_learning_cards",)


def test_second_lookup_can_retry_with_a_different_query_after_no_results() -> None:
    planner = ScriptedPlanner(
        _plan("search_learning_cards", query="人工衛星"),
        _plan("search_learning_cards", query="キャンセル"),
    )
    result = asyncio.run(BoundedToolAgent(planner).run("資料を調べて: 停止との違い", "request-test"))
    assert json.loads(planner.inputs[1][1] or "") == {"source": "local_learning_cards_v1", "cards": []}
    assert result.context is not None
    assert json.loads(result.context)["cards"] == [{"id": "stream-cancel", "title": "ストリーミング応答の停止"}]
    assert result.diagnostics.planner_calls == 2
    assert result.diagnostics.input_tokens == 142
    assert result.diagnostics.output_tokens == 30


@pytest.mark.parametrize(
    "choice",
    [
        {"action": "shell", "query": "whoami", "card_id": None},
        {"action": "answer", "query": None, "card_id": None, "extra": "private payload"},
        {"action": "search_learning_cards", "query": ["sqlite"], "card_id": None},
        {"action": "search_learning_cards", "query": "a" * 81, "card_id": None},
        {"action": "search_learning_cards", "query": "sqlite", "card_id": "sqlite-transactions"},
        {"action": "read_learning_card", "query": None, "card_id": "../notes.txt"},
        {"action": "read_learning_card", "query": None, "card_id": "sqlite-transactions"},
    ],
)
def test_rejects_unauthorized_and_invalid_model_choices(choice: dict[str, object]) -> None:
    planner = ScriptedPlanner(PlannerStep(choice))
    result = asyncio.run(BoundedToolAgent(planner).run("資料を調べて：SQLite", "request-test"))
    assert result.context is None
    assert result.diagnostics.reason == "invalid_choice"
    assert result.diagnostics.tools == ()
    assert result.diagnostics.planner_calls == 1


def test_second_step_cannot_open_a_card_outside_previous_results() -> None:
    planner = ScriptedPlanner(
        _plan("search_learning_cards", query="sqlite"),
        _plan("read_learning_card", card_id="stream-cancel"),
    )
    result = asyncio.run(BoundedToolAgent(planner).run("資料を調べて：SQLite", "request-test"))
    assert result.context is None
    assert result.diagnostics.reason == "invalid_choice"
    assert result.diagnostics.tools == ("search_learning_cards",)


def test_tool_failure_falls_back_without_exposing_exception_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(query: str) -> None:
        raise RuntimeError("private tool exception")

    monkeypatch.setattr(tool_agent, "_search", fail)
    planner = ScriptedPlanner(_plan("search_learning_cards", query="sqlite"))
    result = asyncio.run(BoundedToolAgent(planner).run("資料を調べて：SQLite", "request-test"))
    assert result.context is None
    assert result.diagnostics.reason == "tool_error"
    assert "private" not in repr(result.diagnostics)


def test_planner_failure_falls_back_without_exposing_exception_text() -> None:
    class BrokenPlanner:
        async def choose(self, *args: object) -> PlannerStep:
            raise RuntimeError("private planner exception")

    result = asyncio.run(BoundedToolAgent(BrokenPlanner()).run("資料を調べて：SQLite", "request-test"))
    assert result.context is None
    assert result.diagnostics.reason == "planner_error"
    assert "private" not in repr(result.diagnostics)


def test_timeout_discards_provisional_results() -> None:
    class SlowPlanner:
        async def choose(self, task: str, evidence: str | None, request_id: str, step: int) -> PlannerStep:
            if step == 1:
                return _plan("search_learning_cards", query="sqlite")
            await asyncio.sleep(100)
            pytest.fail("timeout failed")

    result = asyncio.run(
        BoundedToolAgent(SlowPlanner(), timeout_seconds=0.01).run("資料を調べて：SQLite", "request-test")
    )
    assert result.context is None
    assert result.diagnostics.reason == "timeout"
    assert result.diagnostics.planner_calls == 2
    assert result.diagnostics.tools == ("search_learning_cards",)


def test_external_cancellation_reaches_planner() -> None:
    async def scenario() -> None:
        entered_second = asyncio.Event()
        stopped = asyncio.Event()

        class SlowPlanner:
            async def choose(self, task: str, evidence: str | None, request_id: str, step: int) -> PlannerStep:
                if step == 1:
                    return _plan("search_learning_cards", query="sqlite")
                entered_second.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    stopped.set()
                    raise
                pytest.fail("task was not cancelled")

        task = asyncio.create_task(BoundedToolAgent(SlowPlanner()).run("資料を調べて：SQLite", "request-test"))
        await asyncio.wait_for(entered_second.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped.is_set()

    asyncio.run(scenario())


def test_openai_planner_sends_only_current_task_evidence_and_no_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, Any] = {}

    class FakeResponses:
        async def parse(self, **kwargs: Any) -> object:
            calls["request"] = kwargs
            return SimpleNamespace(
                output_parsed=ToolChoice(action="answer", query=None, card_id=None),
                usage=SimpleNamespace(input_tokens=80, output_tokens=18),
            )

    class FakeClient:
        responses = FakeResponses()

        def __init__(self, _settings: Settings, *, max_retries: int, timeout: float, **kwargs: Any) -> None:
            calls["config"] = (max_retries, timeout)

        async def close(self) -> None:
            calls["closed"] = True

    async def scenario() -> None:
        planner = OpenAIToolPlanner(Settings(provider="openai", openai_api_key="dummy-key"))
        result = await BoundedToolAgent(planner).run("資料を調べて：文脈予算", "request-test")
        assert result.diagnostics.reason == "direct"
        assert result.diagnostics.input_tokens == 80
        assert result.diagnostics.output_tokens == 18
        await planner.aclose()

    monkeypatch.setattr(openai_tool_planner, "build_personal_openai", FakeClient)
    asyncio.run(scenario())
    request = calls["request"]
    assert json.loads(request["input"]) == {"task": "文脈予算", "evidence": None}
    assert request["store"] is False
    assert request["max_output_tokens"] == 160
    assert request["extra_headers"]["X-Client-Request-Id"] == "request-test-tool-1"
    assert request["text_format"] is ToolChoice
    assert calls["config"] == (0, 8)
    assert calls["closed"]
