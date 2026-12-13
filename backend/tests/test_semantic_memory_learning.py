import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

import app.semantic_memory_learning as scheduler
from app.adaptive_contract import InteractionGuidance
from app.automatic_preferences import ExplicitPreference, save_explicit_preferences
from app.config import Settings
from app.experience_evidence import EvidenceReference
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.memory_retrieval import MemoryRetriever
from app.openai_semantic_memory import (
    SemanticLookup,
    SemanticMemoryExtraction,
    SemanticMemoryReview,
    SemanticMemoryVerification,
    SemanticMemoryWindow,
)
from app.persistent_memory import PersistentMemoryStore
from app.reflection_budget import ReflectionBudget
from app.semantic_memory import SemanticMemoryDraft
from app.semantic_memory_learning import SemanticMemoryLearning

SESSION = "synthetic_session_01"
ACTIVITY = "先月から星図の冊子を作り始めたんだ。"
DETAIL = "印刷して使う予定だから、紙は丈夫なのを選んだよ。"
SHARED_TOPIC = "硝子庭ノートの帯"
SHARED_START = f"{SHARED_TOPIC}は紺と白の候補を並べたね。"
SHARED_COMMIT = f"今夜の展示分は{SHARED_TOPIC}を紺で仕上げると決めた。字が読みやすいから。"
SHARED_SCOPE = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
NEXT_SCOPE = "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb"


def _turn(number: int) -> str:
    return f"{number:032x}"


class _Extractor:
    model = "gpt-6-luna"

    def __init__(self, *, accepted: tuple[int, ...] = (0,), hold_verify: bool = False) -> None:
        self.accepted = accepted
        self.windows: list[SemanticMemoryWindow] = []
        self.reviews: list[SemanticMemoryReview] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.interrupted = asyncio.Event()
        if not hold_verify:
            self.release.set()

    async def extract(self, window: SemanticMemoryWindow) -> SemanticMemoryExtraction:
        self.windows.append(window)
        match = next((row for row in window.turns if row.message == ACTIVITY), None)
        if match is None:
            return SemanticMemoryExtraction(drafts=())
        return SemanticMemoryExtraction(drafts=(SemanticMemoryDraft(
            claim="current_activity", facet="project", operation="create", topic="星図の冊子", attribute="活動",
            value="星図の冊子を作り始めた", evidence=(EvidenceReference(turn_id=match.turn_id, quote=ACTIVITY),),
            target_id=None, previous_value=None, time_hint=None,
        ),))

    async def verify(self, review: SemanticMemoryReview) -> SemanticMemoryVerification:
        self.reviews.append(review)
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            # Simulate a transport returning an already completed result despite cancellation.
            self.interrupted.set()
            await self.release.wait()
        return SemanticMemoryVerification(accepted=self.accepted)


class _SharedExtractor(_Extractor):
    async def extract(self, window: SemanticMemoryWindow) -> SemanticMemoryExtraction:
        if not window.shared_owner_text:
            return await super().extract(window)
        self.windows.append(window)
        commit = next((row for row in window.turns if row.message == SHARED_COMMIT), None)
        if commit is None:
            return SemanticMemoryExtraction(drafts=())
        return SemanticMemoryExtraction(drafts=(
            SemanticMemoryDraft(
                claim="owner_fact", facet="general", operation="create", topic="展示分", attribute="帯",
                value="字が読みやすい", evidence=(EvidenceReference(turn_id=commit.turn_id, quote=commit.message),),
                target_id=None, previous_value=None, time_hint=None,
            ),
            SemanticMemoryDraft(
                claim="owner_decision", facet="detail", operation="create", topic=SHARED_TOPIC,
                attribute="shared_decision", value="紺",
                evidence=(EvidenceReference(turn_id=commit.turn_id, quote=commit.message),),
                target_id=None, previous_value=None, time_hint=None,
                shared_decision={"commit_evidence": 0, "reason": "字が読みやすい"},
            ),
        ))


