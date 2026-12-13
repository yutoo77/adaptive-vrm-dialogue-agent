import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.reflection_budget import MAX_AUTOMATIC_PAYLOAD_BYTES, ReflectionBudget, build_reflection_budget

MODEL = "gpt-6-luna"


def test_durable_global_rate_and_daily_reservations_survive_restart(tmp_path: Path) -> None:
    path = tmp_path / "reservations.db"
    now = datetime(2026, 11, 27, 23, 59, 50, tzinfo=UTC)

    def clock() -> datetime:
        return now

    budget = ReflectionBudget(path, MODEL, max_calls=2, max_usd=.01, min_interval_seconds=45, clock=clock)
    reservation = budget.reserve(MODEL, 50)
    assert reservation.code == "reserved"
    assert reservation.reserved_usd == .0056
    budget.close()
    budget = ReflectionBudget(path, MODEL, max_calls=2, max_usd=.008, min_interval_seconds=45, clock=clock)
    now += timedelta(seconds=15)
    assert budget.reserve(MODEL, 50).code == "rate_limited"  # Midnight doesn't reset the global gap.
    now += timedelta(seconds=40)
    assert budget.reserve(MODEL, 50).code == "reserved"
    now += timedelta(seconds=45)
    assert budget.reserve(MODEL, 50).code == "daily_budget"  # USD exhausted despite one call left.
    assert budget.reserve("another-model", 50).code == "budget_unavailable"
    assert budget.reserve(MODEL, MAX_AUTOMATIC_PAYLOAD_BYTES + 1).code == "request_too_large"
    budget.close()
    with sqlite3.connect(path) as db:
        assert [row[1] for row in db.execute("PRAGMA table_info(reflection_budget)")] == [
            "day", "calls", "reserve_micros", "latest_request_ms",
        ]
        assert db.execute("SELECT SUM(calls), SUM(reserve_micros) FROM reflection_budget").fetchone() == (2, 11200)


def test_parallel_instances_cannot_both_reserve_the_last_slot(tmp_path: Path) -> None:
    path = tmp_path / "reservations.db"
    first = ReflectionBudget(path, MODEL, max_calls=1, max_usd=1, min_interval_seconds=0)
    second = ReflectionBudget(path, MODEL, max_calls=1, max_usd=1, min_interval_seconds=0)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda budget: budget.reserve(MODEL, 1000).code, (first, second)))
        assert sorted(codes) == ["daily_budget", "reserved"]
    finally:
        first.close()
        second.close()
    assert build_reflection_budget(":memory:", MODEL, max_calls=1, max_usd=1) is None
    assert build_reflection_budget(str(path), "unknown", max_calls=1, max_usd=1) is None


def test_single_use_continuation_counts_against_durable_daily_budget(tmp_path: Path) -> None:
    path = tmp_path / "job-budget.db"
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)

    def clock() -> datetime:
        return now

    first = ReflectionBudget(path, MODEL, max_calls=2, max_usd=.0112, clock=clock)
    other = ReflectionBudget(path, MODEL, max_calls=2, max_usd=.0112, clock=clock)
    try:
        reserved = first.reserve(MODEL, 50, allow_followup=True)
        assert reserved.code == "reserved"
        assert other.reserve_followup(MODEL, 50, reserved).code == "budget_unavailable"
        assert first.reserve(MODEL, 50).code == "rate_limited"
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: first.reserve_followup(MODEL, 50, reserved).code, range(2)))
        assert sorted(statuses) == ["budget_unavailable", "reserved"]
        now += timedelta(seconds=60)
        assert other.reserve(MODEL, 50).code == "daily_budget"
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT calls, reserve_micros FROM reflection_budget").fetchone() == (2, 11200)
    finally:
        first.close()
        other.close()


