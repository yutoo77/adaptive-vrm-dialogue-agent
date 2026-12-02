from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime

from app.model_usage import estimated_cost

DEEP_MODEL = "gpt-6.2-astra"
DEEP_OUTPUT_CAP = 1600
_STANDARD_INPUT_RESERVE = 36_000
_COMPLEX = re.compile(
    r"じっくり|深く(?:考え|検討)|複数の(?:選択肢|条件|方針)|比較.{0,22}(?:判断|整理|優先)|"
    r"(?:制約|論点).{0,20}(?:整理|比較|優先)|理由も含め.{0,14}(?:比べ|比較|検討)"
)
_BRIEF = re.compile(r"簡潔に|手短に|一言で|短く(?:答え|教え|返し|まとめ)")
_QUOTED = re.compile(r"「[^」]*」|『[^』]*』")


@dataclass(frozen=True, slots=True)
class DepthDecision:
    use_deep: bool
    reason: str
    reserved_usd: float | None = None


class DepthBudget:
    """UTC daily conservative reservation. Persist only aggregate calls/cost, never prompts."""

    def __init__(self, database_path: str, model: str, max_calls: int, max_usd: float) -> None:
        if model != DEEP_MODEL:
            raise ValueError("Deep routing requires a model with a verified budget.")
        cost = estimated_cost(model, _STANDARD_INPUT_RESERVE, DEEP_OUTPUT_CAP)
        if cost is None or max_calls < 1 or max_usd <= 0:
            raise ValueError("Invalid deep routing budget.")
        self._connection = sqlite3.connect(database_path, check_same_thread=False, timeout=.15)
        self._max_calls = max_calls
        self._limit_micros = int(max_usd * 1_000_000)
        self._unit_micros = round(cost * 1_000_000)
        with self._connection:
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS depth_budget ("
                "day TEXT PRIMARY KEY, calls INTEGER NOT NULL, reserve_micros INTEGER NOT NULL)"
            )

    def decide(self, message: str, *, consent: bool, today: date | None = None) -> DepthDecision:
        if not consent:
            return DepthDecision(False, "disabled_by_user")
        request = _QUOTED.sub("", message)
        if not _COMPLEX.search(request) or _BRIEF.search(request):
            return DepthDecision(False, "ordinary_turn")
        day = (today or datetime.now(UTC).date()).isoformat()
        try:
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                record = self._connection.execute(
                    "SELECT calls, reserve_micros FROM depth_budget WHERE day = ?", (day,),
                ).fetchone()
                calls, consumed = record or (0, 0)
                if calls >= self._max_calls or consumed + self._unit_micros > self._limit_micros:
                    return DepthDecision(False, "daily_budget")
                self._connection.execute(
                    "INSERT INTO depth_budget(day,calls,reserve_micros) VALUES(?,?,?) "
                    "ON CONFLICT(day) DO UPDATE SET calls=excluded.calls,reserve_micros=excluded.reserve_micros",
                    (day, calls + 1, consumed + self._unit_micros),
                )
        except sqlite3.Error:
            # No verified reservation, no expensive call.
            return DepthDecision(False, "budget_unavailable")
        return DepthDecision(True, "explicit_complexity", self._unit_micros / 1_000_000)

    def close(self) -> None:
        self._connection.close()
