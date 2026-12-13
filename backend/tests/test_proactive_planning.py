from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import httpx2
import pytest

from app.config import ConfigurationError, Settings
from app.conversation import ConversationMessage
from app.core_auth import DESKTOP_PROACTIVE_CAPABILITY, CoreCredentials
from app.core_speech_lease import CORE_SPEECH_ACTIVITY_PATH
from app.living_policy import (
    ProactiveClaim,
    ProactiveObserved,
    ProactiveOptions,
    ProactivePolicy,
    initiative_topic_candidate,
)
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.proactive_planner import (
    InitiativeBudget,
    InitiativeChoice,
    InitiativeInput,
    InitiativeResult,
    InitiativeSource,
    OpenAIProactivePlanner,
    grounded_preview,
    grounded_spoken_line,
)

SESSION = "synthetic-initiative-a"
OTHER = "synthetic-initiative-b"
DESKTOP = "desk-" + "f" * 32
QUESTION = "灯籠模型、昨日で一区切りだね。"
OPTIONS = ProactiveOptions(enabled=True, model_planning=True, speak=True, local_minute=720)
ACTIVE_PROJECT = MemoryTimeline(horizon="ongoing", topic="灯籠模型")
GENERATED_LINE = "よかったら、灯籠模型の次の段取りを一緒に整理してみませんか？"


@dataclass
class RecordingBudget:
    allowed: bool = True
    reserved: list[tuple[str, int]] = field(default_factory=list)

    def reserve(self, model: str, payload_bytes: int) -> bool:
        self.reserved.append((model, payload_bytes))
        return self.allowed

    def close(self) -> None:
        pass


class TestPlannerFixture:
    __test__ = False
    model = "gpt-6.2-sol"

    def __init__(self, choice: InitiativeChoice, *, blocked: bool = False) -> None:
        self.choice = choice
        self.inputs: list[InitiativeInput] = []
        self.entered, self.release, self.cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        if not blocked:
            self.release.set()

    async def choose(self, context: InitiativeInput, request_id: str) -> InitiativeResult:
        assert len(request_id) == 32
        self.inputs.append(context)
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return InitiativeResult(self.choice)

    async def aclose(self) -> None:
        pass


def _fixture(*, blocked=False, action="speak", index=0, intent="plan_next_step", preview=None,
             spoken_line=GENERATED_LINE, cooldown_seconds=0):
    store = PersistentMemoryStore(":memory:")
    project, _ = store.create("灯籠模型の次は照明を決める。", facet="project", timeline=ACTIVE_PROJECT)
    planner = TestPlannerFixture(
        InitiativeChoice(action=action, intent=intent, index=index, preview=preview, spoken_line=spoken_line),
        blocked=blocked,
    )
    budget = RecordingBudget()
    policy = ProactivePolicy(cooldown_seconds=cooldown_seconds, planner=planner, budget=budget)
    return store, project, planner, budget, policy


def _begin(policy, *items, opts=OPTIONS, message=QUESTION, reply="ここまで一緒に作ってきたね。",
           scene="general", session_id=SESSION, **kwargs):
    proposal = policy.decide(opts, message, scene, items, turns=2, session_id=session_id,
                             reply=reply, has_image=False, **kwargs)
    assert proposal.action == "pending" and proposal.plan_offer
    return ProactiveClaim(offer=proposal.plan_offer, session_id=session_id, options=opts)


def test_consent_is_confirmed_after_commit_and_delivery_is_rechecked_after_synthesis():
    async def run():
        store, item, planner, budget, policy = _fixture()
        request = _begin(policy, item)
        assert budget.reserved == [] and planner.inputs == []
        assert policy.poll(request.model_copy(update={"session_id": OTHER}), store).reason == "stale"
        assert budget.reserved == []
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        offer = policy.poll(request, store)
        assert offer.action == "suggest" and offer.intent == "plan_next_step" and offer.speech_offer
        assert offer.preview == GENERATED_LINE
        assert len(budget.reserved) == 1
        assert planner.inputs[0].sources[0].topic == "灯籠模型"
        assert policy.poll(request, store).action == "wait"
        claimed = request.model_copy(update={"offer": offer.speech_offer})
        assert policy.claim(claimed, store) == GENERATED_LINE
        assert policy.delivery_pending(claimed.offer)
        assert policy.claim(claimed, store) is None
        # Synthesis can now run. Another client starts a new turn before HTML audio starts.
        policy.interfere()
        assert not policy.deliver(claimed, store)
        await policy.aclose()

    asyncio.run(run())


