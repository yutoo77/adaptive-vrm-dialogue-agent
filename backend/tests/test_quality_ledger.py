import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.evaluation_ledger import EvaluationBudgetRejected
from scripts import quality_ledger


def _body(**overrides) -> bytes:
    return json.dumps({
        "model": "gpt-6.2-sol", "input": [{"role": "user", "content": "架空の実験"}],
        "instructions": "指示", "safety_identifier": "adaptive-evaluation",
        "stream": True, "reasoning": {"effort": "low"}, "max_output_tokens": 1200, "store": False,
        **overrides,
    }).encode()


def test_only_verified_usage_releases_reservation(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = quality_ledger.QualityLedger(path)
    unresolved = ledger.reserve(_body())
    metered = ledger.reserve(_body())
    ledger.observe(unresolved, 503)
    ledger.observe(metered, 200)
    before = ledger.report()["groups"][0]
    assert before["metered"] == 0 and before["accounted_usd"] == before["gross_reserved_usd"]

    usage = {"input_tokens": 2500, "output_tokens": 100}
    ledger.observe(metered, 200, usage)
    ledger.observe(metered, 200, {"input_tokens": 99, "output_tokens": 1})
    observed = quality_ledger.QualityLedger(path).report()["groups"][0]
    assert observed["input_tokens"] == 2500 and observed["metered"] == 1
    assert observed["gross_reserved_usd"] / 2 < observed["accounted_usd"] < observed["gross_reserved_usd"]


@pytest.mark.parametrize("overrides", [
    {"model": "unknown"}, {"store": True}, {"service_tier": "priority"}, {"previous_response_id": "resp_test"},
    {"max_output_tokens": True}, {"max_output_tokens": 1601}, {"input": "a" * 32_001},
    {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "data:example"}]}]},
    {"instructions": [{"role": "user", "content": "not text"}]},
])
def test_unpriced_or_non_text_requests_do_not_reserve(tmp_path, overrides):
    ledger = quality_ledger.QualityLedger(tmp_path / "ledger.db")
    with pytest.raises(EvaluationBudgetRejected):
        ledger.reserve(_body(**overrides))
    assert not ledger.report()["groups"]


def test_reservations_are_atomic_and_usage_anomaly_halts(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_ledger, "_ATTEMPTS", 2)
    ledger = quality_ledger.QualityLedger(tmp_path / "ledger.db")

    def reserve(_: int) -> int | None:
        try:
            return ledger.reserve(_body())
        except EvaluationBudgetRejected:
            return None

    with ThreadPoolExecutor(4) as workers:
        accepted = [item for item in workers.map(reserve, range(7)) if item is not None]
    assert len(accepted) == 2
    monkeypatch.setattr(quality_ledger, "_ATTEMPTS", 100)
    ledger.observe(accepted[0], 200, {"input_tokens": 1, "output_tokens": 1201})
    assert ledger.report()["groups"][0]["anomalies"] == 1
    assert reserve(0) is None
