"""Aggregate all outbound attempts only while running the owner's synthetic evaluation."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from decimal import Decimal
from pathlib import Path

from app.model_usage import estimated_cost

_UNIT = Decimal(100_000_000)
_INPUT_RESERVE = 40_000
_MODELS = {"gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.2-astra"}


class EvaluationBudgetRejected(RuntimeError):
    pass


class EvaluationLedger:
    """An immutable USD ceiling and monotonic reservations survive retries and restarts."""

    max_output_tokens = 1600
    max_requests = 100

    def __init__(self, path: Path, balance_usd: Decimal) -> None:
        if not balance_usd.is_finite() or balance_usd <= 0:
            raise ValueError("A positive owner-verified credit balance is required.")
        self.path = path.absolute()
        self.cap = int(min(balance_usd, Decimal(10)) * _UNIT)
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS evaluation_cap (id INTEGER PRIMARY KEY CHECK(id=1), units INTEGER)")
            db.execute("INSERT OR IGNORE INTO evaluation_cap VALUES (1, ?)", (self.cap,))
            if db.execute("SELECT units FROM evaluation_cap WHERE id=1").fetchone()[0] != self.cap:
                raise EvaluationBudgetRejected("This evaluation ledger was opened with a different ceiling.")
            db.execute(
                "CREATE TABLE IF NOT EXISTS evaluation_attempts (id INTEGER PRIMARY KEY, model TEXT, reserved INTEGER,"
                " status INTEGER, input_tokens INTEGER, output_tokens INTEGER, estimated INTEGER)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=2)

    def reserve(self, raw: bytes, *, image: bool = False) -> int:
        # Text and schema are bounded on the wire, well below the reserved token upper allowance.
        if len(raw) > (1_100_000 if image else 32_000):
            raise EvaluationBudgetRejected("Evaluation payload exceeds the priced envelope.")
        try:
            body = json.loads(raw)
            model, limit = body["model"], body["max_output_tokens"]
            invalid = (
                not isinstance(model, str) or model not in _MODELS or type(limit) is not int
                or not 1 <= limit <= self.max_output_tokens
                or body.get("service_tier", "default") != "default" or body.get("store") is not False
                or body.get("tools") or body.get("background") or body.get("previous_response_id")
                or body.get("conversation")
            )
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise EvaluationBudgetRejected("Evaluation payload was not priced.") from error
        if invalid:
            raise EvaluationBudgetRejected("Evaluation model or operation is outside the priced envelope.")
        cost = estimated_cost(model, _INPUT_RESERVE, limit)
        assert cost is not None  # Explicit reference-rate list above.
        reserved = int(Decimal(str(cost)) * _UNIT)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            count, total = db.execute("SELECT count(*), coalesce(sum(reserved),0) FROM evaluation_attempts").fetchone()
            if count >= self.max_requests or total + reserved > self.cap:
                raise EvaluationBudgetRejected("Evaluation ledger cap reached; request not sent.")
            cursor = db.execute("INSERT INTO evaluation_attempts(model,reserved) VALUES (?,?)", (model, reserved))
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def observe(self, attempt: int, status: int, usage: object = None) -> None:
        inputs = usage.get("input_tokens") if isinstance(usage, dict) else None
        outputs = usage.get("output_tokens") if isinstance(usage, dict) else None
        valid = all(type(value) is int and 0 <= value <= 2_000_000 for value in (inputs, outputs))
        with closing(self._connect()) as db, db:
            model = db.execute("SELECT model FROM evaluation_attempts WHERE id=?", (attempt,)).fetchone()[0]
            estimate = estimated_cost(model, inputs, outputs) if valid else None
            db.execute(
                "UPDATE evaluation_attempts SET status=?, input_tokens=?, output_tokens=?, estimated=? WHERE id=?",
                (status, inputs if valid else None, outputs if valid else None,
                 int(Decimal(str(estimate)) * _UNIT) if estimate is not None else None, attempt),
            )

    def report(self) -> dict:
        with closing(self._connect()) as db:
            count, reserved, metered, incoming, outgoing, estimate = db.execute(
                "SELECT count(*), coalesce(sum(reserved),0), count(estimated), coalesce(sum(input_tokens),0),"
                " coalesce(sum(output_tokens),0), coalesce(sum(estimated),0) FROM evaluation_attempts"
            ).fetchone()
        return {
            "cap_usd": float(Decimal(self.cap)/_UNIT), "reserved_attempts": count,
            "reserved_usd": float(Decimal(reserved)/_UNIT), "metered_attempts": metered,
            "input_tokens_from_metered_attempts": incoming, "output_tokens_from_metered_attempts": outgoing,
            "estimated_usd_for_metered_attempts": float(Decimal(estimate)/_UNIT),
            "not_metered": count-metered, "invoice_verified": False,
        }


active_evaluation: ContextVar[EvaluationLedger | None] = ContextVar("active_adaptive_evaluation", default=None)


def request_ledger() -> EvaluationLedger | None:
    ledger = active_evaluation.get()
    if ledger is None and os.getenv("ADAPTIVE_EVALUATION_REQUIRED") == "1":
        raise EvaluationBudgetRejected("No evaluation ledger; request not sent.")
    return ledger


@contextmanager
def charge_evaluation(ledger: EvaluationLedger) -> Iterator[None]:
    token = active_evaluation.set(ledger)
    try:
        yield
    finally:
        active_evaluation.reset(token)