def test_revoke_opt_in_or_change_an_input_during_planning_discards_result():
    async def run():
        store, item, planner, budget, policy = _fixture(blocked=True)
        peer, _ = store.create("舞台の脚を磨く。", facet="project", timeline=MemoryTimeline(horizon="ongoing"))
        request = _begin(policy, item, peer)
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        store.update(peer.id, "舞台の輪郭を変えた。", expected_revision=1)
        assert policy.poll(request, store).reason == "stale"
        await asyncio.wait_for(planner.cancelled.wait(), 1)
        assert policy.poll(request, store).action == "wait"
        no_consent = _begin(policy, item)
        assert policy.poll(no_consent.model_copy(update={"options": ProactiveOptions()}), store).action == "wait"
        assert len(budget.reserved) == 1
        await policy.aclose()

    asyncio.run(run())


def test_retired_transcript_dependencies_cannot_be_reintroduced_through_planning():
    async def run():
        store, item, planner, budget, policy = _fixture()
        linked, _ = store.create("以前の仮の色は紫だった。")
        request = _begin(policy, item, transcript_dependencies=((linked.id, 1, linked.content_hash),))
        assert store.delete(linked.id)
        assert policy.poll(request, store).reason == "stale"
        assert planner.inputs == [] and budget.reserved == []
        await policy.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(("action", "index", "intent", "expected"), [
    ("wait", None, None, "model_wait"),
    ("later", None, None, "model_later"),
    ("speak", 3, "check_in", "model_unavailable"),
    ("wait", 0, "check_in", "model_unavailable"),
])
def test_decline_bad_index_and_inconsistent_action_never_emit_a_suggestion(action, index, intent, expected):
    async def run():
        store, item, planner, _budget, policy = _fixture(action=action, intent=intent, index=index)
        request = _begin(policy, item)
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        rejected = policy.poll(request, store)
        assert rejected.action == "wait" and rejected.reason == expected and rejected.speech_offer is None
        await policy.aclose()

    asyncio.run(run())


def test_model_can_choose_relevance_without_keyword_but_cannot_bypass_voice_permission():
    async def run():
        actual_question = "灯籠模型の照明、その後どうしたの？"
        store, item, planner, _, policy = _fixture(
            action="speak", intent="check_in", preview=actual_question, spoken_line="灯籠模型は、その後どうかな？",
        )
        request = _begin(policy, item, message="灯籠模型の照明がやっと完成したよ。")
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        ready = policy.poll(request, store)
        assert ready.intent == "check_in" and ready.speech_offer is None
        assert ready.preview == actual_question
        await policy.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("discard", ["revision", "another_client", "quiet", "expiry", None])
def test_later_respects_original_offer_and_never_replans_or_speaks(discard):
    async def run():
        preview = "灯籠模型の照明、今度一緒に考えようか？"
        store, item, planner, budget, policy = _fixture(action="later", preview=preview)
        request = _begin(policy, item, now=100)
        assert policy.poll(request, store, now=101).reason == "model_pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        pending = policy.poll(request, store, now=102)
        assert pending.action == "pending" and pending.reason == "model_later" and pending.retry_after_ms == 12_000
        assert pending.plan_offer == request.offer and pending.preview is None and pending.speech_offer is None
        assert policy.poll(request, store, now=113).retry_after_ms == 1000
        if discard == "revision":
            store.update(item.id, "計画を撤回しました。", expected_revision=item.revision)
        elif discard == "another_client":
            policy.interfere()
        elif discard == "quiet":
            request = request.model_copy(update={"options": OPTIONS.model_copy(update={"local_minute": 0})})
        result = policy.poll(request, store, now=141 if discard == "expiry" else 114)
        if discard is None:
            assert (result.action, result.presentation, result.preview) == ("suggest", "deferred", preview)
            assert result.speech_offer is None
        else:
            assert result.action == "wait" and result.preview is None and result.speech_offer is None
        assert policy.poll(request, store, now=142).reason == "stale"
        assert len(budget.reserved) == len(planner.inputs) == 1
        await policy.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(("action", "expected_presentation"), [("prepare", "prepared"), ("show", "visible")])
