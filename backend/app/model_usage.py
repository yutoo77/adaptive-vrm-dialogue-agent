from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Effort = Literal["none", "low", "medium", "high"]

# USD per million input, cached input, and output tokens, Standard short context.
# Fixed reference rates, 2026-11-27; not the billing ledger.
_RATES: dict[str, tuple[float, float, float]] = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6.2-astra": (8.00, 0.40, 40.00),
}


class ModelRun(BaseModel):
    model: str
    calls: int
    elapsed_ms: int
    first_content_ms: int | None = Field(default=None, ge=0)
    provider_load_ms: int | None = Field(default=None, ge=0)
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None
    estimated_usd: float | None = None
    rejected_outputs: int = 0


def default_effort(model: str) -> Effort:
    return "low" if model.startswith(("gpt-6.2-", "gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol")) else "none"


def estimated_cost(model: str, incoming: int, outgoing: int, cached: int = 0) -> float | None:
    model_key = next((key for key in _RATES if model == key or (
        model.startswith(key + "-") and model[len(key) + 1:].replace("-", "").isdigit()
    )), None)
    if model_key is None or incoming > 272_000:
        return None
    input_rate, cache_rate, output_rate = _RATES[model_key]
    cached = min(incoming, max(0, cached))
    return round(((incoming - cached) * input_rate + cached * cache_rate + outgoing * output_rate) / 1e6, 8)
