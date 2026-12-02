"""Check the owner's selected personal Project without reading Adaptive data."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openai import APIConnectionError, APIStatusError, APITimeoutError

from app.config import ConfigurationError, Settings
from app.evaluation_ledger import EvaluationBudgetRejected, EvaluationLedger, charge_evaluation
from app.model_usage import estimated_cost
from app.personal_openai import OPENAI_ORIGIN, build_personal_openai, classify_openai_failure

MODELS = ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.2-astra")
SMOKE_MODEL = "gpt-6.2-sol"
SMOKE_LIMIT = Decimal("0.015")  # 6k input and 128 output at Standard, rounded up.


async def verify(settings: Settings, *, remote: bool, generate: bool, ceiling: Decimal = Decimal(0)) -> dict:
    record: dict = {
        "configuration": settings.openai_credential_state,
        "endpoint": OPENAI_ORIGIN, "scope_source": "adaptive_explicit",
        "metadata_requests": 0, "generation_attempts": 0, "credit_verified_by_api": False,
    }
    if settings.openai_credential_state != "configured" or not remote:
        return {**record, "status": "local_only"}
    if generate and ceiling < SMOKE_LIMIT:
        return {**record, "status": "local_budget_denied"}
    async with build_personal_openai(settings, timeout=14, max_retries=0) as api:
        model_access: dict[str, str] = {}
        for model in MODELS:
            record["metadata_requests"] += 1
            try:
                await api.models.retrieve(model)
                model_access[model] = "visible"
            except APIStatusError as error:
                failure = classify_openai_failure(error.status_code, error.code)
                model_access[model] = failure
                if failure in {"authentication", "quota", "rate_limit", "upstream_failure"}:
                    break
            except APITimeoutError:
                model_access[model] = "timeout"
                break
            except APIConnectionError:
                model_access[model] = "connection"
                break
        record["models"] = model_access
        failures = [value for value in model_access.values() if value != "visible"]
        hard = next((reason for reason in failures if reason in {
            "authentication", "quota", "rate_limit", "timeout", "connection", "upstream_failure",
        }), None)
        if hard:
            return {**record, "status": hard}
        if "visible" not in model_access.values():
            return {**record, "status": failures[0] if failures else "model_unavailable"}
        if not generate:
            return {**record, "status": "model_metadata_only"}
        if model_access.get(SMOKE_MODEL) != "visible":
            return {**record, "status": model_access.get(SMOKE_MODEL, "model_unavailable")}
        record["generation_attempts"] = 1
        record["reserved_usd"] = float(SMOKE_LIMIT)
        try:
            response = await api.responses.create(
                model=SMOKE_MODEL, input="架空の確認。『接続できたよ。』とだけ答えて。",
                reasoning={"effort": "low"}, max_output_tokens=128, store=False, service_tier="default",
            )
            usage = response.usage
            if usage:
                record.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                              estimated_usd=estimated_cost(SMOKE_MODEL, usage.input_tokens, usage.output_tokens))
            status = "generation_completed" if response.status == "completed" else "generation_incomplete"
            return {**record, "status": status}
        except APIStatusError as error:
            return {**record, "status": classify_openai_failure(error.status_code, error.code)}
        except APITimeoutError:
            return {**record, "status": "timeout"}
        except APIConnectionError as error:
            if isinstance(error.__cause__, EvaluationBudgetRejected):
                return {**record, "status": "local_budget_denied", "generation_attempts": 0, "reserved_usd": 0}
            return {**record, "status": "connection"}


def _positive_amount(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError("Enter a USD amount.") from error
    if not amount.is_finite() or not Decimal(0) < amount <= Decimal(1_000_000):
        raise argparse.ArgumentTypeError("Enter a positive finite USD amount.")
    return amount


def _local_evaluation_ledger(ceiling: Decimal) -> EvaluationLedger:
    local = os.getenv("LOCALAPPDATA")
    directory = (Path(local) if local else Path.home() / ".local" / "state") / "AdaptiveCharacterLab"
    directory.mkdir(parents=True, exist_ok=True)
    return EvaluationLedger(directory / "experience-validation-v1.sqlite3", ceiling)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remote", action="store_true", help="Check allowed models on the owner-approved Project.")
    parser.add_argument("--generate-sol", action="store_true", help="Allow one fixed synthetic Sol generation.")
    parser.add_argument("--verified-credit-usd", type=_positive_amount)
    parser.add_argument("--approved-usd", type=_positive_amount)
    args = parser.parse_args()
    if args.generate_sol and not (args.remote and args.verified_credit_usd and args.approved_usd):
        parser.error("Generation requires --remote and both USD limits, verified in the personal Billing UI.")
    try:
        settings = Settings.from_env()
        ceiling = min(Decimal(10), args.verified_credit_usd, args.approved_usd) if args.generate_sol else Decimal(0)
        if args.generate_sol and settings.openai_credential_state == "configured":
            ledger = _local_evaluation_ledger(ceiling)
            before = ledger.report()["reserved_attempts"]
            with charge_evaluation(ledger):
                result = asyncio.run(verify(settings, remote=True, generate=True, ceiling=ceiling))
            result.pop("reserved_usd", None)
            result["evaluation_ledger"] = ledger.report()
            result["new_reserved_attempts"] = result["evaluation_ledger"]["reserved_attempts"] - before
        else:
            result = asyncio.run(verify(settings, remote=args.remote, generate=False))
    except ConfigurationError:
        result = {"status": "invalid_app_configuration", "generation_attempts": 0}
    except EvaluationBudgetRejected:
        result = {"status": "local_budget_denied", "generation_attempts": 0}
    except (OSError, sqlite3.Error):
        # The ledger is fail-closed: no outgoing POST is permitted before durable reservation.
        # A write failure during observation does not imply the earlier request was not sent.
        result = {"status": "local_ledger_error", "generation_attempts": "check_existing_ledger"}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] in {"local_only", "model_metadata_only", "generation_completed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
