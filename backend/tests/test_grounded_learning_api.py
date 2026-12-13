"""Real FastAPI with synthetic inputs and a scripted semantic provider."""

import asyncio
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import httpx
import pytest

from app.adaptive_contract import ApprovedAdaptation, InteractionGuidance
from app.config import Settings
from app.interaction_guidance import GUIDANCE_LABELS
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider
from app.semantic_adaptation import AdaptationDraft, AdaptationInference, AdaptationVerification, AdaptationWindow

_SESSION = "grounded-application-smoke"
_REQUEST = "これから、勉強のときは、説明の第一声に暮らしの話があると頭に入るから、そんなふうにしてほしい。"
_CONCEPT = "勉強ではこれから、原理や全体像を最初に示してから具体例に進んでほしい。"


def _request_id(reply: httpx.Response) -> str:
    assert reply.is_success
    if reply.headers["content-type"].startswith("application/x-ndjson"):
        events = [json.loads(line) for line in reply.text.splitlines()]
        assert any(event["type"] == "complete" for event in events)
        return events[0]["request_id"]
    return reply.json()["request_id"]


async def _adaptation_options(client: httpx.AsyncClient) -> dict[str, str | bool]:
    grants = "/api/learning-consents"
    current = (await client.get(grants)).json()["adaptation"]
    marked = await client.patch(grants, json={
        "purpose": "adaptation", "allowed": True, "expected_revision": current["revision"],
    })
    assert marked.is_success
    return {
        "auto_learn_adaptation": True, "auto_adaptation_external": True,
        "adaptation_consent_revision": marked.json()["adaptation"]["revision"],
    }


async def _settled(
    client: httpx.AsyncClient, session: str, model: "_Semantic", request_id: str,
) -> str:
    status_url = f"/api/dialogue/sessions/{session}/semantic-adaptation"
    async with asyncio.timeout(8):
        while True:
            status = (await client.get(status_url)).json()["status"]
            # A preceding job can expose a terminal state while releasing its
            # reservation before handing this lane to the requested successor.
            if model.windows and model.windows[-1].turn_id == request_id and status in {
                "saved", "stale", "no_candidates",
            }:
                return status
            await asyncio.sleep(.02)


class _Semantic:
    model = "gpt-6-luna"

    def __init__(self) -> None:
        self.windows: list[AdaptationWindow] = []

    async def infer(self, window: AdaptationWindow) -> AdaptationInference:
        self.windows.append(window)
        return AdaptationInference(drafts=(AdaptationDraft(
            action="set", quote=window.message, scope="ongoing", rule=None,
            guidance=InteractionGuidance(
                scene="learning", mode="concept_first" if window.message == _CONCEPT else "example_first",
            ),
            previous_turn_id=None, facet=None, direction=None, strength=None, observed_step=None,
        ),))

    async def verify(self, window, drafts) -> AdaptationVerification:
        return AdaptationVerification(accepted=(0,))


class _Provider(MockProvider):
    seen = None

    async def generate_reply(self, message, context, response_style, request_id):
        self.seen = context
        return await super().generate_reply(message, context, response_style, request_id)