@asynccontextmanager
async def _learning(
    tmp_path: Path, extractor: _Extractor, *, debounce: float = .01, max_calls: int = 2,
) -> AsyncIterator[tuple[SemanticMemoryLearning, PersistentMemoryStore, asyncio.Lock]]:
    store = PersistentMemoryStore(tmp_path / "synthetic.sqlite3")
    budget = ReflectionBudget(tmp_path / "synthetic.sqlite3", extractor.model, max_usd=1,
                              max_calls=max_calls, min_interval_seconds=0)
    foreground_lock = asyncio.Lock()
    service = SemanticMemoryLearning(
        store, MemoryRetriever(store), extractor, budget, foreground_lock, asyncio.Lock(), debounce=debounce,
    )
    try:
        yield service, store, foreground_lock
    finally:
        extractor.release.set()
        await service.aclose()
        budget.close()
        store.close()


def _collect(service: SemanticMemoryLearning) -> None:
    # The service contract takes committed user messages, not streaming deltas.
    service.record(SESSION, _turn(1), ACTIVITY, enabled=True)
    service.record(SESSION, _turn(2), DETAIL, enabled=True)


async def _expect_status(service: SemanticMemoryLearning, expected: str) -> None:
    async with asyncio.timeout(3):
        while service.status(SESSION)["status"] != expected:
            await asyncio.sleep(.005)


async def _grant_memory(client: httpx.AsyncClient) -> dict[str, str | bool]:
    endpoint = "/api/learning-consents"
    current = (await client.get(endpoint)).json()["memory"]
    response = await client.patch(endpoint, json={
        "purpose": "memory", "allowed": True, "expected_revision": current["revision"],
    })
    assert response.is_success
    return {"auto_learn_memory": True, "auto_memory_external": True,
            "memory_consent_revision": response.json()["memory"]["revision"]}


