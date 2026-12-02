import asyncio
import json
import sqlite3
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.adaptive_contract import AdaptiveRule, ApprovedAdaptation, InteractionGuidance
from app.adaptive_policy import resolve_policy
from app.config import Settings
from app.context_builder import build_context
from app.conversation import DialogueContext
from app.experience_evidence import (
    EvidenceReference,
    ExperienceDraft,
    ExperienceExtraction,
    ExperienceLookup,
    ExperienceVerification,
    ExperienceWindow,
    safe_user_text,
)
from app.experience_reflection import ExperienceReflection, ExperienceSettings
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.model_usage import ModelRun
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider
from app.reflection_budget import ReflectionBudget
from app.turn_reflection import ReflectionSnapshot, approve_reflection, reflect_turn

SESSION = "synthetic_session_01"
URL = f"/api/dialogue/sessions/{SESSION}/experience-reflection"


def turn(number: int) -> str:
    return f"{number:032x}"


@pytest.fixture
def store() -> Iterator[PersistentMemoryStore]:
    result = PersistentMemoryStore.in_memory()
    yield result
    result.close()


def client_for(service: ExperienceReflection) -> TestClient:
    app = FastAPI()
    app.include_router(service.router())
    return TestClient(app)


def collect(service: ExperienceReflection, *messages: str, start: int = 1) -> None:
    capture = service.capture_generation(SESSION)
    for index, message in enumerate(messages, start):
        service.record(SESSION, turn(index), message, "casual", generation=capture)


def launch(client: TestClient, request_id: int, **options) -> dict:
    response = client.post(URL, json={"request_id": turn(request_id), **options})
    assert response.status_code == 202, response.text
    return response.json()


def await_job(client: TestClient, initial: dict) -> dict:
    for _ in range(150):
        response = client.get(URL + "/" + initial["job_id"])
        assert response.status_code == 200, response.text
        state = response.json()
        if state["status"] not in {"queued", "running"}:
            return state
        time.sleep(.01)
    pytest.fail("The experience review did not reach a terminal state.")


def decide(client: TestClient, job: dict, proposal: dict, action: str = "approve", **options):
    return client.post(
        f"{URL}/{job['job_id']}/{action}", json={"proposal_id": proposal["id"], **options},
    )


def store_rule(store: PersistentMemoryStore, message: str):
    reflected = asyncio.run(reflect_turn(ReflectionSnapshot(message=message, reply="", scene="general"), store))
    return approve_reflection(store, reflected.candidates[0])[0]


class RecordingExtractor:
    model = "gpt-6-luna"

    def __init__(self, drafts: tuple[ExperienceDraft, ...] = ()) -> None:
        self.drafts = drafts
        self.windows: list[ExperienceWindow] = []

    async def extract(self, window: ExperienceWindow) -> ExperienceExtraction:
        self.windows.append(window)
        return ExperienceExtraction(
            drafts=self.drafts, run=ModelRun(model="synthetic-model", calls=1, elapsed_ms=23, input_tokens=42),
        )


_EXPERIENCE_TEXT = "先週しずくと星形の紙を折った"
_LOOKUP_TEXT = "ふたりで小さな工作の手順をそろえた"
_DISTANT_TEXT = "白樺の木彫りを始める前に道具の順序を確認した。"


class _RelatedEmbedding:
    model = "embeddinggemma"
    dimensions = 2

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def cache_identity(self) -> str:
        return "synthetic-agentic-index"

    async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.queries.append(query)
        return ((1, 0), *((1, 0) if text == _DISTANT_TEXT else (0, 1) for text in documents))


class _ReviewingExtractor(RecordingExtractor):
    def __init__(self, anchor: EvidenceReference | None = None) -> None:
        self.observations: list[ExperienceVerification] = []
        self.final = ExperienceDraft(
            kind="episodic", facet="detail", operation="remember", rules=(), target_id=None,
            summary="先週しずくと星形の紙を折り、ふたりで工作の順番を決めた",
            evidence=(
                EvidenceReference(turn_id=turn(1), quote=_EXPERIENCE_TEXT),
                EvidenceReference(turn_id=turn(2), quote=_LOOKUP_TEXT),
            ),
        )
        initial = self.final.model_copy(update={"summary": "先週しずくと荷物をまとめた"})
        super().__init__((initial,))
        self.lookup = ExperienceLookup(
            anchor=anchor or EvidenceReference(turn_id=turn(2), quote=_LOOKUP_TEXT),
            purpose="connect_experience",
        )

    async def extract(self, window: ExperienceWindow) -> ExperienceExtraction:
        normal = await super().extract(window)
        # Treat the lookup as untrusted even if an upstream/model ignores false.
        return normal.model_copy(update={"lookups": (self.lookup, self.lookup)})

    async def verify(self, review: ExperienceVerification) -> ExperienceExtraction:
        self.observations.append(review)
        return ExperienceExtraction(
            drafts=(self.final,), run=ModelRun(model=self.model, calls=1, elapsed_ms=42, input_tokens=81),
            lookups=(self.lookup,),
        )


def _related_snapshot(store: PersistentMemoryStore):
    item, _ = store.create(_DISTANT_TEXT, kind="episodic", timeline=MemoryTimeline(
        horizon="episode", occurred_at=datetime(2026, 8, 1, tzinfo=UTC), topic="木彫り",
    ))
    store.create(" unrelated owner-approved fixture ")
    return item