def test_prepare_is_a_manual_draft_not_a_generated_question_or_voice(action, expected_presentation):
    async def run():
        preview = "灯籠模型の次はどこから始めようか？"
        store, item, planner, _, policy = _fixture(action=action, preview=preview)
        request = _begin(policy, item)
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        ready = policy.poll(request, store)
        assert (ready.action, ready.presentation, ready.speech_offer) == ("suggest", expected_presentation, None)
        assert ready.preview == (preview if action == "show" else None)
        await policy.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(("legacy_action", "can_display"), [("prepare", True), ("show", False)])
def test_undeliverable_desktop_choice_never_allocates_offer_or_cooldown(legacy_action, can_display):
    async def run():
        store, item, planner, budget, policy = _fixture(action=legacy_action, cooldown_seconds=45 * 60)
        try:
            options = OPTIONS.model_copy(update={"display": can_display, "speak": not can_display})
            request = _begin(policy, item, opts=options, session_id=DESKTOP, now=100)
            assert policy.poll(request, store, now=101).reason == "model_pending"
            await asyncio.wait_for(planner.entered.wait(), 1)
            unsupported = policy.poll(request, store, now=102)
            assert (unsupported.action, unsupported.reason) == ("wait", "model_not_deliverable")
            assert not (unsupported.plan_offer or unsupported.display_offer or unsupported.speech_offer)
            assert planner.inputs[0].surface == "desktop"
            assert planner.inputs[0].allow_display is can_display
            assert planner.inputs[0].allow_voice is (not can_display)

            planner.choice = InitiativeChoice(action="show", intent="plan_next_step", index=0)
            planner.entered.clear()
            display = OPTIONS.model_copy(update={"display": True, "speak": False})
            retry = _begin(policy, item, opts=display, session_id=DESKTOP, now=103)
            assert policy.poll(retry, store, now=104).reason == "model_pending"
            await asyncio.wait_for(planner.entered.wait(), 1)
            offer = policy.poll(retry, store, now=105)
            assert offer.action == "suggest" and offer.display_offer and not offer.speech_offer
            claim = retry.model_copy(update={"offer": offer.display_offer})
            shown = policy.present(claim, store, now=106)
            assert shown is not None and shown.presentation == "visible" and shown.label == "灯籠模型"
            assert shown.preview and grounded_preview(shown.preview, shown.label) == shown.preview
            assert policy.present(claim, store, now=107) is None
            assert len(budget.reserved) == len(planner.inputs) == 2
        finally:
            await policy.aclose()
            store.close()

    asyncio.run(run())


def test_initiative_worker_deadline_returns_wait_without_retries(monkeypatch):
    monkeypatch.setattr("app.living_policy._MODEL_TIMEOUT_SECONDS", 0.05)

    async def run():
        store, item, planner, budget, policy = _fixture(blocked=True)
        try:
            display = OPTIONS.model_copy(update={"display": True, "speak": False})
            request = _begin(policy, item, opts=display, session_id=DESKTOP)
            assert policy.poll(request, store).reason == "model_pending"
            await asyncio.wait_for(planner.entered.wait(), 1)
            await asyncio.wait_for(planner.cancelled.wait(), 1)
            outcome = policy.poll(request, store)
            assert (outcome.action, outcome.reason) == ("wait", "model_timeout")
            assert not (outcome.plan_offer or outcome.display_offer or outcome.speech_offer)
            assert policy.poll(request, store).reason == "stale"
            assert len(budget.reserved) == len(planner.inputs) == 1
        finally:
            await policy.aclose()
            store.close()

    asyncio.run(run())


def test_initiative_topic_candidate_carries_forward_a_named_project_without_inventing_its_color():
    store = PersistentMemoryStore(":memory:")
    try:
        project, _ = store.create(
            "布の気球は生地を仮留めした。", facet="project",
            timeline=MemoryTimeline(horizon="ongoing", topic="布の気球", scope="general"),
        )
        unrelated, _ = store.create(
            "紙の天文盤は説明を直す。", facet="goal",
            timeline=MemoryTimeline(horizon="ongoing", topic="紙の天文盤"),
        )
        current = "布の気球は色を決めずに、次の一歩へ進む。"
        assert initiative_topic_candidate(current, "general", (unrelated, project)) == (project,)
        assert initiative_topic_candidate(current, "consultation", (unrelated, project)) == ()
        assert "色" not in project.content
    finally:
        store.close()