def test_fastapi_stream_and_json_share_consent_and_postcommit_learning(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        store = PersistentMemoryStore(tmp_path / "isolated-api.sqlite3")
        app = create_app(Settings(), persistent_memory_store=store, semantic_extractor=extractor)
        url = f"/api/dialogue/sessions/{SESSION}/semantic-memory"
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                assert (await client.get("/api/health")).json()["semantic_memory_configured"]

                async def send(path: str, message: str, **options) -> httpx.Response:
                    response = await client.post(path, json={"message": message, "session_id": SESSION, **options})
                    assert response.status_code == 200
                    return response

                await send("/api/dialogue", ACTIVITY, auto_learn_memory=True)
                assert (await client.get(url)).json()["status"] == "idle"
                await send("/api/dialogue", ACTIVITY, auto_learn_memory=True, auto_memory_external=True)
                assert (await client.get(url)).json()["status"] == "idle"
                enabled = await _grant_memory(client)
                await send("/api/dialogue", ACTIVITY, **enabled)
                assert (await client.get(url)).json()["status"] == "collecting"
                result = await send("/api/dialogue/stream", DETAIL, **enabled)
                assert '"type":"complete"' in result.text.replace(" ", "")
                await asyncio.wait_for(extractor.started.wait(), timeout=4)
                assert [row.message for row in extractor.windows[0].turns] == [ACTIVITY, DETAIL]
                assert (await client.get(url)).json()["status"] == "verifying"
                assert (await client.delete(url)).status_code == 204
                extractor.release.set()
                assert (await client.get(url)).json()["status"] == "idle"
                assert store.count() == 0

    asyncio.run(exercise())


def test_standing_consent_withdrawal_blocks_inflight_result_and_old_packets(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        store = PersistentMemoryStore(tmp_path / "isolated-standing-consent.sqlite3")
        app = create_app(Settings(), persistent_memory_store=store, semantic_extractor=extractor)
        endpoint = "/api/learning-consents"
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                denied = await client.get(endpoint, headers={"Origin": "http://192.0.2.10"})
                assert denied.status_code == 403
                granted = await _grant_memory(client)
                for message in (ACTIVITY, DETAIL):
                    assert (await client.post("/api/dialogue", json={
                        **granted, "session_id": SESSION, "message": message,
                    })).is_success
                await asyncio.wait_for(extractor.started.wait(), timeout=4)
                withdrawn = await client.patch(endpoint, json={
                    "purpose": "memory", "allowed": False, "expected_revision": granted["memory_consent_revision"],
                })
                assert withdrawn.is_success and not withdrawn.json()["memory"]["allowed"]
                await asyncio.wait_for(extractor.interrupted.wait(), timeout=4)
                extractor.release.set()
                stale = await client.post("/api/dialogue", json={
                    **granted, "session_id": "synth-reloaded-browser", "message": ACTIVITY,
                })
                assert stale.is_success
                status = await client.get("/api/dialogue/sessions/synth-reloaded-browser/semantic-memory")
                assert status.json()["status"] == "idle"
                assert len(extractor.windows) == 1 and store.count() == 0
                old_write = await client.patch(endpoint, json={
                    "purpose": "memory", "allowed": True, "expected_revision": granted["memory_consent_revision"],
                })
                assert old_write.status_code == 409
    asyncio.run(exercise())


def test_semantic_decline_is_not_overridden_by_local_writer(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _Extractor()
        store = PersistentMemoryStore(tmp_path / "single-learning-authority.sqlite3")
        app = create_app(Settings(), persistent_memory_store=store, semantic_extractor=extractor)
        endpoint = "/api/learning-consents"
        # Both paths get the same owner statement. The fixture model abstains;
        # the existing local fallback recognizes this utterance as a preference.
        owner_fact = "好きな飲み物は紅茶です"
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                options = await _grant_memory(client)
                for message in (owner_fact, "この話題の続きなんだけど。"):
                    assert (await client.post("/api/dialogue", json={
                        **options, "session_id": SESSION, "message": message,
                    })).is_success
                    assert store.count() == 0
                state = f"/api/dialogue/sessions/{SESSION}/semantic-memory"
                async with asyncio.timeout(5):
                    while (await client.get(state)).json()["status"] != "no_candidates":
                        await asyncio.sleep(.01)
                assert len(extractor.windows) == 1 and not extractor.reviews
                assert store.count() == 0
                denied = await client.patch(endpoint, json={
                    "purpose": "memory", "allowed": False, "expected_revision": options["memory_consent_revision"],
                })
                assert denied.is_success
                local = await client.post("/api/dialogue", json={
                    "session_id": "synthetic-local-fallback", "message": owner_fact, "auto_learn_memory": True,
                })
                assert local.is_success
                assert [row.content for row in store.list()] == ["本人の好きな飲み物は紅茶"]
                assert len(extractor.windows) == 1
    asyncio.run(exercise())


def test_shared_visual_scope_has_independent_consent_and_only_owner_decision_payload(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _SharedExtractor()
        store = PersistentMemoryStore(tmp_path / "shared-owner-api.sqlite3")
        store.create(f"{SHARED_TOPIC}の紙には保存済み比較本文がある",
                     timeline=MemoryTimeline(topic=SHARED_TOPIC, attribute="材質"))
        app = create_app(Settings(), persistent_memory_store=store, semantic_extractor=extractor)
        status_url = f"/api/dialogue/sessions/{SESSION}/semantic-memory"
        observed = {"observation": {"description": "VISION_SENTINEL_NOT_OWNER_TEXT", "visibility": "visible"},
                    "target_id": "opaque-vision-source", "allow_openai_description": True}
        shared = {"shared_learning_target": SHARED_SCOPE, "shared_learning_quarantined": True}
        opted = {**shared, "shared_memory_owner_text_external": True}
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                general = await _grant_memory(client)
                async def send(message: str, *, stream: bool = False, **options) -> None:
                    suffix = "/stream" if stream else ""
                    response = await client.post(
                        f"/api/dialogue{suffix}", json={"message": message, "session_id": SESSION, **options},
                    )
                    assert response.status_code == 200

                # A displayed preview without usable observation/target must not be
                # accidentally treated as ordinary, consented conversation.
                await send(SHARED_START, **general, shared_learning_quarantined=True)
                assert (await client.get(status_url)).json()["status"] == "idle"
                # Visual permission, including external description use, is insufficient.
                await send(SHARED_START, **general, **shared, visual_context=observed)
                assert (await client.get(status_url)).json()["status"] == "idle"
                # Conversely, the per-target permission alone is insufficient.
                await send(SHARED_START, **opted, auto_learn_memory=True)
                assert (await client.get(status_url)).json()["status"] == "idle"
                await send(ACTIVITY, **general)
                await send(SHARED_START, **general, **opted, visual_context=observed)
                # Owner follow-up sometimes needs no visual description in normal dialogue.
                await send(SHARED_COMMIT, stream=True, **general, **opted)
                await asyncio.wait_for(extractor.started.wait(), timeout=5)
                async with asyncio.timeout(3):
                    while (await client.get(status_url)).json()["status"] != "saved":
                        await asyncio.sleep(.01)
                status = (await client.get(status_url)).json()
                assert {key: value for key, value in status.items() if key.startswith("diagnostic_")} == {
                    "diagnostic_batch": 1, "diagnostic_extracted": 2, "diagnostic_decision_candidates": 1,
                    "diagnostic_verified": 1, "diagnostic_verify_called": False, "diagnostic_disposition": "committed",
                }
                window, = extractor.windows
                assert [row.message for row in window.turns] == [SHARED_START, SHARED_COMMIT]
                assert not window.memories and not window.allow_lookup
                assert not any(part in window.model_dump_json() for part in (
                    "VISION_SENTINEL", "opaque-vision-source", SHARED_SCOPE, "shared_owner_text", "assistant",
                ))
                review, = extractor.reviews
                assert [draft.claim for draft in review.drafts] == ["owner_decision"]
                learned, = [row for row in store.list() if row.timeline.attribute == "shared_decision"]
                assert "選んだもの：紺" in learned.content and "理由：字が読みやすい" in learned.content
                assert learned.automatic_evidence.decision_provenance == "consented_shared_owner_text"
                with pytest.raises(ValueError, match="cannot enter semantic comparison"):
                    scheduler.SemanticMemoryRef.from_record(learned)
                stopped = await client.delete(status_url, params={"shared_learning_target": SHARED_SCOPE})
                assert stopped.status_code == 204
                await send(SHARED_COMMIT, **general, **opted)
                assert (await client.get(status_url)).json()["status"] == "idle"
                assert len(extractor.windows) == 1
    asyncio.run(exercise())


def test_scoped_revocation_rejects_late_packets_without_canceling_new_scope(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _SharedExtractor(hold_verify=True)
        async with _learning(tmp_path, extractor, max_calls=6) as (service, store, _):
            service.record(SESSION, _turn(1), SHARED_START, enabled=True, shared_scope=SHARED_SCOPE)
            service.record(SESSION, _turn(2), SHARED_COMMIT, enabled=True, shared_scope=SHARED_SCOPE)
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            service.revoke_scope(SESSION, SHARED_SCOPE)
            await asyncio.wait_for(extractor.interrupted.wait(), timeout=3)
            assert not service.shared_scope_allowed(SESSION, SHARED_SCOPE)
            assert service.status(SESSION)["status"] == "idle"
            service.record(SESSION, _turn(3), SHARED_START, enabled=True, shared_scope=NEXT_SCOPE)
            service.record(SESSION, _turn(4), SHARED_COMMIT, enabled=True, shared_scope=NEXT_SCOPE)
            # Network reorder: a very late old HTTP packet or DELETE cannot
            # mix with the fresh generation or retire it.
            service.record(SESSION, _turn(5), SHARED_COMMIT, enabled=True, shared_scope=SHARED_SCOPE)
            service.revoke_scope(SESSION, SHARED_SCOPE)
            assert store.count() == 0 and service.shared_scope_allowed(SESSION, NEXT_SCOPE)
            extractor.release.set()
            await _expect_status(service, "saved")
            first, last = extractor.windows
            assert [turn.turn_id for turn in first.turns] == [_turn(1), _turn(2)]
            assert [turn.turn_id for turn in last.turns] == [_turn(3), _turn(4)]
            assert store.count() == 1
    asyncio.run(exercise())


@pytest.mark.parametrize("external", [False, True])
def test_scoped_focus_is_local_even_with_owner_text_grant(tmp_path: Path, external: bool) -> None:
    async def exercise() -> None:
        extractor = _SharedExtractor()
        store = PersistentMemoryStore(tmp_path / "focused-session.sqlite3")
        app = create_app(Settings(), persistent_memory_store=store, semantic_extractor=extractor)
        options = {"auto_learn_memory": True}
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 32157))
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                external_grant = await _grant_memory(client) if external else {}
                active = {
                    **options, **external_grant, "shared_learning_target": SHARED_SCOPE,
                    "shared_memory_owner_text_external": True, "shared_learning_focus": "right",
                }
                source = await client.post("/api/dialogue", json={
                    "session_id": SESSION, "message": "帆影札、左は銀の厚紙、右は若竹の木札", **active,
                })
                commit = await client.post("/api/dialogue/stream", json={
                    "session_id": SESSION, "message": "こっちにする。置いても倒れにくいから。", **active,
                })
                assert source.status_code == commit.status_code == 200
                assert not extractor.windows and not extractor.reviews
                row, = store.list()
                assert "選んだもの：若竹の木札" in row.content
                assert "本人が確認した理由：置いても倒れにくい" in row.content
                assert SHARED_SCOPE not in row.automatic_evidence.model_dump_json()
                corrected = await client.post("/api/dialogue", json={
                    "session_id": "next_synthetic_session_01",
                    "message": "この前選んだ帆影札の理由は置いても倒れにくいじゃなくて、光をよく通したから。",
                    **options,
                })
                assert corrected.status_code == 200
                updated, = store.list()
                assert updated.id == row.id and updated.timeline == row.timeline
                assert "理由：光をよく通した" in updated.content and "倒れにくい" not in updated.content
                assert not extractor.windows and not extractor.reviews
    asyncio.run(exercise())


def test_debounces_and_saves_only_after_verified_commit(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        async with _learning(tmp_path, extractor, debounce=.03) as (service, store, foreground_lock):
            service.record(SESSION, _turn(1), ACTIVITY, enabled=True)
            assert service.status(SESSION)["status"] == "collecting"
            assert not extractor.windows
            service.record(SESSION, _turn(2), DETAIL, enabled=True)
            service.record(SESSION, _turn(3), "うん。", enabled=True)
            assert service.status(SESSION)["status"] == "queued"
            assert not extractor.windows
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            assert [turn.turn_id for turn in extractor.windows[0].turns] == [_turn(1), _turn(2), _turn(3)]
            assert store.count() == 0
            # External calls do not keep the dialogue state lock: foreground can acquire it.
            async with asyncio.timeout(1), foreground_lock:
                assert service.status(SESSION)["status"] == "verifying"
            extractor.release.set()
            await _expect_status(service, "saved")
            (memory,) = store.list()
            assert "星図の冊子を作り始めた" in memory.content
            assert memory.automatic_evidence is not None
            assert memory.automatic_evidence.signals[0].request_id == _turn(1)
            assert service.status(SESSION)["saved"] == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(("max_calls", "result", "review_count"), [(2, "no_candidates", 1), (1, "daily_budget", 0)])
def test_refuses_to_write_when_verifier_vetoes_or_followup_budget_is_denied(
    tmp_path: Path, max_calls: int, result: str, review_count: int,
) -> None:
    async def exercise() -> None:
        extractor = _Extractor(accepted=())
        async with _learning(tmp_path, extractor, max_calls=max_calls) as (service, store, _):
            _collect(service)
            await _expect_status(service, result)
            assert len(extractor.windows) == int(max_calls >= 2)
            assert len(extractor.reviews) == review_count
            assert store.count() == 0

    asyncio.run(exercise())


def test_revoke_prevents_late_result_even_if_transport_ignores_cancellation(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        async with _learning(tmp_path, extractor) as (service, store, _):
            _collect(service)
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            service.revoke(SESSION)
            await asyncio.wait_for(extractor.interrupted.wait(), timeout=3)
            extractor.release.set()
            await service.aclose()
            assert service.status(SESSION)["status"] == "idle"
            assert store.count() == 0

    asyncio.run(exercise())


def test_unrelated_continued_chat_does_not_invalidate_verified_prefix(tmp_path: Path) -> None:
    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        async with _learning(tmp_path, extractor) as (service, store, _):
            _collect(service)
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            service.record(SESSION, _turn(3), "夕方の空はきれいで散歩を楽しんだよ。", enabled=True)
            extractor.release.set()
            await _expect_status(service, "saved")
            assert "星図の冊子" in store.list()[0].content
            assert len(extractor.windows) == 1

    asyncio.run(exercise())


def test_single_substantive_turn_survives_one_local_rate_deferral(tmp_path: Path) -> None:
    async def exercise() -> None:
        path = tmp_path / "shared-limiter.sqlite3"
        store = PersistentMemoryStore(path)
        budget = ReflectionBudget(path, "gpt-6-luna", max_usd=1, max_calls=3, min_interval_seconds=.2)
        extractor = _Extractor()
        service = SemanticMemoryLearning(
            store, MemoryRetriever(store), extractor, budget, asyncio.Lock(), asyncio.Lock(),
            debounce=.01, single_turn_delay=.01,
        )
        try:
            # Represents a recently reserved request from the other opt-in lane.
            assert budget.reserve(extractor.model, 200).code == "reserved"
            service.record(SESSION, _turn(1), ACTIVITY, enabled=True)
            await _expect_status(service, "saved")
            assert len(extractor.windows) == 1 and len(extractor.reviews) == 1
            assert store.count() == 1
            assert budget.reserve(extractor.model, 200).code == "daily_budget"
        finally:
            await service.aclose()
            budget.close()
            store.close()

    asyncio.run(exercise())


def test_lookup_only_batch_can_reconstruct_and_verify_a_correction(tmp_path: Path, monkeypatch) -> None:
    from app.longitudinal_memory import MemoryTimeline

    line = "山道案内の冊子は学童向けじゃなくて歩き慣れた人向けだった、前の説明を訂正。"

    class LookupExtractor(_Extractor):
        rebuilt_count = 0

        async def extract(self, window: SemanticMemoryWindow) -> SemanticMemoryExtraction:
            assert not window.memories and window.allow_lookup
            return SemanticMemoryExtraction(drafts=(), lookups=(SemanticLookup(
                anchor=EvidenceReference(turn_id=window.turns[-1].turn_id, quote=line), purpose="check_correction",
            ),))

        async def rebuild(
            self, window: SemanticMemoryWindow, prior: tuple[SemanticMemoryDraft, ...],
            *, matched_ids: tuple[str, ...],
        ) -> SemanticMemoryExtraction:
            assert not prior and not window.allow_lookup and len(matched_ids) == 1
            target, = window.memories
            assert target.id == matched_ids[0]
            self.rebuilt_count += 1
            return SemanticMemoryExtraction(drafts=(SemanticMemoryDraft(
                claim="owner_fact", facet="detail", operation="correct", topic="山道案内の冊子",
                attribute="対象", value="歩き慣れた人向けだった", target_id=target.id,
                previous_value="学童向け", time_hint=None,
                evidence=(EvidenceReference(turn_id=window.turns[-1].turn_id, quote=line),),
            ),))

    async def exercise() -> None:
        extractor = LookupExtractor()
        async with _learning(tmp_path, extractor, max_calls=3) as (service, store, _):
            old, _ = store.create(
                    "山道案内の冊子は学童向け。", facet="detail",
                    timeline=MemoryTimeline(topic="山道案内の冊子", attribute="対象"),
            )
            # Isolate the lookup-only branch while keeping real ranking and SQLite.
            monkeypatch.setattr(scheduler, "select_comparisons", lambda _store, _turns: ({old.id: old}, {}))
            service.record(SESSION, _turn(1), "別の冊子の話だったよ。", enabled=True)
            service.record(SESSION, _turn(2), line, enabled=True)
            await _expect_status(service, "saved")
            assert extractor.rebuilt_count == 1 and len(extractor.reviews) == 1
            assert store.get(old.id).revision == old.revision + 1
            assert "学童向け" not in store.get(old.id).content

    asyncio.run(exercise())


@pytest.mark.parametrize("change", ["manual_edit", "new_turn"])
def test_stale_result_cannot_commit_after_changes_while_model_is_waiting(tmp_path: Path, change: str) -> None:
    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        async with _learning(tmp_path, extractor) as (service, store, lock):
            old, _ = store.create("星図の冊子の原稿は白", timeline=MemoryTimeline(topic="星図の冊子"))
            _collect(service)
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            async with lock:
                if change == "manual_edit":
                    store.update(old.id, "星図の冊子の原稿は生成り", expected_revision=old.revision)
                else:
                    service.record(SESSION, _turn(3), "いや、やめた。", enabled=True)
            extractor.release.set()
            await _expect_status(service, "stale")
            (current,) = store.list()
            assert current.id == old.id
            assert service.status(SESSION)["saved"] == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("change", ["unrelated_edit", "new_related", "deleted_before_dispatch", "consent_lost"])
def test_learning_checks_local_dependencies_and_never_replays_pre_delete_evidence(
    tmp_path: Path, change: str,
) -> None:
    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        async with _learning(tmp_path, extractor) as (service, store, lock):
            authorized = True
            unrelated, _ = store.create("冬の合奏練習は毎週木曜日です。")
            related = None
            if change == "deleted_before_dispatch":
                related, _ = store.create(
                    "本人は星図の冊子を製作中。", timeline=MemoryTimeline(topic="星図の冊子", attribute="活動"),
                )
            service.record(SESSION, _turn(1), ACTIVITY, enabled=True, authorized=lambda: authorized)
            if related is not None:
                assert store.delete(related.id)
                service.memory_changed(related)
            service.record(SESSION, _turn(2), DETAIL, enabled=True, authorized=lambda: authorized)
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            async with lock:
                if change == "unrelated_edit":
                    store.update(unrelated.id, "冬の合奏練習は毎週金曜日です。", expected_revision=unrelated.revision)
                elif change == "new_related":
                    store.create("星図の冊子の製作は既に終えた。", timeline=MemoryTimeline(topic="星図の冊子"))
                elif change == "consent_lost":
                    authorized = False
            extractor.release.set()
            should_save = change == "unrelated_edit"
            await _expect_status(service, "saved" if should_save else "stale")
            assert any(row.automatic_evidence is not None for row in store.list()) is should_save

    asyncio.run(exercise())


@pytest.mark.parametrize("case", ["other_fact", "same_value", "same_quote", "short_quote", "policy_excerpt"])
def test_deleted_explicit_wish_cannot_reappear_via_parallel_reflection(
    tmp_path: Path, case: str,
) -> None:
    wish = "勉強の説明は今後ずっと身近な例から始めてほしい"
    tea = "朝の飲み物は緑茶"
    if case == "same_value":
        wish = "勉強の説明は今後ずっと緑茶の例から始めてほしい"
    other_fact = case in ("other_fact", "same_value")
    quote = tea if other_fact else wish
    if case == "short_quote":
        quote = wish.removesuffix("ほしい")

    class PendingCopy(_Extractor):
        async def extract(self, window: SemanticMemoryWindow) -> SemanticMemoryExtraction:
            return SemanticMemoryExtraction(drafts=(SemanticMemoryDraft(
                claim="owner_preference", facet="preference", operation="create",
                topic="朝の飲み物" if other_fact else "勉強の説明", attribute="好み",
                value="緑茶" if other_fact else quote,
                evidence=(EvidenceReference(turn_id=_turn(1), quote=quote),),
                target_id=None, previous_value=None, time_hint=None,
            ),))

    async def exercise() -> None:
        extractor = PendingCopy(hold_verify=True)
        async with _learning(tmp_path, extractor) as (service, store, lock):
            service.record(SESSION, _turn(1), f"{wish}。{tea}。", enabled=True)
            service.record(SESSION, _turn(2), DETAIL, enabled=True)
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            async with lock:
                option = ExplicitPreference(
                    InteractionGuidance(scene="learning", mode="example_first"),
                    "身近な例から始めてほしい" if case == "policy_excerpt" else wish + "。",
                )
                assert save_explicit_preferences(store, (option,), _turn(1))
                typed, = store.list()
                assert store.delete(typed.id)
                service.memory_changed(typed)
            extractor.release.set()
            await _expect_status(service, "saved" if other_fact else "stale")
            assert len(store.active()) == int(other_fact)

    asyncio.run(exercise())


@pytest.mark.parametrize("same_object", [True, False])
def test_alias_change_detected_at_scoped_commit_without_reoffering_deleted_row(
    tmp_path: Path, same_object: bool,
) -> None:
    class LocalEmbedding:
        model = "synthetic-embedding"
        dimensions = 2

        async def cache_identity(self):
            return "isolated-test"

        async def embed(self, query, documents):
            assert "星図" in query
            assert documents == ("天体地図の小本を編集している。",)
            return (1., 0.), ((1., 0.) if same_object else (0., 1.))

    async def exercise() -> None:
        extractor = _Extractor(hold_verify=True)
        async with _learning(tmp_path, extractor) as (service, store, lock):
            service._retriever.provider = LocalEmbedding()
            alias, _ = store.create(
                "天体地図の小本を編集している。",
                facet="project", timeline=MemoryTimeline(topic="天体地図の小本", attribute="作業"),
            )
            service.record(SESSION, _turn(1), ACTIVITY, enabled=True)
            async with lock:
                assert store.delete(alias.id)
                service.memory_changed(alias)
            service.record(SESSION, _turn(2), DETAIL, enabled=True)
            await asyncio.wait_for(extractor.started.wait(), timeout=3)
            assert alias.id not in {row.id for row in extractor.reviews[0].window.memories}
            extractor.release.set()
            await _expect_status(service, "stale" if same_object else "saved")
            assert bool(store.list()) is not same_object

    asyncio.run(exercise())


@pytest.mark.parametrize("exclusion", ["no_consent", "shared_visual", "off_record", "ttl"])
def test_excluded_or_expired_windows_do_not_reach_the_extractor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exclusion: str,
) -> None:
    async def exercise() -> None:
        if exclusion == "ttl":
            monkeypatch.setattr(scheduler, "_TTL", .04)
        extractor = _Extractor()
        async with _learning(tmp_path, extractor, debounce=.12) as (service, store, _):
            _collect(service)
            if exclusion != "ttl":
                message = "これはオフレコでお願い。" if exclusion == "off_record" else "これは資料の説明。"
                service.record(
                    SESSION, _turn(3), message,
                    enabled=exclusion != "no_consent", quarantine=exclusion == "shared_visual",
                )
            await _expect_status(service, "idle")
            assert not extractor.windows
            assert store.count() == 0

    asyncio.run(exercise())
