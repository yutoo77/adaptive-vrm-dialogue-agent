from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Literal

from app.model_usage import estimated_cost

MAX_REFLECTION_OUTPUT_TOKENS = 1200
MAX_AUTOMATIC_PAYLOAD_BYTES = 28_000
# 40k for bounded UTF-8 payload / instructions / schema / protocol framing, plus 25% for Standard cache writes.
_AUTOMATIC_INPUT_TOKEN_RESERVE = 50_000
_MICROS_PER_USD = 1_000_000
_MAX_CONTINUATION_MS = 120_000
BudgetCode = Literal["reserved", "daily_budget", "rate_limited", "budget_unavailable", "request_too_large"]


@dataclass(slots=True)
class _Continuation:
    owner: object
    issued_ms: int
    used: bool = False


@dataclass(frozen=True, slots=True)
class ReflectionReservation:
    code: BudgetCode
    reserved_usd: float | None = None
    _continuation: _Continuation | None = field(default=None, repr=False, compare=False)


class ReflectionBudget:
    """Atomic conservative runtime reservations, not the provider's billing ledger."""

    def __init__(
        self, database_path: str | Path, model: str, *, max_calls: int, max_usd: float,
        min_interval_seconds: float = 45, clock: Callable[[], datetime] | None = None,
    ) -> None:
        if str(database_path) in {"", ":memory:"}:
            raise ValueError("Automatic model use needs a durable reservation database.")
        pricing = estimated_cost(model, _AUTOMATIC_INPUT_TOKEN_RESERVE, MAX_REFLECTION_OUTPUT_TOKENS)
        if (
            pricing is None or not 1 <= max_calls <= 1000 or not math.isfinite(max_usd) or not 0 < max_usd <= 1000
            or not math.isfinite(min_interval_seconds) or not 0 <= min_interval_seconds <= 3600
        ):
            raise ValueError("Automatic model use requires a verified model and bounded budget.")
        self.model = model
        self._unit_micros = math.ceil(pricing * _MICROS_PER_USD)
        self._max_calls = max_calls
        self._max_micros = math.floor(max_usd * _MICROS_PER_USD)
        self._min_interval_ms = math.ceil(min_interval_seconds * 1000)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = Lock()
        self._identity = object()
        self._connection = sqlite3.connect(str(database_path), check_same_thread=False, timeout=.15)
        try:
            with self._connection:
                self._connection.execute("""
                    CREATE TABLE IF NOT EXISTS reflection_budget (
                        day TEXT PRIMARY KEY,
                        calls INTEGER NOT NULL CHECK(calls >= 0),
                        reserve_micros INTEGER NOT NULL CHECK(reserve_micros >= 0),
                        latest_request_ms INTEGER NOT NULL
                    )
                """)
        except sqlite3.Error:
            self._connection.close()
            raise

    def reserve(
        self, model: str, payload_bytes: int, *, allow_followup: bool = False,
    ) -> ReflectionReservation:
        return self._reserve(model, payload_bytes, allow_followup=allow_followup)

    def reserve_followup(
        self, model: str, payload_bytes: int, initial: ReflectionReservation,
    ) -> ReflectionReservation:
        ticket = initial._continuation
        if initial.code != "reserved" or ticket is None or ticket.owner is not self._identity:
            return ReflectionReservation("budget_unavailable")
        return self._reserve(model, payload_bytes, continuation=ticket)

    def _reserve(
        self, model: str, payload_bytes: int, *, allow_followup: bool = False,
        continuation: _Continuation | None = None,
    ) -> ReflectionReservation:
        if model != self.model:
            return ReflectionReservation("budget_unavailable")
        if not 0 < payload_bytes <= MAX_AUTOMATIC_PAYLOAD_BYTES:
            return ReflectionReservation("request_too_large")
        now = self._clock()
        if now.tzinfo is None:
            return ReflectionReservation("budget_unavailable")
        day = now.astimezone(UTC).date().isoformat()
        at_ms = math.floor(now.timestamp() * 1000)
        try:
            with self._lock, self._connection:
                if continuation is not None:
                    if continuation.used or not 0 <= at_ms - continuation.issued_ms <= _MAX_CONTINUATION_MS:
                        return ReflectionReservation("budget_unavailable")
                    # This is an attempt, including any failure before committing the reservation.
                    continuation.used = True
                self._connection.execute("BEGIN IMMEDIATE")
                row = self._connection.execute(
                    "SELECT calls, reserve_micros FROM reflection_budget WHERE day = ?", (day,),
                ).fetchone()
                calls, consumed = row or (0, 0)
                if calls >= self._max_calls or consumed + self._unit_micros > self._max_micros:
                    return ReflectionReservation("daily_budget")
                last = self._connection.execute("SELECT MAX(latest_request_ms) FROM reflection_budget").fetchone()
                if continuation is None and last and last[0] is not None and at_ms - last[0] < self._min_interval_ms:
                    return ReflectionReservation("rate_limited")
                self._connection.execute(
                    "INSERT INTO reflection_budget VALUES (?, ?, ?, ?) ON CONFLICT(day) DO UPDATE SET "
                    "calls=excluded.calls, reserve_micros=excluded.reserve_micros, "
                    "latest_request_ms=excluded.latest_request_ms",
                    (day, calls + 1, consumed + self._unit_micros, at_ms),
                )
        except sqlite3.Error:
            # Unknown commit or timeout: do not guess at allowance or refund this request.
            return ReflectionReservation("budget_unavailable")
        ticket = _Continuation(self._identity, at_ms) if allow_followup else None
        return ReflectionReservation("reserved", self._unit_micros / _MICROS_PER_USD, ticket)

    def close(self) -> None:
        with self._lock:
            self._connection.close()


def build_reflection_budget(
    database_path: str, model: str | None, *, max_calls: int, max_usd: float,
) -> ReflectionBudget | None:
    if model is None:
        return None
    try:
        return ReflectionBudget(database_path, model, max_calls=max_calls, max_usd=max_usd)
    except (sqlite3.Error, ValueError):
        return None