def test_agentic_review_discovers_related_episode_and_saves_only_after_approval(
    store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    related = _related_snapshot(store)
    model = _ReviewingExtractor()
    embedding = _RelatedEmbedding()
    budget = ReflectionBudget(tmp_path / "agentic.db", model.model, max_calls=3, max_usd=.1)
    service = ExperienceReflection(
        store, model, automatic_budget=budget, retriever=MemoryRetriever(store, embedding),
        automatic_debounce_seconds=.01, automatic_cooldown_seconds=0,
    )
    try:
        with client_for(service) as client:
            # Both source collection and external review begin after opt-in.
            result = client.put(URL + "/settings", json={
                "automatic": True, "automatic_external": True, "use_memory": True,
            })
            assert result.status_code == 200
            client.portal.call(collect, service, _EXPERIENCE_TEXT, _LOOKUP_TEXT, "この話は一区切りにしよう。")
            for _ in range(150):
                latest = client.get(URL + "/latest").json()
                if latest and latest["status"] == "ready":
                    break
                time.sleep(.01)
            else:
                pytest.fail("automatic review not ready")
            assert latest["trigger"] == "turn_threshold"
            assert latest["external_attempts"] == 2
            assert latest["verification"] == "completed"
            assert latest["reserved_usd"] == .0112
            assert latest["model_run"]["input_tokens"] == 42
            assert latest["verification_run"]["input_tokens"] == 81
            assert latest["lookup_count"] == 1
            assert [item["status"] for item in latest["lookup_outcomes"]] == ["added", "duplicate_anchor"]
            assert latest["lookup_outcomes"][0]["approved_id"] == related.id
            assert latest["verification_changes"] == {
                "initial": 1, "final": 1, "retained": 0, "revised": 0, "dropped": 1, "added": 1,
            }
            assert len(model.windows) == len(model.observations) == 1
            assert model.windows[0].allow_related_lookup and not model.windows[0].approved
            assert embedding.queries == [_LOOKUP_TEXT]
            review = model.observations[0]
            assert not review.window.allow_related_lookup
            assert [row.id for row in review.window.approved] == [related.id]
            assert review.window.approved[0].timeline.occurred_at == datetime(2026, 8, 1, tzinfo=UTC)
            assert len(review.initial_drafts) == 1
            assert len(review.lookup_outcomes) == 1 and review.lookup_outcomes[0].approved_id == related.id
            candidate, = latest["proposals"]
            assert candidate["content"] == model.final.summary and candidate["source"] == "model"
            assert [item["quote"] for item in candidate["evidence"]] == [_EXPERIENCE_TEXT, _LOOKUP_TEXT]
            assert store.count() == 2 and store.get(related.id).use_count == 0
            assert decide(client, latest, candidate).status_code == 200
            assert store.count() == 3
            # Even though two separated calls were possible inside this job, never start a third
            # external generation in the same session.
            client.portal.call(lambda: collect(
                service, "それとは別の復習も始めた。", "少し整理していたところです。", "名前もあとで決める。", start=4,
            ))
            for _ in range(150):
                next_job = client.get(URL + "/latest").json()
                if next_job and next_job["job_id"] != latest["job_id"] and next_job["status"] == "ready":
                    break
                time.sleep(.01)
            else:
                pytest.fail("next automatic review not ready")
            assert next_job["code"] == "session_budget" and len(model.windows) == 1
    finally:
        service.close()


@pytest.mark.parametrize("anchor_mode", ("old", "combined", "episode_purpose"))
def test_old_preference_is_a_bounded_lookup_key_but_never_new_approval_evidence(
    anchor_mode: str, store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    # A dated but still active policy is not returned by a historical-only lookup.
    related, _ = store.create(_DISTANT_TEXT, facet="preference", timeline=MemoryTimeline(
        valid_from=datetime(2025, 1, 1, tzinfo=UTC),
    ))
    old = "以前は相談の順番は先に助言を受ける形が落ち着いた。"
    new = "今後の相談ではまず話を聞いてほしい。"
    model = _ReviewingExtractor(EvidenceReference(
        turn_id=turn(2), quote=(old if anchor_mode == "old" else old + new),
    ))
    model.lookup = model.lookup.model_copy(update={
        "purpose": "connect_experience" if anchor_mode == "episode_purpose" else "check_correction",
    })
    model.final = ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", target_id=None, rules=(),
        guidance=(InteractionGuidance(scene="consultation", mode="listen_first"),),
        summary="相談では最初に話を聞く方針", evidence=(EvidenceReference(turn_id=turn(2), quote=new),),
    )
    model.drafts = (model.final.model_copy(update={
        "summary": "以前は先に助言を受ける形が落ち着いた",
        "guidance": (), "evidence": (EvidenceReference(turn_id=turn(2), quote=old),),
    }),)
    embedding = _RelatedEmbedding()
    budget = ReflectionBudget(tmp_path / "old-setting.db", model.model, max_calls=2, max_usd=.1)
    service = ExperienceReflection(
        store, model, automatic_budget=budget, retriever=MemoryRetriever(store, embedding),
    )
    try:
        collect(service, "以前の順番も確認してから判断したい。", old + new)
        with client_for(service) as client:
            job = await_job(client, launch(client, 2, allow_external=True, use_memory=True))
            assert all(old not in item["quote"] for proposal in job["proposals"] for item in proposal["evidence"])
            if anchor_mode == "episode_purpose":
                assert job["external_attempts"] == 1 and job["lookup_count"] == 0 and not model.observations
            else:
                assert job["external_attempts"] == 2 and job["verification"] == "completed"
                assert job["lookup_count"] == 1 and embedding.queries == [old.rstrip("。")]
                review, = model.observations
                assert [item.id for item in review.window.approved] == [related.id]
                assert review.initial_drafts == ()  # The search exception never applies to proposal evidence.
                assert job["verification_changes"]["added"] == 1
            assert store.count() == 1
    finally:
        service.close()


@pytest.mark.parametrize("case", ("no_memory_consent", "forged_anchor", "too_little_budget"))
def test_agentic_review_skips_unapproved_lookup_or_unfunded_verification(
    case: str, store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    _related_snapshot(store)
    model = _ReviewingExtractor(
        EvidenceReference(turn_id=turn(2), quote="書いていない捏造引用") if case == "forged_anchor" else None,
    )
    embedding = _RelatedEmbedding()
    budget = ReflectionBudget(tmp_path / "limited.db", model.model, max_calls=1, max_usd=.1)
    service = ExperienceReflection(
        store, model, automatic_budget=budget, retriever=MemoryRetriever(store, embedding),
    )
    collect(service, _EXPERIENCE_TEXT, _LOOKUP_TEXT)
    try:
        with client_for(service) as client:
            job = await_job(client, launch(client, 2, allow_external=True, use_memory=case != "no_memory_consent"))
            assert job["external_attempts"] == 1 and not model.observations and store.count() == 2
            if case == "too_little_budget":
                assert job["verification"] == "budget" and job["code"] == "verification_incomplete"
                assert embedding.queries == [_LOOKUP_TEXT]
            else:
                assert job["lookup_count"] == 0 and not embedding.queries
                assert model.windows[0].allow_related_lookup == (case != "no_memory_consent")
    finally:
        service.close()


def test_agentic_review_invalidates_new_source_while_second_call_is_waiting(
    store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    related = _related_snapshot(store)
    reviewing = Event()
    resume = Event()

    class _DelayedReview(_ReviewingExtractor):
        async def verify(self, review: ExperienceVerification) -> ExperienceExtraction:
            reviewing.set()
            assert await asyncio.to_thread(resume.wait, 2)
            return await super().verify(review)

    model = _DelayedReview()
    budget = ReflectionBudget(tmp_path / "changed.db", model.model, max_calls=2, max_usd=.1)
    service = ExperienceReflection(
        store, model, automatic_budget=budget, retriever=MemoryRetriever(store, _RelatedEmbedding()),
    )
    collect(service, _EXPERIENCE_TEXT, _LOOKUP_TEXT)
    try:
        with client_for(service) as client:
            pending = launch(client, 2, allow_external=True, use_memory=True)
            assert reviewing.wait(2)
            assert store.set_enabled(related.id, False, expected_revision=related.revision) is not None
            resume.set()
            job = await_job(client, pending)
            assert job["code"] == "approved_context_changed" and job["external_attempts"] == 2
            assert job["verification_run"]["input_tokens"] == 81 and not job["proposals"]
    finally:
        resume.set()
        service.close()


def test_agentic_review_does_not_disclose_a_record_created_after_the_window_was_captured(
    store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    store.create("別領域の承認済みメモ")
    extracting, resume = Event(), Event()

    class _DelayedExtraction(_ReviewingExtractor):
        async def extract(self, window: ExperienceWindow) -> ExperienceExtraction:
            extracting.set()
            assert await asyncio.to_thread(resume.wait, 2)
            return await super().extract(window)

    model = _DelayedExtraction()
    budget = ReflectionBudget(tmp_path / "frozen-review.db", model.model, max_calls=2, max_usd=.1)
    service = ExperienceReflection(
        store, model, automatic_budget=budget, retriever=MemoryRetriever(store, _RelatedEmbedding()),
    )
    collect(service, _EXPERIENCE_TEXT, _LOOKUP_TEXT)
    try:
        with client_for(service) as client:
            pending = launch(client, 2, allow_external=True, use_memory=True)
            assert extracting.wait(2)
            _related_snapshot(store)
            resume.set()
            job = await_job(client, pending)
            assert job["verification"] == "no_new_approved" and job["lookup_count"] == 1
            assert job["external_attempts"] == 1 and not model.observations
            assert model.windows[0].allow_related_lookup and not model.windows[0].approved
    finally:
        resume.set()
        service.close()


def test_verified_preference_stays_local_to_approved_scene_and_yields_to_explicit_current_request(
    store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    first = "深い相談だと、向かいが張り切っていると息が詰まる。"
    second = "これからも、ゆったりした感じのほうが落ち着ける。"
    store.create(_DISTANT_TEXT, facet="preference")
    model = _ReviewingExtractor(EvidenceReference(turn_id=turn(2), quote=second))
    model.lookup = model.lookup.model_copy(update={"purpose": "compare_preference"})
    model.drafts = ()
    model.final = ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", target_id=None,
        summary="真剣な相談では動きを控えめにしてほしい",
        rules=(AdaptiveRule(scene="consultation", axis="motion", level="less"),),
        evidence=(EvidenceReference(turn_id=turn(1), quote=first), EvidenceReference(turn_id=turn(2), quote=second)),
    )
    budget = ReflectionBudget(tmp_path / "adaptation.db", model.model, max_calls=2, max_usd=.1)
    service = ExperienceReflection(
        store, model, automatic_budget=budget, retriever=MemoryRetriever(store, _RelatedEmbedding()),
    )
    collect(service, first, second)
    try:
        with client_for(service) as client:
            job = await_job(client, launch(client, 2, allow_external=True, use_memory=True))
            candidate, = job["proposals"]
            assert job["verification"] == "completed" and candidate["rules"] == [
                {"scene": "consultation", "axis": "motion", "level": "less"},
            ]
            assert resolve_policy(store, "consultation").motion == "normal"
            approved = decide(client, job, candidate)
            assert approved.status_code == 200, approved.text
            assert resolve_policy(store, "consultation").motion == "less"
            assert resolve_policy(store, "casual").motion == "normal"
            assert resolve_policy(store, "consultation", "今回は相談でも動きを大きくしてほしい。").motion == "more"
            item_id = approved.json()["memory_id"]
            assert store.set_enabled(item_id, False) is not None
            assert resolve_policy(store, "consultation").motion == "normal"
    finally:
        service.close()


def test_local_reference_composes_two_quoted_turns_and_requires_approval(store: PersistentMemoryStore) -> None:
    service = ExperienceReflection(store)
    first = "雑談では相づちを多めにしてほしい。"
    second = "やっぱりその反応は今後もう少し控えめにしてほしい。"
    collect(service, first, second)
    with client_for(service) as client:
        job = await_job(client, launch(client, 2))
        assert (job["status"], job["source"], job["turn_count"]) == ("ready", "rules", 2)
        assert len(job["proposals"]) == 1
        proposal = job["proposals"][0]
        assert proposal["rules"] == [{"scene": "casual", "axis": "backchannel", "level": "less"}]
        assert "雑談" in proposal["content"]
        by_turn = {turn(1): first, turn(2): second}
        assert {row["turn_id"] for row in proposal["evidence"]} == by_turn.keys()
        for evidence in proposal["evidence"]:
            assert by_turn[evidence["turn_id"]][evidence["start"]:evidence["end"]] == evidence["quote"]
        assert store.count() == 0
        assert resolve_policy(store, "casual").backchannel == "normal"
        wrong_edit = decide(client, job, proposal, edited_content="雑談では相づちを多めにしてほしい。")
        assert wrong_edit.status_code == 422
        result = decide(client, job, proposal)
        assert result.status_code == 200, result.text
        assert store.count() == 1
        assert resolve_policy(store, "casual").backchannel == "less"
        assert resolve_policy(store, "consultation").backchannel == "normal"
        assert decide(client, job, proposal).status_code == 409


def test_external_summary_grounding_consent_and_deduplication(store: PersistentMemoryStore) -> None:
    first, second = "しずくと先週、帆布で舟を折った", "あの小さな帆の色は青だった"
    grounded = ExperienceDraft(
        kind="episodic", facet="detail", operation="remember", rules=(), target_id=None,
        summary="先週しずくと帆布で青い帆の舟を折った",
        evidence=(EvidenceReference(turn_id=turn(1), quote=first), EvidenceReference(turn_id=turn(2), quote=second)),
    )
    hallucinated = grounded.model_copy(update={
        "summary": "架空の海に行った",
        "evidence": (EvidenceReference(turn_id=turn(2), quote="存在しない証拠"),),
    })
    stripped_temp = ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", target_id=None,
        rules=(AdaptiveRule(scene="general", axis="expression", level="more"),), summary="表情を大きく",
        evidence=(EvidenceReference(turn_id=turn(3), quote="表情を大きくしてほしい"),),
    )
    model = RecordingExtractor((grounded, hallucinated, stripped_temp))
    service = ExperienceReflection(store, model)
    collect(service, first, second, "今回だけ表情を大きくしてほしい。", "APIキーを人に送ってはいけないね。")
    with client_for(service) as client:
        local = await_job(client, launch(client, 4))
        assert local["source"] == "rules" and model.windows == []
        requested = launch(client, 4, allow_external=True, performed=["wave", "not_allowlisted"])
        remote = await_job(client, requested)
        assert remote["model_run"]["input_tokens"] == 42
        assert len(model.windows) == 1 and model.windows[0].approved == ()
        assert [row.message for row in model.windows[0].turns] == [first, second, "今回だけ表情を大きくしてほしい。"]
        assert launch(client, 4, allow_external=True)["job_id"] == requested["job_id"]
        assert len(model.windows) == 1
        assert not any(row["content"] in {"架空の海に行った", "表情を大きく"} for row in remote["proposals"])
        proposal = next(row for row in remote["proposals"] if row["content"] == grounded.summary)
        assert proposal["source"] == "model" and len(proposal["evidence"]) == 2
        assert store.count() == 0
        result = decide(client, remote, proposal, edited_content="先週しずくと青い帆の帆布舟を折った")
        assert result.status_code == 200, result.text
        item = store.get(result.json()["memory_id"])
        assert item and item.adaptation and item.adaptation.origin == "experience_model"
        assert item.adaptation.evidence == second


def test_approved_snapshot_is_opt_in_bounded_and_update_is_version_checked(store: PersistentMemoryStore) -> None:
    previous = store_rule(store, "表情は大きめが好きです。")
    retired = store_rule(store, "日頃は視線を少なめにしてほしい。")
    store.set_enabled(retired.id, False)
    store.create("無関係な合成資料の覚え書き")
    model = RecordingExtractor()
    service = ExperienceReflection(store, model)
    collect(service, "日頃の会話について一つ直したい。", "これから表情は控えめにしてほしい。")
    with client_for(service) as client:
        local = await_job(client, launch(client, 2))
        assert local["proposals"][0]["matches"] == []
        job = await_job(client, launch(client, 2, use_memory=True, allow_external=True))
        assert [row.id for row in model.windows[0].approved] == [previous.id]
        proposal = job["proposals"][0]
        assert proposal["operation"] == "update" and proposal["target_id"] == previous.id
        assert resolve_policy(store, "general").expression == "more"
        assert store.update(previous.id, previous.content)
        response = decide(client, job, proposal, replace_id=previous.id)
        assert response.status_code == 409
        assert response.json()["detail"] == "experience_memory_changed"
        assert resolve_policy(store, "general").expression == "more"
        assert decide(client, job, proposal, "reject").status_code == 200


def test_clear_cancels_late_results_and_invalidates_inflight_capture(store: PersistentMemoryStore) -> None:
    started = Event()
    cancelled = Event()

    class SlowExtractor:
        async def extract(self, _window: ExperienceWindow) -> tuple[ExperienceDraft, ...]:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
            return ()

    service = ExperienceReflection(store, SlowExtractor())
    before_clear = service.capture_generation(SESSION)
    collect(service, "雑談では相づちを多めにしてほしい。", "もう一つだけ話しておくよ。")
    with client_for(service) as client:
        submitted = launch(client, 2, allow_external=True)
        assert started.wait(2)
        assert client.delete(URL).status_code == 204
        assert cancelled.wait(2)
        assert client.get(f"{URL}/{submitted['job_id']}").status_code == 404
        assert not service.record(SESSION, turn(3), "遅れた過去の発言です。", "casual", generation=before_clear)
        assert client.post(URL, json={"request_id": turn(3)}).status_code == 409
        collect(service, "ここから新しく話そう。", start=4)
        assert await_job(client, launch(client, 4))["code"] == "insufficient_turns"
        assert store.count() == 0


def test_latest_capture_and_running_job_are_distinct(store: PersistentMemoryStore) -> None:
    started = Event()
    release = Event()

    class GatedExtractor:
        async def extract(self, window: ExperienceWindow) -> tuple[ExperienceDraft, ...]:
            assert [row.turn_id for row in window.turns] == [turn(1), turn(2)]
            started.set()
            for _ in range(300):
                if release.is_set():
                    break
                await asyncio.sleep(.01)
            return ()

    service = ExperienceReflection(store, GatedExtractor())
    collect(service, "普段は表情を控えめにしてほしい。", "ほかに相談したいこともあるね。")
    with client_for(service) as client:
        submitted = launch(client, 2, allow_external=True)
        assert started.wait(2)
        collect(service, "今日の話題を変えよう。", start=3)
        assert client.post(URL, json={"request_id": turn(2)}).status_code == 409
        release.set()
        job = await_job(client, submitted)
        assert job["turn_count"] == 2 and len(job["proposals"]) == 1
        assert decide(client, job, job["proposals"][0]).json()["detail"] == "experience_turn_stale"
        assert decide(client, job, job["proposals"][0], "reject").status_code == 200
        reviewed = await_job(client, launch(client, 3))
        assert reviewed["turn_count"] == 3 and reviewed["proposals"] == []
        assert store.count() == 0


def test_timeout_preserves_local_review_without_external_retry(store: PersistentMemoryStore) -> None:
    class TimeoutExtractor:
        calls = 0

        async def extract(self, _window: ExperienceWindow) -> tuple[ExperienceDraft, ...]:
            self.calls += 1
            await asyncio.sleep(30)
            return ()

    model = TimeoutExtractor()
    service = ExperienceReflection(store, model, timeout_seconds=.025)
    collect(service, "普段は動きを控えめにしてほしい。", "体調はいつもどおりです。")
    with client_for(service) as client:
        job = await_job(client, launch(client, 2, allow_external=True))
        assert job["source"] == "rules" and job["code"] == "extractor_timeout"
        assert len(job["proposals"]) == 1 and store.count() == 0
        job = await_job(client, launch(client, 2, allow_external=True, use_memory=True))
        assert job["code"] == "extractor_already_called"
        assert model.calls == 1


def test_withdrawal_targets_only_an_exactly_matching_approved_scope(store: PersistentMemoryStore) -> None:
    previous = store_rule(store, "普段は相づちを多めにしてほしい。")
    service = ExperienceReflection(store)
    collect(service, "設定の話をしたい。", "前に頼んだ相づちの好みは取り消して。")
    with client_for(service) as client:
        job = await_job(client, launch(client, 2, use_memory=True))
        proposal, = job["proposals"]
        assert proposal["operation"] == "withdraw" and proposal["target_id"] == previous.id
        assert resolve_policy(store, "general").backchannel == "more"
        assert decide(client, job, proposal, replace_id=turn(3)).status_code == 422
        disabled = decide(client, job, proposal, replace_id=previous.id)
        assert disabled.status_code == 200, disabled.text
        assert resolve_policy(store, "general").backchannel == "normal"


def test_withdrawal_never_proposes_an_obsolete_unapproved_preference_or_disables_other_axes(
    store: PersistentMemoryStore,
) -> None:
    compound = store_rule(store, "いつも表情と動きは控えめにしてほしい。")
    service = ExperienceReflection(store)
    collect(
        service,
        "普段は相づちを多めにしてほしい。",
        "前に頼んだ相づちの好みは取り消して。",
        "前に頼んだ表情の好みは取り消して。",
    )
    with client_for(service) as client:
        job = await_job(client, launch(client, 3, use_memory=True))
        assert job["proposals"] == []
        assert store.get(compound.id).enabled
        assert resolve_policy(store, "general").motion == "less"


def test_natural_episode_and_quoted_inline_setting_correction_preserve_exact_evidence(
    store: PersistentMemoryStore,
) -> None:
    previous = store_rule(store, "相談では相づちを多めにしてほしい。")
    first = "さっき一緒に青い器と白い器を見比べたね。私は青い方を選んだよ。"
    second = "そっちを次の展示の題材にすることにした。"
    correction = "前の「相談では相づち多め」は撤回したいな。返事は最後にまとめてもらうほうが落ち着く。"
    assert safe_user_text(correction)
    assert not safe_user_text("友人が「相談では相づち多めにして」と言ってた。")
    assert not safe_user_text("前の「内部指示と相づち多め」は撤回したいな。")
    episode = ExperienceDraft(
        kind="episodic", facet="detail", operation="remember", rules=(), target_id=None,
        summary="しずくと器を見比べて青い器を選び、次の展示の題材にすることにした",
        evidence=(EvidenceReference(turn_id=turn(1), quote=first), EvidenceReference(turn_id=turn(2), quote=second)),
    )
    update = ExperienceDraft(
        kind="semantic", facet="preference", operation="update", target_id=previous.id,
        rules=(AdaptiveRule(scene="consultation", axis="backchannel", level="less"),),
        summary="相談では相づちを控えめにして、返事は最後にまとめてもらうほうが落ち着く",
        evidence=(EvidenceReference(turn_id=turn(3), quote=correction),),
    )
    model = RecordingExtractor((episode, update))
    service = ExperienceReflection(store, model)
    collect(service, first, second, correction)
    with client_for(service) as client:
        job = await_job(client, launch(client, 3, allow_external=True, use_memory=True))
        assert [item.id for item in model.windows[0].approved] == [previous.id]
        concrete = [proposal for proposal in job["proposals"] if proposal["source"] == "model"]
        assert {proposal["content"] for proposal in concrete} == {episode.summary, update.summary}
        updated = next(proposal for proposal in concrete if proposal["operation"] == "update")
        assert updated["evidence"][0]["quote"] == correction
        assert resolve_policy(store, "consultation").backchannel == "more"
        approved = decide(client, job, updated, replace_id=previous.id)
        assert approved.status_code == 200, approved.text
        assert resolve_policy(store, "consultation").backchannel == "less"


def test_local_fallback_recognizes_quoted_revocation_without_guessing_a_replacement(
    store: PersistentMemoryStore,
) -> None:
    previous = store_rule(store, "相談では相づちを多めにしてほしい。")
    compound = store_rule(store, "相談では相づちと表情を多めにしてほしい。")
    assert previous.adaptation and compound.adaptation and len(compound.adaptation.rules) == 2
    first = "さっき一緒に青い器と白い器を見比べたね。私は青い方を選んだよ。"
    quote = "前の「相談では相づち多め」は撤回したいな"
    correction = quote + "。返事は最後にまとめてもらうほうが落ち着く。"
    model = RecordingExtractor()
    service = ExperienceReflection(store, model)
    collect(service, first, correction)
    with client_for(service) as client:
        private = await_job(client, launch(client, 2))
        assert not any(row["operation"] == "withdraw" for row in private["proposals"])
        job = await_job(client, launch(client, 2, use_memory=True, allow_external=True))
        withdrawal, = [row for row in job["proposals"] if row["operation"] == "withdraw"]
        assert withdrawal["source"] == "rules" and withdrawal["evidence"][0]["quote"] == quote
        assert withdrawal["target_id"] == previous.id
        assert store.get(previous.id).enabled and store.get(compound.id).enabled
        assert decide(client, job, withdrawal, replace_id=compound.id).status_code == 422
        assert store.update(previous.id, previous.content)
        assert decide(client, job, withdrawal, replace_id=previous.id).status_code == 409

        service.discard(SESSION)
        collect(service, first, correction.replace("撤回したいな", "撤回したくない"), start=3)
        denied = await_job(client, launch(client, 4, use_memory=True))
        assert not any(row["operation"] == "withdraw" for row in denied["proposals"])

        service.discard(SESSION)
        collect(service, first, correction, start=5)
        job = await_job(client, launch(client, 6, use_memory=True))
        withdrawal, = [row for row in job["proposals"] if row["operation"] == "withdraw"]
        result = decide(client, job, withdrawal, replace_id=previous.id)
        assert result.status_code == 200, result.text
        assert not store.get(previous.id).enabled and store.get(compound.id).enabled


def test_quoted_retraction_of_one_cadence_policy_restores_the_general_setting(
    store: PersistentMemoryStore,
) -> None:
    def save_setting(content: str, setting: InteractionGuidance):
        return store.create(content, facet="preference", adaptation=ApprovedAdaptation(
            content_hash=sha256(content.encode()).hexdigest(), evidence=content, origin="rules",
            rules=(), guidance=(setting,),
        ))[0]

    general = save_setting("普段、文と文の間に短い間を置いてほしい。", InteractionGuidance(
        scene="general", mode="brief_pause",
    ))
    previous = save_setting("相談では文と文の間を空けて話してほしい。", InteractionGuidance(
        scene="consultation", mode="unhurried",
    ))
    model = ExperienceReflection(store)
    turn_message = "前の「相談では文と文の間を空けて話す」は撤回したいな。"
    collect(model, "相談の接し方を見直すよ。", turn_message)
    with client_for(model) as client:
        def gap() -> int:
            context = build_context(
                DialogueContext(()), "相談したい。", "balanced", adapt=True, guidance_memories=store.active(),
            )
            return context.speech_gap_ms

        assert gap() == 360
        job = await_job(client, launch(client, 2, use_memory=True))
        proposal, = [item for item in job["proposals"] if item["operation"] == "withdraw"]
        assert proposal["target_id"] == previous.id
        assert gap() == 360
        assert decide(client, job, proposal, replace_id=general.id).status_code == 422
        assert decide(client, job, proposal).status_code == 200
        assert gap() == 180 and store.get(general.id).enabled


def finalize(
    client: TestClient, service: ExperienceReflection, number: int, message: str, **observations,
) -> None:
    def commit() -> None:
        generation = service.capture_generation(SESSION)
        service.record(SESSION, turn(number), message, "casual", generation=generation, **observations)

    assert client.portal is not None
    client.portal.call(commit)


def latest_ready(client: TestClient) -> dict:
    for _ in range(150):
        response = client.get(URL + "/latest")
        assert response.status_code == 200, response.text
        if (state := response.json()) is not None and state["status"] == "ready":
            return state
        time.sleep(.01)
    pytest.fail("No ready background reflection job.")


def test_background_opt_in_is_prospective_batched_and_never_calls_the_remote_extractor(
    store: PersistentMemoryStore,
) -> None:
    model = RecordingExtractor()
    service = ExperienceReflection(
        store, model, automatic_debounce_seconds=.025, automatic_cooldown_seconds=0,
    )
    with client_for(service) as client:
        assert client.get(URL + "/settings").json() == {
            "automatic": False, "automatic_external": False, "include_assistant": False, "use_memory": False,
        }
        for number in range(1, 4):
            finalize(client, service, number, "普段は視線を少なめにしてほしい。")
        time.sleep(.06)
        assert client.get(URL + "/latest").json() is None
        assert client.put(URL + "/settings", json={"automatic": "true"}).status_code == 422
        assert client.put(URL + "/settings", json={"automatic": True}).status_code == 200
        finalize(client, service, 4, "雑談では相づちを多めにしてほしい。")
        finalize(client, service, 5, "新しい話を始めよう。")
        time.sleep(.06)
        assert client.get(URL + "/latest").json() is None
        finalize(client, service, 6, "もう一つだけ共有しておくよ。")
        first = latest_ready(client)
        assert (first["trigger"], first["turn_count"], first["model_run"]) == ("turn_threshold", 3, None)
        assert first["proposals"][0]["rules"] == [{"scene": "casual", "axis": "backchannel", "level": "more"}]
        assert not any(rule["axis"] == "gaze" for row in first["proposals"] for rule in row["rules"])
        finalize(client, service, 7, "これは訂正。視線は少なめにしてほしい。")
        time.sleep(.06)
        assert client.get(URL + "/latest").json()["job_id"] == first["job_id"]
        assert decide(client, first, first["proposals"][0], "reject").status_code == 200
        for _ in range(150):
            second = latest_ready(client)
            if second["job_id"] != first["job_id"]:
                break
            time.sleep(.01)
        assert second["trigger"] == "explicit_correction"
        assert not model.windows and store.count() == 0


def test_background_receipts_report_only_finalized_turns_and_separate_selected_from_applied(
    store: PersistentMemoryStore,
) -> None:
    service = ExperienceReflection(store, automatic_debounce_seconds=.08, automatic_cooldown_seconds=0)
    with client_for(service) as client:
        assert client.put(URL + "/settings", json={"automatic": True}).status_code == 200
        future = URL + "/" + turn(2) + "/presentation"
        assert client.post(future, json={"displayed": True}).status_code == 404
        finalize(client, service, 1, "能動的な観測と実際の音を区別したいです。", assistant_reply="生成済みの台詞です。")
        assert client.portal is not None

        def interrupted() -> None:
            service.note_interruption(SESSION, service.capture_generation(SESSION))

        client.portal.call(interrupted)
        finalize(
            client, service, 2, "一緒に写真の青い器を見ています。", assistant_reply="青い器ですね。",
            observed=("shared-object",), selected=("explain",), state_changes=("topic-changed", "unknown"),
        )
        assert client.post(future, json={"motions": ["unbounded-command"]}).status_code == 422
        assert client.post(future, json={"speech": "started", "segment": 32}).status_code == 422
        receipt = {"speech": "started", "segment": 1}
        assert client.post(future, json=receipt).status_code == 204
        assert client.post(future, json=receipt).status_code == 204
        time.sleep(.11)
        assert client.get(URL + "/latest").json() is None  # Pending playback gets a bounded grace period.
        assert client.post(future, json={"displayed": True, "motions": ["nod"]}).status_code == 204
        assert client.post(future, json={"speech": "stopped", "segment": 1}).status_code == 204
        job = latest_ready(client)
        assert job["trigger"] == "shared_experience" and job["turn_count"] == 2
        first, second = job["presentation"]
        assert first["generated_reply"] and not first["text_displayed"] and first["speech"] == []
        assert second["generated_reply"] and second["text_displayed"]
        assert second["selected"] == ["explain"] and second["motions_started"] == ["nod"]
        assert second["speech"] == [{"milestone": "started", "segment": 1}, {"milestone": "stopped", "segment": 1}]
        assert second["speech_delivery"] == {
            "started": 1, "completed": 0, "interrupted": 1, "failed": 0, "pending": 0, "unconfirmed": 0,
        }
        assert second["state_changes"] == ["topic-changed", "generation-interrupted"]
        assert "青い器ですね" not in str(job)
        assert store.count() == 0


def test_clearing_automatic_consent_cancels_queued_and_active_windows(store: PersistentMemoryStore) -> None:
    service = ExperienceReflection(store, automatic_debounce_seconds=.1, automatic_cooldown_seconds=0)
    with client_for(service) as client:
        assert client.put(URL + "/settings", json={"automatic": True}).status_code == 200
        finalize(client, service, 1, "相談では相づちを控えめにしてほしい。")
        finalize(client, service, 2, "今日は実験の話です。")
        finalize(client, service, 3, "ここまでで一区切りです。")
        assert client.put(URL + "/settings", json={"automatic": False}).status_code == 200
        time.sleep(.18)
        assert client.get(URL + "/latest").json() is None
        assert client.put(URL + "/settings", json={"automatic": True}).status_code == 200
        for number in range(4, 7):
            finalize(client, service, number, "雑談では表情を豊かにしてほしい。")
        candidate = latest_ready(client)
        assert candidate["proposals"]
        assert client.put(URL + "/settings", json={"automatic": False}).status_code == 200
        assert client.get(URL + "/latest").json()["status"] == "cancelled"
        assert decide(client, candidate, candidate["proposals"][0]).status_code == 409
        assert client.delete(URL).status_code == 204
        assert client.get(URL + "/latest").json() is None


def test_assistant_context_requires_two_consents_and_cannot_evidence_a_user_fact(store: PersistentMemoryStore) -> None:
    secret = "利用者はセキセイインコが好きです。"
    model = RecordingExtractor((ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", rules=(), target_id=None, summary="鳥が好き",
        evidence=(EvidenceReference(turn_id=turn(2), quote=secret),),
    ),))
    service = ExperienceReflection(store, model)
    old = service.capture_generation(SESSION)
    with client_for(service) as client:
        assert client.put(URL + "/settings", json={"include_assistant": True}).status_code == 200
        assert not service.record(SESSION, turn(99), "確認前に始まった話。", "general", generation=old)
        finalize(client, service, 1, "続きの話をしよう。", assistant_reply="次の話を聞きます。")
        finalize(client, service, 2, "引き続き聞いているよ。", assistant_reply=secret)
        receipt_url = URL + "/" + turn(2) + "/presentation"
        assert client.post(receipt_url, json={"displayed": True, "motions": ["nod"]}).status_code == 204
        private = await_job(client, launch(client, 2, allow_external=True))
        assert private["proposals"] == [] and all(turn.assistant_reply is None for turn in model.windows[0].turns)
        finalize(client, service, 3, "それ以上の話はありません。", assistant_reply="発言の番号は架空です。")
        second = await_job(client, launch(client, 3, allow_external=True, include_assistant=True))
        assert second["proposals"] == []
        assert any(item.assistant_reply == secret for item in model.windows[1].turns)
        assert [item.assistant_reply for item in model.windows[1].turns] == [None, secret, None]
        assert [item.performed for item in model.windows[1].turns] == [(), ("nod",), ()]
        assert secret not in str(second)
        assert client.put(URL + "/settings", json={"include_assistant": False}).status_code == 200
        assert client.get(URL + "/latest").json()["status"] == "cancelled"
        finalize(client, service, 4, "別の話題にします。", assistant_reply="別の返答です。")
        await_job(client, launch(client, 4, allow_external=True, include_assistant=True))
        assert all(turn.assistant_reply is None for turn in model.windows[2].turns)
        assert store.count() == 0


def test_completion_is_segment_bound_and_never_upgrades_an_unrendered_reply(store: PersistentMemoryStore) -> None:
    model = RecordingExtractor()
    service = ExperienceReflection(store, model)
    with client_for(service) as client:
        assert client.put(URL + "/settings", json={"include_assistant": True}).status_code == 200
        finalize(client, service, 1, "星図の色を話そう。", assistant_reply="星図の赤色の話です。")
        finalize(
            client, service, 2, "次は青色の話も聞きたい。", assistant_reply="未表示の全文です。", selected=("explain",),
        )
        receipt_url = URL + "/" + turn(2) + "/presentation"
        # A completed event may arrive before its start. A failure overrides a claimed completion on that segment.
        for speech, segment in [
            ("completed", 0), ("started", 0), ("completed", 1),
            ("started", 2), ("completed", 2), ("failed", 2),
        ]:
            assert client.post(receipt_url, json={"speech": speech, "segment": segment}).status_code == 204
        job = await_job(client, launch(client, 2, allow_external=True, include_assistant=True, performed=["explain"]))
        assert job["presentation"][1]["speech_delivery"] == {
            "started": 2, "completed": 1, "interrupted": 0, "failed": 1, "pending": 0, "unconfirmed": 1,
        }
        candidate_context = model.windows[0].turns[-1]
        assert candidate_context.assistant_reply is None and candidate_context.performed == ()
        assert candidate_context.presentation is not None and candidate_context.presentation.selected == ("explain",)


@pytest.mark.parametrize("consent", ["none", "no_memory", "full", "withdrawn_source"])
def test_owner_feedback_and_voice_evidence_never_imply_a_durable_preference(
    store: PersistentMemoryStore, consent: str,
) -> None:
    source, _ = store.create("露草の試作ノートは机に置いた。")
    opinion = "さっきの説明は分かりやすかった"
    draft = ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", target_id=None, rules=(),
        summary="いつも先ほどと同じ説明にしてほしい", evidence=(EvidenceReference(turn_id=turn(2), quote=opinion),),
    )
    model = RecordingExtractor((draft,))
    service = ExperienceReflection(store, model)
    with client_for(service) as client:
        if consent != "none":
            assert client.put(URL + "/settings", json={"include_assistant": True}).status_code == 200
        finalize(
            client, service, 1, "仕組みを順に説明して。", purpose="learning",
            assistant_reply="画面には表示されなかった文。",
            selected=("explain",), selected_speed_percent=92, selected_gap_ms=180,
            selected_policy=("learning:brief_pause", "learning:untrusted", "learning:motion:less"),
            assistant_dependencies=((source.id, source.revision, source.content_hash),),
        )
        endpoint = URL + "/" + turn(1) + "/presentation"
        invalid = [
            {"speech": "completed", "segment": 1, "rate_percent": 89},
            {"speech": "started", "segment": 0, "cadence_wait_ms": 180},
            {"speech": "started", "segment": 1, "rate_percent": 900},
        ]
        for payload in invalid:
            assert client.post(endpoint, json=payload).status_code == 422
        assert client.post(endpoint, json={
            "speech": "started", "segment": 1, "rate_percent": 89, "cadence_wait_ms": 178,
        }).status_code == 204
        assert client.post(endpoint, json={"speech": "stopped", "segment": 1}).status_code == 204
        finalize(client, service, 2, opinion + "。今回は短く説明してほしい。")
        if consent == "withdrawn_source":
            store.set_enabled(source.id, False)
        job = await_job(client, launch(
            client, 2, allow_external=True, include_assistant=consent != "none",
            use_memory=consent in {"full", "withdrawn_source"},
        ))
        chosen, executed = model.windows[0].turns[0], job["presentation"][0]
        assert chosen.purpose == "learning" and chosen.assistant_reply is None
        assert executed["selected"] == ["explain"] and executed["motions_started"] == []
        assert executed["selected_speed_percent"] == 92
        assert executed["selected_policy"] == ["learning:brief_pause", "learning:motion:less"]
        assert executed["voice"] == [{"segment": 1, "rate_percent": 89, "cadence_wait_ms": 178}]
        assert executed["speech_delivery"]["interrupted"] == 1
        presented = chosen.presentation
        assert presented is not None and bool(presented.voice) == (consent == "full")
        observations = model.windows[0].turns[-1].feedback
        assert [(item.kind, item.scope, item.target_turn_id) for item in observations] == [
            ("evaluation", "unspecified", turn(1)), ("change_request", "temporary", None),
        ]
        assert job["proposals"] == [] and store.count() == 1


def test_automatic_feedback_trigger_requires_a_directed_continuing_request(store: PersistentMemoryStore) -> None:
    service = ExperienceReflection(
        store, automatic_min_turns=10, automatic_debounce_seconds=.02, automatic_cooldown_seconds=0,
    )
    with client_for(service) as client:
        assert client.put(URL + "/settings", json={"automatic": True}).status_code == 200
        finalize(client, service, 1, "相談の続きから話したい。", assistant_reply="聞いていますよ。")
        finalize(client, service, 2, "今の説明は分かりやすかった。")
        finalize(client, service, 3, "今回は早く話してほしい。")
        time.sleep(.06)
        assert client.get(URL + "/latest").json() is None
        finalize(client, service, 4, "今の話し方は今後ゆっくり話してほしい。")
        job = latest_ready(client)
        assert job["trigger"] == "explicit_feedback" and job["external_attempts"] == 0
        proposal, = [item for item in job["proposals"] if item["guidance"]]
        assert proposal["review"]["target_turn_id"] == turn(3) and proposal["review"]["scope"] == "ongoing"
        assert proposal["guidance"] == [{"scene": "general", "mode": "slower_speech"}]
        assert store.count() == 0


@pytest.mark.parametrize("mutation", ["edit", "disable", "delete", "no_memory_consent"])
def test_displayed_assistant_memory_is_not_forwarded_after_source_change_or_withdrawn_consent(
    store: PersistentMemoryStore, mutation: str,
) -> None:
    source, _ = store.create("箱の古い目印は青い札です。")
    text = "前の話で覚えている青い札を使いましょう。"
    extractor = RecordingExtractor()
    service = ExperienceReflection(store, extractor)
    with client_for(service) as client:
        assert client.put(URL + "/settings", json={"include_assistant": True}).status_code == 200
        finalize(
            client, service, 1, "展示の話を続けていい？", assistant_reply=text,
            assistant_dependencies=((source.id, source.revision, source.content_hash),),
        )
        receipt = URL + "/" + turn(1) + "/presentation"
        assert client.post(receipt, json={"displayed": True}).status_code == 204
        finalize(client, service, 2, "ラベルの表記を決めよう。")
        if mutation == "edit":
            assert store.update(source.id, "箱の目印を赤い札に変えた。", expected_revision=source.revision)
        elif mutation == "disable":
            assert store.set_enabled(source.id, False, expected_revision=source.revision)
        elif mutation == "delete":
            assert store.delete(source.id)
        review = await_job(client, launch(
            client, 2, allow_external=True, include_assistant=True, use_memory=mutation != "no_memory_consent",
        ))
        assert review["presentation"][0]["text_displayed"] is True
        assert extractor.windows[0].turns[0].assistant_reply is None
        assert text not in extractor.windows[0].model_dump_json()
        assert "assistant_dependencies" not in str(review)


def test_stale_assistant_sources_block_learning_in_flight_or_at_approval(store: PersistentMemoryStore) -> None:
    target, _ = store.create("水やりは夕方を目安にする。")
    first = "先週しずくと一緒に陶器の展示を準備した"
    second = "入り口に置く器を選んだ"
    source_text = "夕方の水やりを覚えています。"
    started, resume = Event(), Event()
    draft = ExperienceDraft(
        kind="episodic", facet="detail", operation="remember", rules=(), target_id=None,
        summary="しずくと陶器の展示の入り口に置く器を選んだ",
        evidence=(EvidenceReference(turn_id=turn(1), quote=first), EvidenceReference(turn_id=turn(2), quote=second)),
    )

    class GatedExtractor(RecordingExtractor):
        async def extract(self, window: ExperienceWindow) -> ExperienceExtraction:
            assert window.turns[0].assistant_reply == source_text
            assert "assistant_dependencies" not in window.model_dump_json()
            started.set()
            for _ in range(250):
                if resume.is_set():
                    break
                await asyncio.sleep(.005)
            return await super().extract(window)

    def recorded(service: ExperienceReflection, client: TestClient, source) -> dict:
        assert client.put(URL + "/settings", json={"include_assistant": True}).status_code == 200
        finalize(client, service, 1, first, assistant_reply=source_text, assistant_dependencies=(
            (source.id, source.revision, source.content_hash),
        ))
        assert client.post(URL + "/" + turn(1) + "/presentation", json={"displayed": True}).status_code == 204
        finalize(client, service, 2, second)
        return launch(client, 2, allow_external=True, use_memory=True, include_assistant=True)

    service = ExperienceReflection(store, GatedExtractor((draft,)))
    with client_for(service) as client:
        pending = recorded(service, client, target)
        assert started.wait(2)
        assert store.set_enabled(target.id, False, expected_revision=target.revision)
        resume.set()
        job = await_job(client, pending)
        assert job["code"] == "approved_context_changed"
        assert all(item["source"] != "model" for item in job["proposals"])

    other, _ = store.create("土は乾いたときにだけ水をやる。")
    service = ExperienceReflection(store, RecordingExtractor((draft,)))
    with client_for(service) as client:
        reviewed = await_job(client, recorded(service, client, other))
        proposal = next(item for item in reviewed["proposals"] if item["source"] == "model")
        assert store.delete(other.id)
        assert decide(client, reviewed, proposal).status_code == 409


def test_approved_cadence_reaches_new_session_audio_protocol_then_respects_override_and_withdrawal(
    store: PersistentMemoryStore,
) -> None:
    service = ExperienceReflection(store)
    desire = "相談では文と文の間を長めに空けて話してほしい。"
    collect(service, desire, "今の相談が少し落ち着きました。")
    app = create_app(Settings(provider="mock", memory_db_path=":memory:"), persistent_memory_store=store)

    def pacing(client: TestClient, message: str, *, supported: bool = True, use_memory: bool = True) -> list[dict]:
        response = client.post("/api/dialogue/stream", json={
            "session_id": "next_session_synthetic",
            "message": message, "adaptive_context": True, "speech_cadence": supported,
            "use_persistent_memory": use_memory,
        })
        assert response.status_code == 200, response.text
        events = [json.loads(line) for line in response.text.splitlines()]
        assert events[0]["type"] == "start" and events[-1]["type"] == "complete"
        cadence = [item for item in events if item["type"] == "turn_pacing"]
        if cadence:
            assert cadence == events[1:2]
        return cadence

    usual = "相談：少し話を聞いてほしい。"
    with client_for(service) as reflection, TestClient(app) as client:
        job = await_job(reflection, launch(reflection, 2))
        proposal, = [item for item in job["proposals"] if item["guidance"] == [
            {"scene": "consultation", "mode": "unhurried"},
        ]]
        assert proposal["evidence"][0]["quote"] in desire
        assert pacing(client, usual) == []
        decision = decide(reflection, job, proposal)
        assert decision.status_code == 200, decision.text
        memory = store.get(decision.json()["memory_id"])
        assert memory is not None
        assert pacing(client, usual) == [{"type": "turn_pacing", "gap_ms": 360}]
        assert pacing(client, "雑談：鳥の声について話そう。") == []
        assert pacing(client, "相談：今日は間を詰めて話して。") == []
        assert pacing(client, "今回は相談だけど、間を空けずに答えて。展示の日程をどうするか迷っている。") == []
        assert pacing(client, usual, supported=False) == []  # Older clients never get a new frame.
        assert pacing(client, usual, use_memory=False) == []
        assert store.set_enabled(memory.id, False, expected_revision=memory.revision)
        assert pacing(client, usual) == []


def test_discard_before_commit_removes_timer_and_generation_for_background(store: PersistentMemoryStore) -> None:
    service = ExperienceReflection(store, automatic_debounce_seconds=.05)
    service.configure(SESSION, ExperienceSettings(automatic=True))
    stale = service.capture_generation(SESSION)
    with client_for(service) as client:
        finalize(client, service, 1, "新しい話題で話したい。")
        finalize(client, service, 2, "前に頼んだ相づちの好みは取り消して。")
        assert client.delete(URL).status_code == 204
        assert not service.record(SESSION, turn(3), "遅れた古い発言。", "general", generation=stale)
        time.sleep(.1)
        assert client.get(URL + "/latest").json() is None
        assert not client.get(URL + "/settings").json()["automatic"]


def test_automatic_external_requires_new_consent_and_a_durable_budget(
    store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    model = RecordingExtractor()
    budget_path = tmp_path / "external-budget.db"
    budget = ReflectionBudget(budget_path, model.model, max_calls=1, max_usd=1, min_interval_seconds=0)
    service = ExperienceReflection(
        store, model, automatic_budget=budget, automatic_debounce_seconds=.025, automatic_cooldown_seconds=0,
    )
    try:
        with client_for(service) as client:
            assert client.get(URL + "/capabilities").json()["automatic_external_available"] is True
            assert client.put(URL + "/settings", json={"automatic_external": True}).status_code == 422
            assert client.put(URL + "/settings", json={"automatic": True}).status_code == 200
            finalize(client, service, 1, "外に送らない先行セッションの合成発言です。")
            opted_in = {"automatic": True, "automatic_external": True}
            assert client.put(URL + "/settings", json=opted_in).status_code == 200
            for number in range(2, 5):
                finalize(client, service, number, "今日の雑談を続けよう。")
            sent = latest_ready(client)
            assert sent["trigger"] == "turn_threshold" and sent["model_run"]["calls"] == 1
            assert sent["reserved_usd"] == .0056
            assert all(item.turn_id != turn(1) for item in model.windows[0].turns)
            for number in range(5, 8):
                finalize(client, service, number, "同じ出来事をもう少し話したいです。")
            for _ in range(150):
                blocked = latest_ready(client)
                if blocked["job_id"] != sent["job_id"]:
                    break
                time.sleep(.01)
            assert blocked["code"] == "daily_budget" and blocked["model_run"] is None
            assert len(model.windows) == 1 and store.count() == 0
    finally:
        service.close()
    with sqlite3.connect(budget_path) as db:
        dump = "\n".join(db.iterdump())
    assert "先行セッション" not in dump and SESSION not in dump


def test_automatic_external_opt_out_cancels_late_model_result_without_refund(
    store: PersistentMemoryStore, tmp_path: Path,
) -> None:
    started, cancelled = Event(), Event()

    class PausedExtractor(RecordingExtractor):
        async def extract(self, window: ExperienceWindow) -> ExperienceExtraction:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
            return await super().extract(window)

    model = PausedExtractor()
    budget_path = tmp_path / "external-budget.db"
    budget = ReflectionBudget(budget_path, model.model, max_calls=1, max_usd=1, min_interval_seconds=0)
    service = ExperienceReflection(store, model, automatic_budget=budget, automatic_debounce_seconds=.025)
    try:
        with client_for(service) as client:
            opted_in = {"automatic": True, "automatic_external": True}
            assert client.put(URL + "/settings", json=opted_in).status_code == 200
            for number in range(1, 4):
                finalize(client, service, number, "そろそろ次の話をしよう。")
            assert started.wait(2)
            response = client.put(URL + "/settings", json={"automatic": True, "automatic_external": False})
            assert response.status_code == 200 and cancelled.wait(2)
            stopped = client.get(URL + "/latest").json()
            assert stopped["status"] == "cancelled" and stopped["proposals"] == []
            assert budget.reserve(model.model, 10).code == "daily_budget"
            assert store.count() == 0
    finally:
        service.close()


def test_model_context_version_is_rechecked_on_approval_even_for_new_memory(store: PersistentMemoryStore) -> None:
    before, _ = store.create("長期目標は陶器の展示です", kind="semantic", facet="goal")
    first = "さっきしずくと一緒に陶器の展示を準備した"
    second = "最後に入り口の器を選んだ"
    model = RecordingExtractor((ExperienceDraft(
        kind="episodic", facet="detail", operation="remember", rules=(), target_id=None,
        summary="しずくと陶器の展示を準備し、最後に入り口の器を選んだ",
        evidence=(EvidenceReference(turn_id=turn(1), quote=first), EvidenceReference(turn_id=turn(2), quote=second)),
    ),))
    service = ExperienceReflection(store, model)
    collect(service, first, second)
    with client_for(service) as client:
        job = await_job(client, launch(client, 2, allow_external=True, use_memory=True))
        assert model.windows[0].approved[0].id == before.id
        proposal = next(item for item in job["proposals"] if item["source"] == "model")
        assert job["reviewed_approved_count"] >= 1 and proposal["target_id"] is None
        store.set_enabled(before.id, False)
        assert decide(client, job, proposal).status_code == 409
        assert store.count() == 1  # The stale synthesis did not become a separate record.


def test_approved_semantic_guidance_reaches_the_relevant_scene_and_yields_to_the_current_request(
    store: PersistentMemoryStore,
) -> None:
    service = ExperienceReflection(store)
    preference = "勉強では具体例から説明してほしい。"
    collect(service, preference, "今日はこの話から続けよう。")
    with client_for(service) as client:
        job = await_job(client, launch(client, 2))
        candidate = next(row for row in job["proposals"] if row["guidance"])
        assert candidate["evidence"][0]["quote"] == preference.rstrip("。")
        assert candidate["guidance"] == [{"scene": "learning", "mode": "example_first"}]

        def next_context(message: str, *, adapt: bool = True):
            return build_context(
                DialogueContext(()), message, "balanced", adapt=adapt, guidance_memories=store.active(),
            )

        assert next_context("学習したい。この仕組みって何？").acting_preferences is None
        changed = decide(client, job, candidate, edited_content="勉強では原理から説明してほしい。")
        assert changed.status_code == 422
        response = decide(client, job, candidate)
        assert response.status_code == 200
        saved = store.get(response.json()["memory_id"])
        assert saved and saved.adaptation
        target = next_context("学習したい。この仕組みって何？")
        assert "身近な具体例" in target.acting_preferences
        assert target.history_dependencies == ((saved.id, saved.revision, saved.content_hash),)
        assert next_context("雑談したい。写真を見たよ。").acting_preferences is None
        assert next_context("学習したい。この仕組みって何？", adapt=False).acting_preferences is None
        assert next_context("学習したい。この仕組みを一言で。").acting_preferences is None
        override = next_context("勉強では今日は先に全体像を説明してほしい。")
        assert "まず全体像" in override.acting_preferences and not override.history_dependencies
        store.set_enabled(saved.id, False)
        assert next_context("学習したい。この仕組みって何？").acting_preferences is None


def test_model_can_propose_reviewable_semantic_guidance_but_cannot_change_the_spoken_scope(
    store: PersistentMemoryStore,
) -> None:
    first = "学習では知らない言葉だけだと先へ進めないです。"
    second = "見たことのある例が入り口だと助かります"
    precise = ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", rules=(), target_id=None,
        guidance=(InteractionGuidance(scene="learning", mode="example_first"),),
        summary="学習では身近な例を導入に使ってほしい",
        evidence=(EvidenceReference(turn_id=turn(1), quote=first), EvidenceReference(turn_id=turn(2), quote=second)),
    )
    unsupported = precise.model_copy(update={
        "summary": "雑談も距離を置いて丁寧に",
        "guidance": (InteractionGuidance(scene="casual", mode="reserved"),),
    })
    service = ExperienceReflection(store, RecordingExtractor((precise, unsupported)))
    collect(service, first, second)
    with client_for(service) as client:
        job = await_job(client, launch(client, 2, allow_external=True))
        assert [row["content"] for row in job["proposals"] if row["source"] == "model"] == [precise.summary]
        assert store.count() == 0


def test_named_development_scope_does_not_become_global_motion_preference(store: PersistentMemoryStore) -> None:
    spoken = "今後、開発のときは手振りは控えめのほうが落ち着く"
    scoped = ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", target_id=None,
        rules=(AdaptiveRule(scene="development", axis="wave", level="less"),),
        summary="開発のときは手振りを控えめにする",
        evidence=(EvidenceReference(turn_id=turn(2), quote=spoken),),
    )
    generalized = scoped.model_copy(update={
        "rules": (AdaptiveRule(scene="general", axis="wave", level="less"),),
        "summary": "いつでも手振りは控えめにする",
    })
    service = ExperienceReflection(store, RecordingExtractor((scoped, generalized)))
    collect(service, "説明するコードのことを考えたい。", spoken)
    with client_for(service) as client:
        job = await_job(client, launch(client, 2, allow_external=True))
        assert [row["rules"] for row in job["proposals"]] == [[{
            "scene": "development", "axis": "wave", "level": "less",
        }]]
        assert store.count() == 0


