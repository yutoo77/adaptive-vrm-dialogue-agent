"""Bounded synthetic checks for real OpenAI adapters; no owner's app or DB is opened."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sqlite3
from dataclasses import replace
from decimal import Decimal
from time import perf_counter

import av
import numpy as np
from openai import APIStatusError

from app.config import ConfigurationError, Settings
from app.conversation import ConversationMessage, DialogueContext, MemoryProvenance, MemorySnippet
from app.evaluation_ledger import EvaluationBudgetRejected, charge_evaluation
from app.experience_evidence import ExperienceTurn, ExperienceVerification, ExperienceWindow, ReflectionModelFailure
from app.experience_proposals import ApprovedMemorySnapshot, discover_approved_for_review, grounded_review_drafts
from app.memory_retrieval import MemoryRetriever
from app.model_usage import estimated_cost
from app.openai_experience import OpenAIExperienceExtractor
from app.openai_vision import OPENAI_VISION_MODEL, OUTPUT_LIMIT, OpenAIVisionProvider
from app.persistent_memory import PersistentMemoryStore
from app.personal_openai import classify_openai_failure
from app.proactive_planner import InitiativeInput, InitiativeSource, OpenAIProactivePlanner
from app.providers import OpenAIProvider, ProviderError
from app.reflection_budget import MAX_REFLECTION_OUTPUT_TOKENS
from app.vision import ExternalVisionFailure, VisualObservation
from scripts.check_personal_openai import _local_evaluation_ledger, _positive_amount

SOL, LUNA, ASTRA = "gpt-6.2-sol", "gpt-6-luna", "gpt-6.2-astra"
_OUT = 840
_ATTEMPTS = ((SOL, _OUT), (SOL, _OUT), (LUNA, MAX_REFLECTION_OUTPUT_TOKENS),
             (ASTRA, MAX_REFLECTION_OUTPUT_TOKENS), (LUNA, 256))


def planned_cost(*, vision: bool) -> tuple[int, Decimal]:
    limits = _ATTEMPTS + (((OPENAI_VISION_MODEL, OUTPUT_LIMIT),) if vision else ())
    amounts = [estimated_cost(model, 40_000, limit) for model, limit in limits]
    if any(cost is None for cost in amounts):
        raise ValueError("A model is missing a verified reference rate.")
    return len(limits), sum(Decimal(str(cost)) for cost in amounts)


def _chart() -> bytes:
    data = np.full((240, 400, 3), 244, dtype=np.uint8)
    data[39:195, 48:52] = (54, 53, 61)
    data[191:195, 49:358] = (54, 53, 61)
    data[113:191, 108:171] = (209, 90, 85)
    data[60:191, 231:294] = (66, 110, 182)
    encoder = av.CodecContext.create("mjpeg", "w")
    encoder.width, encoder.height = 400, 240
    encoder.pix_fmt = "yuvj420p"
    return bytes(encoder.encode(av.VideoFrame.from_ndarray(data, format="rgb24"))[0])


def _chart_checks(observation: VisualObservation) -> dict[str, bool]:
    text = "。".join([observation.description, *(item.detail for item in observation.details)])
    return {
        "visible": observation.visibility == "visible",
        "bar_chart": bool(re.search(r"棒(?:グラフ|が|は|を)", text)),
        "right_is_taller": bool(re.search(r"(?:右|青)[^。]{0,14}(?:高|長)|(?:左|赤)[^。]{0,14}(?:低|短)", text)),
    }


class _Report:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.attempts = 0
        self.blocked = False

    async def run(self, name, method, *args):
        if self.blocked:
            self.rows.append({"case": name, "status": "not_run_after_provider_block"})
            return None
        self.attempts += 1
        started = perf_counter()
        try:
            async with asyncio.timeout(32):
                result = await method(*args)
        except ProviderError as error:
            self.rows.append({"case": name, "status": "provider_error", "code": error.code})
            self.blocked = error.code in {
                "authentication_failed", "openai_permission_denied", "openai_quota_exhausted",
                "provider_unreachable", "rate_limited", "evaluation_budget",
            }
            return None
        except (ReflectionModelFailure, ExternalVisionFailure) as error:
            status = error.failure if isinstance(error, ReflectionModelFailure) else error.category
            self.blocked = status in {"authentication", "permissions", "quota", "rate_limit", "evaluation_budget"}
            self.rows.append({"case": name, "status": status})
            return None
        except Exception as error:
            origin = error if isinstance(error, APIStatusError) else error.__cause__
            if isinstance(origin, APIStatusError):
                status = classify_openai_failure(origin.status_code, origin.code)
                self.blocked = status in {"authentication", "permissions", "quota", "rate_limit"}
                self.rows.append({"case": name, "status": status})
                return None
            self.rows.append({"case": name, "status": "failed", "error_type": type(error).__name__})
            return None
        self.rows.append({"case": name, "status": "received", "ms": round((perf_counter() - started) * 1000)})
        return result

    def annotate(self, **fields) -> None:
        self.rows[-1].update(fields)


async def evaluate(credential: Settings, *, vision: bool) -> _Report:
    report = _Report()
    isolated = replace(
        credential, provider="openai", openai_model=SOL, openai_dialogue_effort="low",
        openai_max_retries=0, semantic_dialogue_max_output_tokens=_OUT,
        request_timeout_seconds=19, experience_reflection_timeout_seconds=24,
    )
    assert isolated.openai_credential_state == "configured"
    record = MemorySnippet("synthetic", "昨年の展示の目印は赤い栞だった。", MemoryProvenance(
        "episodic", "episode", "架空の星図展示", None, "2025-11-26T10:00:00+00:00", False,
    ))
    dialogue = OpenAIProvider(isolated)
    try:
        for name, message, context in (
            ("correction", "赤い栞は去年。今年は青い栞に決めたよ。今の色を一言で答えて。",
             DialogueContext((), relevant_memories=(record,), semantic_direction=True)),
            ("quoted_emotion", "『合格した！』は友達からの引用。私は結果待ち。助言は要らないよ。",
             DialogueContext((ConversationMessage("user", "展示の申込み、まだ結果が来ていない。"),),
                             semantic_direction=True)),
        ):
            result = await report.run(name, dialogue.generate_reply, message, context, "balanced", name)
            if result is not None:
                passed = ("青" in result.text) if name == "correction" else (
                    result.semantic is not None and result.semantic.intent != "celebrate"
                )
                report.annotate(contract_passed=passed, synthetic_reply=result.text[:200],
                                direction=result.semantic.model_dump() if result.semantic else None,
                                usage=result.model_run.model_dump() if result.model_run else None)
    finally:
        await dialogue.aclose()

    turns = (
        ExperienceTurn(turn_id="1" * 32, scene="casual", message="前に一緒に青い星図を作ったね。"),
        ExperienceTurn(turn_id="2" * 32, scene="learning",
                       message="星図作りの説明は、これからは見取り図を先に見せてもらえると助かる。"),
    )
    window = ExperienceWindow(turns=turns, approved=(), allow_related_lookup=True)
    draft = OpenAIExperienceExtractor(replace(isolated, experience_reflection_model=LUNA))
    try:
        first = await report.run("reflection", draft.extract, window)
    finally:
        await draft.aclose()
    if first is not None:
        report.annotate(drafts=len(grounded_review_drafts(first.drafts, window)), requested_lookups=len(first.lookups),
                        usage=first.run.model_dump() if first.run else None)
        store = PersistentMemoryStore.in_memory()
        try:
            seed, _ = store.create("星図作りでは、一緒に青い星図を作った。", kind="episodic")
            expanded, _ = await discover_approved_for_review(
                window, ApprovedMemorySnapshot(()), first.lookups, {seed.id: (seed.revision, seed.content_hash)},
                store, MemoryRetriever(store),
            )
            if expanded.rows:
                reviewed = replace(isolated, experience_reflection_model=ASTRA, experience_reflection_effort="medium")
                verifier = OpenAIExperienceExtractor(reviewed)
                new_window = window.model_copy(
                    update={"approved": expanded.references(), "allow_related_lookup": False},
                )
                try:
                    second = await report.run("reflection_verification", verifier.verify, ExperienceVerification(
                        window=new_window, initial_drafts=grounded_review_drafts(first.drafts, window),
                    ))
                    if second is not None:
                        report.annotate(drafts=len(grounded_review_drafts(second.drafts, new_window)),
                                        usage=second.run.model_dump() if second.run else None)
                finally:
                    await verifier.aclose()
            else:
                report.rows.append({
                    "case": "reflection_verification", "status": "not_run_no_verified_additional_source",
                })
        finally:
            store.close()

    proactive = OpenAIProactivePlanner(isolated, LUNA)
    try:
        choice = await report.run("initiative_wait", proactive.choose, InitiativeInput(
            "casual", "架空の星図を作っている。", "今日は離席するから、その話は今は続けないで。",
            "うん。ここで区切ろう。", (InitiativeSource("project", "架空の星図", "次は星図の配置を考える。"),),
        ), "synthetic-initiative")
        if choice is not None:
            report.annotate(choice=choice.choice.model_dump() if choice.choice else None,
                            contract_passed=bool(choice.choice and choice.choice.action in {"wait", "later"}),
                            usage=choice.usage.model_dump() if choice.usage else None)
    finally:
        await proactive.aclose()
    if vision:
        vision_result = await report.run("synthetic_chart", OpenAIVisionProvider(isolated).observe_with_usage, _chart())
        if vision_result is not None:
            observation, usage = vision_result
            checks = _chart_checks(observation)
            report.annotate(observation=observation.model_dump(), checks=checks,
                            contract_passed=all(checks.values()), usage=usage.model_dump())
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-real", action="store_true")
    parser.add_argument("--allow-synthetic-vision", action="store_true")
    parser.add_argument("--verified-credit-usd", type=_positive_amount)
    parser.add_argument("--approved-usd", type=_positive_amount)
    args = parser.parse_args()
    count, reserve = planned_cost(vision=args.allow_synthetic_vision)
    ready = {"max_generation_attempts": count, "conservative_reserve_usd": float(reserve)}
    if not args.run_real:
        print(json.dumps({"status": "not_run", **ready}))
        return
    if not args.verified_credit_usd or not args.approved_usd:
        parser.error("Owner-verified credit and an approved limit are required.")
    ceiling = min(Decimal(10), args.verified_credit_usd, args.approved_usd)
    if reserve > ceiling:
        parser.error("The proposed fixed suite exceeds the approved limit; no request was made.")
    try:
        settings = Settings.from_env()
    except ConfigurationError:
        parser.error("Adaptive configuration is invalid; no request was made.")
    if settings.openai_credential_state != "configured":
        parser.error("No complete Adaptive personal Project configuration; no request was made.")
    try:
        ledger = _local_evaluation_ledger(ceiling)
        previous = ledger.report()
        if (Decimal(str(previous["reserved_usd"])) + reserve > ceiling
                or previous["reserved_attempts"] + count > 100):
            parser.error("The proposed suite would exceed the remaining shared evaluation limit; nothing was sent.")
        with charge_evaluation(ledger):
            results = asyncio.run(evaluate(settings, vision=args.allow_synthetic_vision))
        after = ledger.report()
    except EvaluationBudgetRejected:
        parser.error("The local evaluation ledger denied this operation.")
    except (OSError, sqlite3.Error):
        parser.error("The local evaluation ledger reported an error; inspect existing reservations before retrying.")
    print(json.dumps({
        **ready, "case_attempts": results.attempts, "cases": results.rows, "evaluation_ledger": after,
        "new_reserved_attempts": after["reserved_attempts"] - previous["reserved_attempts"],
    }, indent=2))


if __name__ == "__main__":
    main()