@pytest.mark.parametrize(("message", "extra_topic"), [
    ("「布の気球」について次の一歩へ進む。", None),
    ("布の気球は何色だっけ？", None),
    ("布の気球の次の一歩へ進むのは2026年9月1日の話だよ。", None),
    ("ところで、布の気球の次の一歩へ進む。", None),
    ("布の気球と紙の天文盤の次の一歩へ進む。", "紙の天文盤"),
    ("布の気球の次の一歩へ進む。", "布の気球"),
])
def test_initiative_topic_candidate_abstains_for_quotes_history_or_ambiguity(message, extra_topic):
    store = PersistentMemoryStore(":memory:")
    try:
        project, _ = store.create(
            "布の気球は生地を仮留めした。", facet="project",
            timeline=MemoryTimeline(horizon="ongoing", topic="布の気球"),
        )
        candidates = (project,)
        if extra_topic:
            other, _ = store.create(
                "次の試作で形を確かめる。", facet="goal",
                timeline=MemoryTimeline(horizon="ongoing", topic=extra_topic),
            )
            candidates += (other,)
        assert initiative_topic_candidate(message, "general", candidates) == ()
    finally:
        store.close()


def test_consultation_respects_direct_request_to_speak_but_not_quotation_or_negation():
    async def run():
        store, item, planner, budget, policy = _fixture()
        for message in (
            "相談はここで一区切りだね。", "「声で提案して」と言った例を考えて。", "声で提案してほしくない。",
        ):
            rejected = policy.decide(
                OPTIONS, message, "consultation", (item,), has_image=False, turns=2, session_id=SESSION, reply="うん。",
            )
            assert (rejected.action, rejected.reason) == ("wait", "quiet")
        assert budget.reserved == []
        request = _begin(policy, item, scene="consultation", message="灯籠模型のこと、声でひとこと提案して。")
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        ready = policy.poll(request, store)
        assert ready.speech_offer
        claim = request.model_copy(update={"offer": ready.speech_offer})
        assert policy.claim(claim, store) == GENERATED_LINE
        assert policy.deliver(claim, store)
        assert not policy.deliver(claim, store)
        await policy.aclose()

    asyncio.run(run())


def test_explicit_focus_precedes_model_reservation_but_quotation_does_not_pause() -> None:
    async def run():
        store, item, planner, budget, policy = _fixture()
        blocked = policy.decide(
            OPTIONS, "今は作業に集中したい。次に何をするかは後で。", "casual", (item,),
            has_image=False, turns=2, session_id=SESSION, reply="うん。",
        )
        assert (blocked.action, blocked.reason) == ("wait", "quiet")
        assert not planner.inputs and not budget.reserved
        quoted = policy.decide(
            OPTIONS, "「今は作業に集中したい」と表示して。", "casual", (item,),
            has_image=False, turns=2, session_id=SESSION, reply="うん。",
        )
        assert quoted.reason != "quiet"
        await policy.aclose()
        store.close()

    asyncio.run(run())


def test_sensitive_text_or_source_is_not_repeated_in_a_background_call():
    async def run():
        store, item, planner, budget, policy = _fixture()
        key = "sk-" + "fixture_only_x" * 3
        source, _ = store.create("連絡先は owner@example.invalid。", facet="project", timeline=ACTIVE_PROJECT)
        variants = (
            {"message": f"値は {key} だったよ。"},
            {"reply": f"値は {key} だったよ。"},
            {"recent": (ConversationMessage("user", f"値は {key} だったよ。"),)},
        )
        for changes in variants:
            result = policy.decide(
                OPTIONS, scene="general", selected=(item,), turns=2, session_id=SESSION, has_image=False,
                **({"message": QUESTION, "reply": "続けられるね。"} | changes),
            )
            assert result.action == "wait"
        assert planner.inputs == [] and budget.reserved == []
        request = _begin(policy, source, item)
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        assert len(planner.inputs[0].sources) == 1
        assert "@" not in planner.inputs[0].to_wire() and key not in planner.inputs[0].to_wire()
        await policy.aclose()

    asyncio.run(run())


