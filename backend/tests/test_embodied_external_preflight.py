import asyncio
from decimal import Decimal

from app.providers import ProviderError
from app.vision import bounded_jpeg
from scripts.evaluate_embodied_external import _chart, _Report, planned_cost


def test_fixed_suite_has_a_small_bounded_plan_and_a_local_synthetic_image() -> None:
    assert planned_cost(vision=False) == (5, Decimal("0.553528"))
    assert planned_cost(vision=True) == (6, Decimal("0.596528"))
    assert bounded_jpeg(_chart())


def test_billing_failure_stops_the_remaining_planned_calls() -> None:
    async def rejected():
        raise ProviderError(429, "openai_quota_exhausted", "private upstream error")

    async def not_called():
        raise AssertionError

    async def run():
        report = _Report()
        assert await report.run("first", rejected) is None
        assert await report.run("second", not_called) is None
        assert report.attempts == 1
        assert report.rows[1]["status"] == "not_run_after_provider_block"
        assert "private upstream error" not in str(report.rows)

    asyncio.run(run())