def test_semantic_a_is_not_implied_by_either_option_and_only_later_applies_in_its_scene(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = PersistentMemoryStore(tmp_path / "synthetic-app.sqlite3")
        model = _Semantic()
        provider = _Provider()
        app = create_app(Settings(), provider=provider, persistent_memory_store=store, adaptation_extractor=model)
        status_url = f"/api/dialogue/sessions/{_SESSION}/semantic-adaptation"
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                health = (await client.get("/api/health")).json()
                assert health["semantic_adaptation_configured"]
                assert "semantic_memory_configured" not in health
                no_consent = await client.post("/api/dialogue", json={
                    "session_id": _SESSION, "message": _REQUEST, "auto_adaptation_external": True,
                })
                assert no_consent.is_success and (await client.get(status_url)).json()["status"] == "idle"
                assert not store.list() and not model.windows
                legacy = await client.post("/api/dialogue", json={
                    "session_id": _SESSION, "message": "おはよう。", "auto_learn_adaptation": True,
                    "auto_adaptation_external": True,
                })
                assert legacy.is_success and (await client.get(status_url)).json()["status"] == "idle"
                endpoint = "/api/learning-consents"
                snapshot = (await client.get(endpoint)).json()["adaptation"]
                granted = await client.patch(endpoint, json={
                    "purpose": "adaptation", "allowed": True, "expected_revision": snapshot["revision"],
                })
                assert granted.is_success
                committed = await client.post("/api/dialogue/stream", json={
                    "session_id": _SESSION, "message": _REQUEST, "auto_learn_adaptation": True,
                    "auto_adaptation_external": True,
                    "adaptation_consent_revision": granted.json()["adaptation"]["revision"],
                })
                assert '"type":"complete"' in committed.text.replace(" ", "")
                async with asyncio.timeout(5):
                    while (await client.get(status_url)).json()["status"] != "saved":
                        await asyncio.sleep(.02)
                assert len(model.windows) == 1 and model.windows[0].previous is None
                assert (await client.delete(status_url)).status_code == 204

                async def ask(message: str) -> None:
                    reply = await client.post("/api/dialogue", json={
                        "session_id": "grounded-next-conversation", "message": message, "adaptive_context": True,
                    })
                    assert reply.is_success

                await ask("学習：割合の仕組みを説明して。")
                assert provider.seen and "身近な具体例" in (provider.seen.acting_preferences or "")
                assert provider.seen.guidance_dependencies
                await ask("雑談：夕焼けのことを話そう。")
                assert provider.seen and not provider.seen.acting_preferences
                assert len(model.windows) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("deleted_slot", ["same", "unrelated", "roundtrip"])
def test_queued_adaptation_honors_owner_delete_in_its_own_slot_only(tmp_path: Path, deleted_slot: str) -> None:
    barrier = "紙の箱に海辺の小石を並べてみた。"
    fresh = "これから勉強会で説明するときは、はじめに身近な例を挟んでほしい。"

    class QueuedSemantic(_Semantic):
        def __init__(self) -> None:
            super().__init__()
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def infer(self, window: AdaptationWindow) -> AdaptationInference:
            if window.message == barrier:
                self.windows.append(window)
                self.started.set()
                await self.release.wait()
                return AdaptationInference(drafts=())
            return await super().infer(window)

    async def exercise() -> None:
        store = PersistentMemoryStore(tmp_path / "synthetic-queue.sqlite3")
        model = QueuedSemantic()
        settings = Settings(experience_reflection_min_interval_seconds=0)
        app = create_app(settings, persistent_memory_store=store, adaptation_extractor=model)

        def seed(content: str, guidance: InteractionGuidance):
            return store.create(content, facet="preference", adaptation=ApprovedAdaptation(
                content_hash=sha256(content.encode()).hexdigest(), evidence=content,
                origin="explicit_preference_auto", rules=(), guidance=(guidance,),
            ))[0]

        def seed_same():
            return seed("以前の勉強では全体像から説明するのが好みでした。",
                        InteractionGuidance(scene="learning", mode="concept_first"))

        same = seed_same() if deleted_slot == "same" else None
        unrelated = seed("以前の勉強では話速を少し速くするのが好みでした。",
                         InteractionGuidance(scene="learning", mode="faster_speech"))
        async with app.router.lifespan_context(app):
            try:
                client_transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=client_transport, base_url="http://127.0.0.1") as client:
                    options = await _adaptation_options(client)

                    async def send(message: str) -> str:
                        response = await client.post("/api/dialogue", json={
                            "session_id": _SESSION, "message": message, **options,
                        })
                        return _request_id(response)

                    await send(barrier)
                    await asyncio.wait_for(model.started.wait(), timeout=4)
                    queued_id = await send(_REQUEST)
                    assert [item.message for item in model.windows] == [barrier]
                    # The same slot can be empty at both snapshots, despite an intervening owner edit.
                    target = seed_same() if deleted_slot == "roundtrip" else (same or unrelated)
                    deleted = await client.delete(f"/api/memories/{target.id}?expected_revision={target.revision}")
                    assert deleted.is_success and store.get(target.id) is None
                    model.release.set()
                    assert await _settled(client, _SESSION, model, queued_id) == (
                        "saved" if deleted_slot == "unrelated" else "stale"
                    )
                    if deleted_slot != "unrelated":
                        assert not any(row.automatic_evidence for row in store.active())
                        fresh_id = await send(fresh)
                        assert await _settled(client, _SESSION, model, fresh_id) == "saved"
                        memory, = [row for row in store.active() if row.automatic_evidence]
                        assert memory.automatic_evidence.signals[0].quote == fresh
                    else:
                        memory, = [row for row in store.active() if row.automatic_evidence]
                        assert memory.automatic_evidence.signals[0].quote == _REQUEST
            finally:
                model.release.set()

    asyncio.run(exercise())