def test_persistent_budget_limits_retries_after_restart(tmp_path: Path):
    file = str(tmp_path / "synthetic.sqlite")
    first = InitiativeBudget(file, "gpt-6.2-sol")
    assert first.reserve("gpt-6.2-sol", 5000)
    first.close()
    again = InitiativeBudget(file, "gpt-6.2-sol")
    assert not again.reserve("gpt-6.2-sol", 5000)
    assert not again.reserve("gpt-6-luna", 5000)
    again.close()
    with pytest.raises(ValueError, match="durable"):
        InitiativeBudget(":memory:", "gpt-6.2-sol")


def test_background_waits_spend_decision_budget_but_do_not_use_offer_cooldown(tmp_path: Path):
    async def run():
        start = datetime(2026, 12, 5, 9, tzinfo=UTC)
        t = 0
        model = "gpt-6.2-sol"
        planner = TestPlannerFixture(InitiativeChoice(action="wait", intent=None, index=None))
        options = OPTIONS.model_copy(update={"everyday": True})
        with closing(PersistentMemoryStore.in_memory()) as store:
            budget = InitiativeBudget(str(tmp_path / "separate-decision.sqlite"), model,
                                      clock=lambda: start + timedelta(seconds=t))
            policy = ProactivePolicy(planner=planner, budget=budget)
            try:
                # Ten real reservations within 20 minutes. No wait consumes the visible-offer window.
                for index in range(10):
                    t = 90 * index
                    request = _begin(policy, opts=options, now=t)
                    assert policy.poll(request, store, now=t).action == "pending"
                    await asyncio.sleep(0)
                    assert policy.poll(request, store, now=t + 1).reason == "model_wait"
                    if index == 0:
                        too_soon = _begin(policy, opts=options, now=t + 2)
                        assert policy.poll(too_soon, store, now=t + 2).reason == "model_unavailable"
                        assert len(planner.inputs) == 1
                assert len(planner.inputs) == 10
                t = 900
                line = "こうしてゆっくり話せるのも、なんだかいいね。"
                planner.choice = InitiativeChoice(action="show", intent="continue_topic", index=None, spoken_line=line)
                request = _begin(policy, opts=options, now=t)
                assert policy.poll(request, store, now=t).action == "pending"
                await asyncio.sleep(0)
                offered = policy.poll(request, store, now=t + 1)
                assert offered.display_offer is not None and offered.verify_display
                display = request.model_copy(update={"offer": offered.display_offer})
                assert policy.present(display, store, now=t + 2).preview == line
                receipt = policy.observe(
                    ProactiveObserved(**display.model_dump(), modality="display"), store, now=t + 3,
                )
                assert receipt and receipt.event and receipt.event.text == line

                t = 990  # The budget is ready again but actual presentations remain spaced.
                denied = policy.decide(options, QUESTION, "general", (), turns=2, session_id=SESSION,
                                       reply="そうだね。", has_image=False, now=t)
                assert denied.reason == "cooldown" and len(planner.inputs) == 11
                t = 2104
                assert _begin(policy, opts=options, now=t).offer
            finally:
                await policy.aclose()

    asyncio.run(run())


def test_daily_capacity_rolls_over_at_utc_midnight_without_resetting_start_gap(tmp_path: Path):
    now = datetime(2026, 12, 4, 23, 59, 30, tzinfo=UTC)
    model = "gpt-6-luna"
    options = {"max_calls": 2, "max_usd": 4.0, "min_interval_seconds": 90, "clock": lambda: now}
    path = str(tmp_path / "daily-rollover.sqlite")
    with closing(InitiativeBudget(path, model, **options)) as budget:
        assert budget.reserve(model, 100)
    with closing(InitiativeBudget(path, model, **options)) as rebooted:
        now += timedelta(seconds=31)
        assert not rebooted.reserve(model, 100)
        now += timedelta(seconds=59)
        assert rebooted.reserve(model, 100)
        now += timedelta(seconds=90)
        assert rebooted.reserve(model, 100)
        now += timedelta(seconds=90)
        assert not rebooted.reserve(model, 100)
        now += timedelta(days=1)
        assert rebooted.reserve(model, 100)