def test_continuation_expires_without_consuming_another_daily_slot(tmp_path: Path) -> None:
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    budget = ReflectionBudget(tmp_path / "expired.db", MODEL, max_calls=2, max_usd=1, clock=lambda: now)
    try:
        first = budget.reserve(MODEL, 50, allow_followup=True)
        now += timedelta(seconds=121)
        assert budget.reserve_followup(MODEL, 50, first).code == "budget_unavailable"
        assert budget.reserve(MODEL, 50).code == "reserved"
    finally:
        budget.close()


def test_two_declared_followups_are_individually_counted(tmp_path: Path) -> None:
    budget = ReflectionBudget(tmp_path / "budget.sqlite3", MODEL, max_calls=3, max_usd=1,
                              min_interval_seconds=0)
    try:
        root = budget.reserve(MODEL, 80, allow_followup=True, max_followups=2)
        assert root.code == "reserved"
        assert budget.reserve_followup(MODEL, 80, root).code == "reserved"
        assert budget.reserve_followup(MODEL, 80, root).code == "reserved"
        assert budget.reserve_followup(MODEL, 80, root).code == "budget_unavailable"
        assert budget.reserve(MODEL, 80).code == "daily_budget"
    finally:
        budget.close()


def test_semantic_chain_reserves_every_stage_atomically_and_returns_only_unused_holds(tmp_path: Path) -> None:
    solo = "gpt-6.2-sol"
    path = tmp_path / "mixed-chain.db"
    primary = ReflectionBudget(path, MODEL, max_calls=4, max_usd=15, min_interval_seconds=0,
                               additional_models=(solo,))
    contender = ReflectionBudget(path, solo, max_calls=4, max_usd=15, min_interval_seconds=0,
                                 additional_models=(MODEL,))
    try:
        job = primary.reserve_chain(MODEL, 200, (("rebuild", solo), ("verify", solo)))
        assert job.code == "reserved"
        assert contender.reserve_chain(solo, 100, (("verify", MODEL),)).code == "daily_budget"
        assert primary.take_stage(job, "verify", MODEL, 200).code == "budget_unavailable"
        assert contender.take_stage(job, "verify", solo, 200).code == "budget_unavailable"
        assert primary.take_stage(job, "verify", solo, 200).code == "reserved"
        assert primary.take_stage(job, "verify", solo, 200).code == "budget_unavailable"
        primary.release_chain(job)
        primary.release_chain(job)
        assert primary.take_stage(job, "rebuild", solo, 200).code == "budget_unavailable"
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT calls, reserve_micros FROM reflection_budget").fetchone() == (2, 142800)
        assert contender.reserve_chain(solo, 100, (("verify", MODEL),)).code == "reserved"
    finally:
        primary.close()
        contender.close()


def test_personal_defaults_fit_a_long_synthetic_day_of_mixed_jobs(tmp_path: Path) -> None:
    from app.config import Settings

    settings = Settings()
    now = datetime(2026, 12, 5, 4, tzinfo=UTC)
    sol = "gpt-6.2-sol"
    path = tmp_path / "daily-capacity.db"
    budget = ReflectionBudget(
        path, sol, max_calls=settings.experience_reflection_daily_calls,
        max_usd=settings.experience_reflection_daily_usd,
        min_interval_seconds=settings.experience_reflection_min_interval_seconds, clock=lambda: now,
    )
    try:
        # 32 learning opportunities over 16 minutes; half are full
        # three-call repairs, the rest are two-call feedback jobs. The
        # competing lane can still reserve a complete chain at the end.
        for index in range(32):
            now += timedelta(seconds=30)
            stages = (("rebuild", sol), ("verify", sol)) if index % 2 == 0 else (("verify", sol),)
            reserved = budget.reserve_chain(sol, 1500, stages)
            assert reserved.code == "reserved"
            for stage, model in stages:
                assert budget.take_stage(reserved, stage, model, 1500).code == "reserved"
            budget.release_chain(reserved)
        now += timedelta(seconds=30)
        assert budget.reserve_chain(sol, 1000, (("verify", sol),)).code == "reserved"
    finally:
        budget.close()