@pytest.mark.parametrize("route", ["/api/dialogue", "/api/dialogue/stream"])
@pytest.mark.parametrize("external", [False, True])
def test_owner_delete_during_admitted_turn_blocks_old_learning_but_not_new_intent(
    tmp_path: Path, route: str, external: bool,
) -> None:
    message = _REQUEST if external else "今後は例から説明して。"
    fresh = "これから勉強会で説明するときは、はじめに身近な例を挟んでほしい。" if external else message

    async def exercise(store: PersistentMemoryStore) -> None:
        started, release = asyncio.Event(), asyncio.Event()

        class HeldReply(MockProvider):
            async def generate_reply(self, *args):
                started.set()
                await release.wait()
                return await super().generate_reply(*args)

        model = _Semantic()
        content = "以前は、説明のときは原理を先に示すのが好みでした。"
        old, _ = store.create(content, facet="preference", adaptation=ApprovedAdaptation(
            origin="explicit_preference_auto", content_hash=sha256(content.encode()).hexdigest(), evidence=content,
            rules=(),
            guidance=(InteractionGuidance(scene="learning" if external else "general", mode="concept_first"),),
        ))
        # Keep the old preference out of the admitted reply's dependencies so
        # this test exercises the write fence, not cancellation of that reply.
        old = store.set_enabled(old.id, False, expected_revision=old.revision)
        assert old is not None
        app = create_app(
            Settings(experience_reflection_min_interval_seconds=0),
            provider=HeldReply(), persistent_memory_store=store, adaptation_extractor=model if external else None,
        )
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
        ) as client:
            options = await _adaptation_options(client) if external else {"auto_learn_adaptation": True}
            admitted = asyncio.create_task(client.post(route, json={
                "message": message, "session_id": _SESSION, **options,
            }))
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                removed = await client.delete(f"/api/memories/{old.id}?expected_revision={old.revision}")
                assert removed.is_success and not store.active()
            finally:
                release.set()
                first_id = _request_id(await admitted)
            if external:
                assert await _settled(client, _SESSION, model, first_id) == "stale"
            assert not store.active(), "An admitted pre-delete turn must not recreate the slot"
            new_id = _request_id(await client.post(route, json={
                "message": fresh, "session_id": _SESSION, **options,
            }))
            if external:
                assert await _settled(client, _SESSION, model, new_id) == "saved"
            learned, = store.active()
            assert learned.automatic_evidence.signals[0].request_id == new_id

    with closing(PersistentMemoryStore(tmp_path / "synthetic-admission.sqlite3")) as store:
        asyncio.run(exercise(store))


@pytest.mark.parametrize("order", ["older-completes-first", "newer-completes-first", "same-value-newer"])
def test_latest_validated_preference_wins_even_if_learning_or_dialogue_finishes_out_of_order(
    tmp_path: Path, order: str,
) -> None:
    async def exercise(store: PersistentMemoryStore) -> None:
        started, release = asyncio.Event(), asyncio.Event()
        pending_inference = order == "older-completes-first"
        later_session = _SESSION if pending_inference else "grounded-another-session"

        class OrderedSemantic(_Semantic):
            async def infer(self, window: AdaptationWindow) -> AdaptationInference:
                result = await super().infer(window)
                if pending_inference and window.message == _REQUEST:
                    started.set()
                    await release.wait()
                return result

        class DelayedProvider(MockProvider):
            async def generate_reply(self, message, *args):
                if not pending_inference and message == _REQUEST:
                    started.set()
                    await release.wait()
                return await super().generate_reply(message, *args)

        if order == "same-value-newer":
            content = f"接し方：学習では{GUIDANCE_LABELS['concept_first']}。"
            store.create(content, facet="preference", adaptation=ApprovedAdaptation(
                origin="explicit_preference_auto", content_hash=sha256(content.encode()).hexdigest(),
                evidence=content, rules=(), guidance=(InteractionGuidance(scene="learning", mode="concept_first"),),
            ))
        model = OrderedSemantic()
        app = create_app(
            Settings(experience_reflection_min_interval_seconds=0),
            provider=DelayedProvider(), persistent_memory_store=store, adaptation_extractor=model,
        )
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
        ) as client:
            options = await _adaptation_options(client)

            async def send(message: str, session: str) -> str:
                return _request_id(await client.post("/api/dialogue", json={
                    "message": message, "session_id": session, **options,
                }))

            earlier = asyncio.create_task(send(_REQUEST, _SESSION))
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                later_id = await send(_CONCEPT, later_session)
                if not pending_inference:
                    assert await _settled(client, later_session, model, later_id) == (
                        "no_candidates" if order == "same-value-newer" else "saved"
                    )
            finally:
                release.set()
                earlier_id = await earlier
            if pending_inference:
                assert await _settled(client, later_session, model, later_id) == "saved"
            else:
                assert await _settled(client, _SESSION, model, earlier_id) == "stale"
            learned, = store.active()
            assert learned.adaptation.guidance[0].mode == "concept_first"

    with closing(PersistentMemoryStore(tmp_path / "synthetic-order.sqlite3")) as store:
        asyncio.run(exercise(store))


def test_preference_order_migrates_owner_generations_without_resetting_them(tmp_path: Path) -> None:
    database = tmp_path / "old-preference-revisions.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "CREATE TABLE owner_preference_epochs (scene TEXT NOT NULL, axis TEXT NOT NULL, version INTEGER NOT NULL, "
            "PRIMARY KEY(scene, axis))",
        )
        connection.execute("INSERT INTO owner_preference_epochs VALUES ('learning', 'guidance:explanation', 4)")
    with closing(PersistentMemoryStore(database)) as store:
        first = store.behavior.admit_preference()
        assert first.owner == (0, {("learning", "guidance:explanation"): 4})
    with closing(PersistentMemoryStore(database)) as reopened:
        second = reopened.behavior.admit_preference()
        assert second.owner == first.owner
        assert second.dialogue_order == first.dialogue_order + 1
