"""Phase 2-B only: retain uncertain reservations, reconcile metered text requests."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from app.evaluation_ledger import EvaluationBudgetRejected

_UNIT = 100_000_000
_CAP = 6 * _UNIT
_ATTEMPTS = 120
_INPUT = 40_000
_RATES = {"gpt-6-luna": (10, 50), "gpt-6.2-sol": (200, 1000), "gpt-6.2-astra": (800, 4000)}
_FIELDS = {
    "model", "input", "instructions", "safety_identifier", "reasoning", "text", "max_output_tokens", "store",
    "service_tier", "stream",
}


def _text_only(value: object) -> bool:
    if isinstance(value, str):
        return bool(value)
    if not isinstance(value, list) or not value:
        return False
    for item in value:
        if (not isinstance(item, dict) or item.get("role") not in {"user", "assistant", "system", "developer"}
                or set(item) - {"role", "content", "type"} or item.get("type", "message") != "message"):
            return False
        content = item.get("content")
        if not isinstance(content, str) and not (
            isinstance(content, list) and content and all(
                isinstance(part, dict) and set(part) == {"type", "text"} and part["type"] == "input_text"
                and isinstance(part["text"], str) for part in content
            )
        ):
            return False
    return True


def _units(model: str, inputs: int, outputs: int) -> tuple[int, int]:
    incoming, outgoing = _RATES[model]
    estimate = inputs * incoming + outputs * outgoing
    # Charge uncached input and leave room for a separate 30-minute cache write (1.25x input).
    return estimate, (inputs * incoming * 9 + 3) // 4 + outputs * outgoing


class QualityLedger:
    """Only the evaluation launcher uses this ledger; earlier allowances are read-only."""

    def __init__(self, path: Path, *, cap_units: int | None = None, attempt_cap: int | None = None) -> None:
        if cap_units is not None and not 1 <= cap_units <= _CAP:
            raise ValueError("Outside this evaluation ledger's maximum budget.")
        if attempt_cap is not None and not 1 <= attempt_cap <= _ATTEMPTS:
            raise ValueError("Outside this evaluation ledger's maximum attempts.")
        self.path = path
        self._cap_units = cap_units
        self._attempt_cap = attempt_cap
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS quality_attempts (id INTEGER PRIMARY KEY, model TEXT NOT NULL,"
                " output_limit INTEGER NOT NULL, reserved INTEGER NOT NULL, status INTEGER,"
                " input_tokens INTEGER, output_tokens INTEGER, estimated INTEGER, ceiling INTEGER, anomaly INTEGER"
                " NOT NULL DEFAULT 0)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=2)

    def reserve(self, raw: bytes, *, image: bool = False) -> int:
        if image or len(raw) > 32_000:
            raise EvaluationBudgetRejected("Outside text-only quality evaluation envelope.")
        try:
            body = json.loads(raw)
            model, limit = body["model"], body["max_output_tokens"]
            if (not isinstance(model, str) or model not in _RATES or type(limit) is not int or not 1 <= limit <= 1600
                    or body["store"] is not False or body.get("service_tier", "default") != "default"
                    or not isinstance(body.get("instructions", ""), str)
                    or not isinstance(body.get("safety_identifier", ""), str)
                    or set(body) - _FIELDS or not _text_only(body["input"])):
                raise ValueError
        except (ValueError, KeyError, TypeError) as error:
            raise EvaluationBudgetRejected("Unpriced evaluation request.") from error
        _, reserved = _units(model, _INPUT, limit)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            count, accounted, anomalies = db.execute(
                "SELECT count(*), coalesce(sum(coalesce(ceiling,reserved)),0), coalesce(sum(anomaly),0)"
                " FROM quality_attempts"
            ).fetchone()
            if anomalies or count >= self.attempt_cap or accounted + reserved > self.cap_units:
                raise EvaluationBudgetRejected("Quality evaluation cap or usage reconciliation stop.")
            cursor = db.execute(
                "INSERT INTO quality_attempts(model,output_limit,reserved) VALUES(?,?,?)", (model, limit, reserved),
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def observe(self, attempt: int, status: int, usage: object = None) -> None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            model, limit, previous = db.execute(
                "SELECT model,output_limit,estimated FROM quality_attempts WHERE id=?", (attempt,),
            ).fetchone()
            if previous is not None:
                return
            db.execute("UPDATE quality_attempts SET status=? WHERE id=?", (status, attempt))
            if not 200 <= status < 300 or not isinstance(usage, dict):
                return
            inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
            if type(inputs) is not int or type(outputs) is not int or inputs <= 0 or outputs < 0:
                return
            if inputs > _INPUT or outputs > limit:
                db.execute("UPDATE quality_attempts SET anomaly=1 WHERE id=?", (attempt,))
                return
            estimate, ceiling = _units(model, inputs, outputs)
            db.execute(
                "UPDATE quality_attempts SET input_tokens=?,output_tokens=?,estimated=?,ceiling=? WHERE id=?",
                (inputs, outputs, estimate, ceiling, attempt),
            )

    def report(self) -> dict:
        with closing(self._connect()) as db, db:
            rows = db.execute(
                "SELECT model,count(*),count(estimated),sum(reserved),sum(coalesce(ceiling,reserved)),"
                " sum(estimated),sum(input_tokens),sum(output_tokens),sum(anomaly) FROM quality_attempts GROUP BY model"
            ).fetchall()
        groups = [{
            "model": model, "attempts": count, "metered": metered, "gross_reserved_usd": reserved / _UNIT,
            "accounted_usd": accounted / _UNIT, "estimated_usd": (estimated or 0) / _UNIT,
            "input_tokens": inputs or 0, "output_tokens": outputs or 0, "anomalies": anomalies,
        } for model, count, metered, reserved, accounted, estimated, inputs, outputs, anomalies in rows]
        return {"cap_usd": self.cap_units / _UNIT, "attempt_cap": self.attempt_cap,
                "groups": groups, "invoice_verified": False}

    @property
    def cap_units(self) -> int:
        return self._cap_units if self._cap_units is not None else _CAP

    @property
    def attempt_cap(self) -> int:
        return self._attempt_cap if self._attempt_cap is not None else _ATTEMPTS


def quality_ledger() -> QualityLedger:
    local = os.getenv("LOCALAPPDATA")
    if not local:
        raise EvaluationBudgetRejected("Windows local app data is required for this trial.")
    directory = Path(local) / "AdaptiveCharacterLab"
    directory.mkdir(parents=True, exist_ok=True)
    return QualityLedger(directory / "character-quality-validation-v1.sqlite3")