def test_usd_cap_cannot_be_bypassed_by_restart_or_concurrent_reservations(tmp_path: Path):
    now = datetime(2026, 12, 4, 12, tzinfo=UTC)
    model = "gpt-6.2-sol"
    options = {"max_calls": 64, "max_usd": .05, "min_interval_seconds": 90, "clock": lambda: now}
    path = str(tmp_path / "funds.sqlite")
    with closing(InitiativeBudget(path, model, **options)) as first, closing(
        InitiativeBudget(path, model, **options),
    ) as peer, ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(lambda budget: budget.reserve(model, 100), [first, peer] * 4)) == 1
        now += timedelta(seconds=90)
        assert not first.reserve(model, 100)
    with closing(InitiativeBudget(path, model, **options)) as rebooted:
        assert not rebooted.reserve(model, 100)
        now += timedelta(days=1)
        assert rebooted.reserve(model, 100)


@pytest.mark.parametrize(("key", "invalid"), [
    ("PROACTIVE_DAILY_CALLS", "257"),
    ("PROACTIVE_DAILY_CALLS", "2.5"),
    ("PROACTIVE_DAILY_USD", "nan"),
    ("PROACTIVE_DAILY_USD", "20.01"),
    ("PROACTIVE_MIN_INTERVAL_SECONDS", "0"),
    ("PROACTIVE_MIN_INTERVAL_SECONDS", "90.1"),
])
def test_env_validates_proactive_limits_and_defaults(monkeypatch, key, invalid):
    for name in ("PROACTIVE_DAILY_CALLS", "PROACTIVE_DAILY_USD", "PROACTIVE_MIN_INTERVAL_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    default = Settings.from_env()
    assert (default.proactive_daily_calls, default.proactive_daily_usd, default.proactive_min_interval_seconds) == (
        64, 4.0, 90,
    )
    monkeypatch.setenv(key, invalid)
    with pytest.raises(ConfigurationError, match=key):
        Settings.from_env()


@pytest.mark.parametrize("voice_eligible", [False, True])
def test_openai_adapter_sends_one_fixed_scope_strict_schema_without_secrets(voice_eligible):
    seen = []
    spoken_line = "よかったら、灯籠の次の一歩を一緒に考えようか？"

    def fake_openai(request):
        seen.append(request.url.path)
        assert request.url.host == "api.openai.com"
        assert request.headers["OpenAI-Organization"] == "org-personalFixture"
        assert request.headers["OpenAI-Project"] == "proj_yourFixture"
        body = json.loads(request.content)
        fields = body["text"]["format"]
        assert fields["strict"] and fields["schema"]["additionalProperties"] is False
        expected_fields = {"action", "intent", "index"} | ({"spoken_line"} if voice_eligible else set())
        assert set(fields["schema"]["required"]) == set(fields["schema"]["properties"]) == expected_fields
        assert body["store"] is False and body["max_output_tokens"] == (256 if voice_eligible else 96)
        assert "tools" not in body and "previous_response_id" not in body
        requester = json.loads(body["input"])
        assert requester["delivery"] == {"surface": "desktop", "display": True, "voice": voice_eligible}
        assert requester["evidence"] == [{"index": 0, "facet": "project", "topic": "灯籠", "content": "色を決める。"}]
        choice = (
            {"action": "speak", "intent": "plan_next_step", "index": 0, "spoken_line": spoken_line}
            if voice_eligible else {"action": "wait", "intent": None, "index": None}
        )
        return httpx2.Response(200, json={
            "id": "resp_synthetic", "object": "response", "model": "gpt-6-luna",
            "created_at": 0, "status": "completed",
            "output": [{
                "id": "msg_synthetic", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "annotations": [],
                             "text": json.dumps(choice, ensure_ascii=False)}],
            }],
            "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        })

    async def run():
        adapter = OpenAIProactivePlanner(Settings(
            provider="openai", openai_api_key="fixture", openai_organization_id="org-personalFixture",
            openai_project_id="proj_yourFixture",
        ), "gpt-6-luna", transport=httpx2.MockTransport(fake_openai))
        try:
            context = InitiativeInput(
                "casual", "見ていた灯籠", QUESTION, "あとでいいよ。",
                (InitiativeSource("project", "灯籠", "色を決める。"),),
                surface="desktop", allow_display=True, allow_voice=voice_eligible,
            )
            result = await adapter.choose(context, "synthetic-round")
            assert result.choice and result.choice.action == ("speak" if voice_eligible else "wait")
            if voice_eligible:
                assert result.choice.spoken_line == spoken_line
            assert result.usage and result.usage.input_tokens == 100 and result.usage.calls == 1
            denied = await adapter.choose(
                replace(context, committed_reply="Bearer " + "exampleonly" * 3), "synthetic-sensitive",
            )
            assert denied.choice is None and denied.usage is None
        finally:
            await adapter.aclose()

    asyncio.run(run())
    assert seen == ["/v1/responses"]


@pytest.mark.parametrize("question", [
    "別の模型はどうしたい？", "灯籠模型氏に何を送りますか？", "灯籠模型はできた。別の話は？",
    "灯籠模型はhttps://outside.invalidで見る？", "灯籠模型の住所を教えてください？",
    "灯籠模型の部品を必ず入力して？", "灯籠模型は\u202e声に出して？",
    "灯籠模型は" + "どんな" * 35 + "？",
])
def test_passive_question_is_exactly_anchored_and_never_directive_or_private(question):
    assert grounded_preview(question, "灯籠模型") is None
    assert grounded_preview("よかったら、「灯籠模型」の次はどこから始めようか？", "灯籠模型")


@pytest.mark.parametrize("line", [
    "布模型の次の一歩を一緒に考えようか？", "灯籠模型の照明はもう完成したよね？",
    "灯籠模型の次の一歩は連絡先を教えてください？", "灯籠模型の次の一歩を一緒に考えようか？もう完成だよ。",
    "灯籠模型の次の一歩は午後九時に考えようか？", None,
])
def test_unverified_generated_line_downgrades_to_visual_only(line):
    async def run():
        store, item, planner, _, policy = _fixture(spoken_line=line)
        request = _begin(policy, item)
        assert policy.poll(request, store).action == "pending"
        await asyncio.wait_for(planner.entered.wait(), 1)
        result = policy.poll(request, store)
        assert result.action == "suggest" and result.presentation == "visible" and result.speech_offer is None
        await policy.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(("line", "topic", "intent"), [
    ("よかったら、星図の続きを一緒に話してみない？", "星図", "continue_topic"),
    ("青磁の進み具合、どんな感じかな？", "青磁", "check_in"),
    ("よければ、「庭の地図」のこれからを一緒に考えてみませんか？", "庭の地図", "plan_next_step"),
])
def test_real_spoken_text_is_returned_unchanged_for_distinct_topics(line, topic, intent):
    assert grounded_spoken_line(line, topic, intent) == line
    assert grounded_spoken_line(line, topic, "check_in" if intent != "check_in" else "continue_topic") is None


def test_real_routes_confirm_opt_in_after_turn_and_invalidate_after_another_client_turn():
    async def run():
        store, _, planner, budget, policy = _fixture()
        app = create_app(
            Settings(memory_db_path=":memory:"), persistent_memory_store=store, injected_proactive_policy=policy,
        )
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            health = await client.get("/api/health")
            assert health.json()["proactive_model_configured"] is True
            first = await client.post("/api/dialogue", json={
                "session_id": SESSION, "message": "灯籠模型の照明を考えたい。",
            })
            assert first.status_code == 200
            turn = await client.post("/api/dialogue", json={
                "session_id": SESSION, "message": QUESTION, "proactive": OPTIONS.model_dump(mode="json"),
            })
            pending = turn.json()["proactive"]
            assert pending["action"] == "pending" and planner.inputs == [] and budget.reserved == []
            body = {"offer": pending["plan_offer"], "session_id": SESSION, "options": OPTIONS.model_dump(mode="json")}
            dispatch = await client.post("/api/proactive/offer", json=body)
            assert dispatch.json()["action"] == "pending"
            await asyncio.wait_for(planner.entered.wait(), 1)
            offered = (await client.post("/api/proactive/offer", json=body)).json()
            assert offered["action"] == "suggest"
            body["offer"] = offered["speech_offer"]
            claim = await client.post("/api/proactive/claim", json=body)
            assert claim.json()["delivery_token"] == body["offer"]
            assert claim.json()["text"] == GENERATED_LINE
            new_turn = await client.post("/api/dialogue", json={
                "session_id": OTHER, "message": "こちらは別の会話。こんにちは。",
            })
            assert new_turn.status_code == 200
            assert (await client.post("/api/proactive/delivery", json=body)).status_code == 409

    asyncio.run(run())


@pytest.mark.parametrize("stream", [False, True])
def test_unavailable_visual_does_not_dispatch_a_remembered_topic(stream):
    async def run():
        store, item, planner, budget, policy = _fixture()
        app = create_app(
            Settings(memory_db_path=":memory:"), persistent_memory_store=store, injected_proactive_policy=policy,
        )
        endpoint = "/api/dialogue/stream" if stream else "/api/dialogue"
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            async def turn(message, **fields):
                result = await client.post(endpoint, json={"session_id": SESSION, "message": message, **fields})
                assert result.is_success
                if not stream:
                    return result.json()
                return json.loads(result.text.strip().splitlines()[-1])["response"]

            await turn("灯籠模型の照明を考えたい。")
            options = OPTIONS.model_dump(mode="json")
            unavailable = await turn(QUESTION, proactive=options, unavailable_visual_reference=True)
            assert item.id in {ref["id"] for ref in unavailable["ai_context"]["memory_refs"]}
            assert unavailable["proactive"]["action"] == "wait"
            assert unavailable["proactive"]["reason"] == "quiet"
            assert unavailable["proactive"].get("plan_offer") is None
            assert unavailable["proactive"].get("speech_offer") is None
            assert not (budget.reserved or planner.inputs)

            text_only = await turn(QUESTION, proactive=options)
            assert text_only["proactive"]["action"] == "pending"
            assert text_only["proactive"]["plan_offer"]

    asyncio.run(run())


def test_desktop_only_issues_model_call_after_owned_poll_and_cancels_it_for_other_client(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("app.core_speech_lease.monotonic", lambda: clock[0])

    async def run():
        store, _, planner, budget, policy = _fixture(blocked=True)
        app = create_app(
            Settings(memory_db_path=":memory:"), persistent_memory_store=store, injected_proactive_policy=policy,
            core_credentials=CoreCredentials("w" * 40, "d" * 40),
        )
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)), base_url="http://127.0.0.1",
        ) as client:
            desk = {"Authorization": "Bearer " + "d" * 40}
            info = (await client.get("/api/core/status", headers=desk)).json()
            pin = {"X-Adaptive-Expected-Instance": info["instance"]}
            desk.update(pin, **{"X-Adaptive-Expected-Provider": "mock",
                                "X-Adaptive-Desktop-Proactive": DESKTOP_PROACTIVE_CAPABILITY})
            web = {**pin, "Authorization": "Bearer " + "w" * 40}
            session = "desk-" + "f" * 32
            options = OPTIONS.model_dump(mode="json")

            async def turn(message, *, proactive=None):
                return await client.post("/api/dialogue", headers=desk, json={
                    "session_id": session, "message": message, **({"proactive": proactive} if proactive else {}),
                })

            assert (await turn("灯籠模型の照明を考えたい。")).is_success
            first = (await turn(QUESTION, proactive=options)).json()["proactive"]
            assert first["action"] == "pending" and first["plan_offer"] and not budget.reserved
            assert (await client.post(CORE_SPEECH_ACTIVITY_PATH, headers=web)).status_code == 204
            body = {"offer": first["plan_offer"], "session_id": session, "options": options}
            assert (await client.post("/api/proactive/offer", headers=desk, json=body)).json()["action"] == "wait"
            assert not (budget.reserved or planner.inputs)

            clock[0] += 6
            second = (await turn(QUESTION, proactive=options)).json()["proactive"]
            assert second["action"] == "pending" and not budget.reserved
            assert (await client.post(CORE_SPEECH_ACTIVITY_PATH, headers=desk)).status_code == 204
            body["offer"] = second["plan_offer"]
            request = await client.post("/api/proactive/offer", headers=desk, json=body)
            assert request.json()["action"] == "pending"
            await asyncio.wait_for(planner.entered.wait(), 2)
            assert len(budget.reserved) == len(planner.inputs) == 1
            assert (await client.post(CORE_SPEECH_ACTIVITY_PATH, headers=web)).status_code == 204
            await asyncio.wait_for(planner.cancelled.wait(), 2)
            assert (await client.post("/api/proactive/offer", headers=desk, json=body)).json()["action"] == "wait"
            assert len(budget.reserved) == len(planner.inputs) == 1

    asyncio.run(run())
