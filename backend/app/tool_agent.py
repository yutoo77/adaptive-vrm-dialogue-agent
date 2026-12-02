from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from time import monotonic
from typing import Literal, Protocol
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, ValidationError

ToolName = Literal["search_learning_cards", "read_learning_card"]
AgentStop = Literal[
    "not_requested", "invalid_task", "direct", "completed", "no_match",
    "limit_reached", "invalid_choice", "planner_error", "timeout", "tool_error",
]

MAX_TASK_CHARS = 400
MAX_QUERY_CHARS = 80
MAX_TOOL_CALLS = 2
MAX_CONTEXT_CHARS = 1200
_LOOKUP_PREFIX = re.compile(r"^資料を調べて\s*[:：]\s*")


@dataclass(frozen=True, slots=True)
class LearningCard:
    id: str
    title: str
    keywords: tuple[str, ...]
    body: str


# Closed, authored corpus. No file paths, user-provided sources or external lookups.
_CARDS = (
    LearningCard(
        "context-budget", "会話の文脈予算",
        ("context", "文脈", "トークン", "要約", "入力予算", "履歴"),
        "直近の会話と今の質問に関係する記憶を優先する。"
        "古い発言は必要な部分だけ要約し、関連しない記憶を取り除く。"
        "文字数上限はトークン数の実測とは区別する。",
    ),
    LearningCard(
        "sqlite-transactions", "SQLiteのトランザクション",
        ("sqlite", "データベース", "db", "トランザクション", "コミット", "ロールバック"),
        "複数の更新を一つのトランザクションにまとめ、全件成功でコミットし、"
        "失敗したらロールバックする。外部API待ちの間は書き込みロックを保持しない。",
    ),
    LearningCard(
        "stream-cancel", "ストリーミング応答の停止",
        ("streaming", "ストリーミング", "キャンセル", "停止", "ndjson", "暫定"),
        "生成途中の断片は暫定表示にとどめる。停止が保存開始より先に成立した場合は履歴へ追加しない。"
        "すでに再生した音声は取り消せないため、以後の再生を停止する。",
    ),
)
CATALOG_HINT = " / ".join(f"{card.id}（{card.title}）" for card in _CARDS)