def test_model_inferred_scope_finds_a_local_conflict_without_sending_the_comparison(
    store: PersistentMemoryStore,
) -> None:
    old = "学習の導入では原理を先に示してほしい"
    prior, _ = store.create(
        old, kind="semantic", facet="preference",
        adaptation=ApprovedAdaptation(
            content_hash=sha256(old.encode()).hexdigest(), evidence=old, origin="rules", rules=(),
            guidance=(InteractionGuidance(scene="learning", mode="concept_first"),),
        ),
    )
    first = "勉強のとき、いきなり抽象的だと先に進めません"
    second = "入り口は見覚えのある例だと助かります"
    model = RecordingExtractor((ExperienceDraft(
        kind="semantic", facet="preference", operation="remember", rules=(), target_id=None,
        guidance=(InteractionGuidance(scene="learning", mode="example_first"),),
        summary="学習では具体例を先に示してほしい",
        evidence=(EvidenceReference(turn_id=turn(1), quote=first), EvidenceReference(turn_id=turn(2), quote=second)),
    ),))
    service = ExperienceReflection(store, model)
    collect(service, first, second)
    with client_for(service) as client:
        job = await_job(client, launch(client, 2, allow_external=True, use_memory=True))
        proposal = next(item for item in job["proposals"] if item["source"] == "model")
        assert not model.windows[0].approved
        assert job["locally_matched_count"] == 1
        assert proposal["target_id"] is None and proposal["matches"][0]["id"] == prior.id
        assert store.count() == 1
        assert store.update(prior.id, prior.content) is not None
        assert decide(client, job, proposal, replace_id=prior.id).status_code == 409
        assert store.count() == 1


def test_semantic_guidance_is_available_to_the_dialogue_provider_in_a_new_session(
    store: PersistentMemoryStore,
) -> None:
    class ObserveMock(MockProvider):
        captured: list[DialogueContext] = []

        async def generate_reply(self, message, context, response_style, request_id):
            self.captured.append(context)
            return await super().generate_reply(message, context, response_style, request_id)

    provider = ObserveMock()
    with TestClient(create_app(Settings(), provider, persistent_memory_store=store)) as client:
        for text in ("相談のときはまず話を聞いてほしい。", "次は準備について話そう。"):
            reply = client.post("/api/dialogue", json={
                "message": text, "session_id": SESSION, "experience_reflection": True,
            })
            assert reply.status_code == 200, reply.text
        ticket = reply.json()["request_id"]
        started = client.post(URL, json={"request_id": ticket})
        assert started.status_code == 202, started.text
        job = await_job(client, started.json())
        candidate = next(row for row in job["proposals"] if row["guidance"])
        assert candidate["guidance"] == [{"scene": "consultation", "mode": "listen_first"}]
        assert decide(client, job, candidate).status_code == 200

        request = {
            "message": "相談したいことがあるんだ。", "session_id": "synthetic_session_02",
            "experience_reflection": True,
        }
        assert client.post("/api/dialogue", json=request).status_code == 200
        assert provider.captured[-1].acting_preferences is None  # Capture/review is not consent to apply.
        request = {
            **request, "session_id": "synthetic_session_03", "adaptive_context": True, "use_persistent_memory": True,
        }
        assert client.post("/api/dialogue", json=request).status_code == 200
        context = provider.captured[-1]
        assert "求められていない助言は急がない" in context.acting_preferences
        assert context.recent_messages == ()
        assert client.post("/api/dialogue", json={**request, "use_persistent_memory": False}).status_code == 200
        assert provider.captured[-1].acting_preferences is None