class ToolChoice(BaseModel):
    """Closed model output; null argument slots are required in the wire schema."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, revalidate_instances="always")
    action: Literal["answer", "search_learning_cards", "read_learning_card"]
    query: str | None
    card_id: str | None


@dataclass(frozen=True, slots=True)
class PlannerStep:
    choice: object
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class CardReference:
    id: str
    title: str
    text: str | None = None

    def as_data(self) -> dict[str, str]:
        value = {"id": self.id, "title": self.title}
        if self.text is not None:
            value["text"] = self.text
        return value


class ToolPlanner(Protocol):
    async def choose(self, task: str, evidence: str | None, request_id: str, step: int) -> PlannerStep:
        """Select a tool using only the explicit current task and bounded local results."""
        ...


@dataclass(frozen=True, slots=True)
class AgentDiagnostics:
    reason: AgentStop
    planner_calls: int = 0
    tools: tuple[ToolName, ...] = ()
    elapsed_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class AgentOutcome:
    context: str | None
    diagnostics: AgentDiagnostics


def _normalize(text: str) -> str:
    return normalize("NFKC", text).casefold().strip()


def _search(query: str) -> tuple[LearningCard, ...]:
    query = _normalize(query)
    terms = set(re.findall(r"[a-z0-9]+", query))
    scored = []
    for card in _CARDS:
        hits = sum(
            word in terms if word.isascii() else word in query
            for word in card.keywords
        )
        if hits:
            scored.append((hits, card))
    return tuple(card for _, card in sorted(scored, key=lambda item: (-item[0], item[1].id))[:3])


class MockToolPlanner:
    async def choose(self, task: str, evidence: str | None, request_id: str, step: int) -> PlannerStep:
        if evidence:
            references = json.loads(evidence)["cards"]
            if len(references) == 1:
                return PlannerStep(ToolChoice(action="read_learning_card", query=None, card_id=references[0]["id"]))
            return PlannerStep(ToolChoice(action="answer", query=None, card_id=None))
        cards = _search(task)
        query = " ".join(card.keywords[0] for card in cards) or task[:MAX_QUERY_CHARS]
        return PlannerStep(ToolChoice(action="search_learning_cards", query=query, card_id=None))


class BoundedToolAgent:
    """One explicit lookup, at most two decisions and calls; no mutation authority."""

    def __init__(self, planner: ToolPlanner, *, timeout_seconds: float = 8) -> None:
        if not 0 < timeout_seconds <= 8:
            raise ValueError("Tool timeout must be greater than zero and at most 8 seconds.")
        self._planner = planner
        self._timeout_seconds = timeout_seconds

    async def run(self, message: str, request_id: str) -> AgentOutcome:
        stripped = message.strip()
        match = _LOOKUP_PREFIX.match(stripped)
        if not match:
            return AgentOutcome(None, AgentDiagnostics("not_requested"))
        task = stripped[match.end():].strip()
        if not task or len(task) > MAX_TASK_CHARS:
            return AgentOutcome(None, AgentDiagnostics("invalid_task"))

        started = monotonic()
        calls = 0
        tools: list[ToolName] = []
        input_tokens: list[int] = []
        output_tokens: list[int] = []
        evidence: dict[str, CardReference] = {}

        def context(*, include_empty: bool = False) -> str | None:
            if not evidence and not include_empty:
                return None
            return json.dumps(
                {"source": "local_learning_cards_v1", "cards": [ref.as_data() for ref in evidence.values()]},
                ensure_ascii=False,
                separators=(",", ":"),
            )

        def finish(reason: AgentStop, *, keep_results: bool = True) -> AgentOutcome:
            return AgentOutcome(
                context() if keep_results else None,
                AgentDiagnostics(
                    reason, calls, tuple(tools), round((monotonic() - started) * 1000),
                    sum(input_tokens) if calls > 0 and len(input_tokens) == calls else None,
                    sum(output_tokens) if calls > 0 and len(output_tokens) == calls else None,
                ),
            )

        try:
            async with asyncio.timeout(self._timeout_seconds):
                for index in range(MAX_TOOL_CALLS):
                    calls += 1
                    try:
                        step = await self._planner.choose(
                            task, context(include_empty=bool(tools)), request_id, index + 1,
                        )
                    except (asyncio.CancelledError, TimeoutError):
                        raise
                    except ValidationError:
                        return finish("invalid_choice", keep_results=False)
                    except Exception:
                        return finish("planner_error", keep_results=False)
                    if step.input_tokens is not None:
                        input_tokens.append(step.input_tokens)
                    if step.output_tokens is not None:
                        output_tokens.append(step.output_tokens)
                    try:
                        decision = ToolChoice.model_validate(step.choice)
                    except ValidationError:
                        return finish("invalid_choice", keep_results=False)
                    if decision.action == "answer":
                        if decision.query is not None or decision.card_id is not None:
                            return finish("invalid_choice", keep_results=False)
                        if not tools:
                            return finish("direct")
                        return finish("completed" if evidence else "no_match")
                    if decision.action == "search_learning_cards":
                        query = decision.query
                        if (
                            not query or not query.strip()
                            or len(query) > MAX_QUERY_CHARS or decision.card_id is not None
                        ):
                            return finish("invalid_choice", keep_results=False)
                        tools.append(decision.action)
                        for card in _search(query):
                            if card.id not in evidence:
                                evidence[card.id] = CardReference(card.id, card.title)
                    else:
                        if decision.query is not None or not decision.card_id:
                            return finish("invalid_choice", keep_results=False)
                        # Details can only follow a search hit from this request.
                        previous = evidence.get(decision.card_id)
                        if previous is None or previous.text is not None:
                            return finish("invalid_choice", keep_results=False)
                        tools.append(decision.action)
                        card = next(card for card in _CARDS if card.id == decision.card_id)
                        evidence[card.id] = CardReference(card.id, card.title, card.body)
                    if len(context() or "") > MAX_CONTEXT_CHARS:
                        return finish("tool_error", keep_results=False)
        except TimeoutError:
            return finish("timeout", keep_results=False)
        except Exception:
            # Neither dynamic exception text nor raw plan arguments enter diagnostics.
            return finish("tool_error", keep_results=False)
        return finish("limit_reached" if evidence else "no_match")
