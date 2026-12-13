import asyncio
import json
from hashlib import sha256
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from pytest import raises

from app.adaptive_contract import ApprovedAdaptation, InteractionGuidance
from app.config import ConfigurationError, Settings
from app.core_auth import CoreCredentials
from app.living_policy import ProactiveClaim, ProactiveOptions, ProactivePolicy
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore
from app.providers import MockProvider

WEB = "w" * 40
DESK = "d" * 40
WEB_HEADER = {"Authorization": f"Bearer {WEB}"}
DESK_HEADER = {"Authorization": f"Bearer {DESK}", "X-Adaptive-Expected-Provider": "mock"}
DESK_SESSION = "desk-" + "e" * 32
WEB_SESSION = "f" * 32
TURN = {
    "session_id": DESK_SESSION,
    "message": "技術説明：このプログラムの設計レビューをお願い。",
    "adaptive_context": True,
    "speech_cadence": True,
    "speech_rate_adaptation": True,
}


def desktop_headers(client):
    status = client.get("/api/core/status", headers=DESK_HEADER)
    assert status.json()["protocol"] == 1
    assert set(status.json()["capabilities"]) == {
        "desktop_dialogue_stream_v1", "desktop_turn_pacing_v1",
        "shared_decisions_v1", "approved_personalization_v1",
        "shared_speech_lease_v1",
        "desktop_proactive_v1",
    }
    return {**DESK_HEADER, "X-Adaptive-Expected-Instance": status.json()["instance"]}


def seed_speech_guidance(store):
    content = "今後の技術説明では、文の間を半拍取り、ゆっくり話してほしい。"
    return store.create(content, facet="preference", adaptation=ApprovedAdaptation(
        content_hash=sha256(content.encode()).hexdigest(), evidence=content, origin="experience_model",
        rules=(),
        guidance=(InteractionGuidance(scene="development", mode="brief_pause"),
                  InteractionGuidance(scene="development", mode="slower_speech")),
    ))[0]


def test_personal_attestation_excludes_ambient_keys_and_scoped_projects(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "company-or-unknown-fixture")
    personal = "sk-proj-" + "A" * 24
    monkeypatch.setenv("ADAPTIVE_PERSONAL_OPENAI_API_KEY", personal)
    monkeypatch.delenv("ADAPTIVE_PERSONAL_OPENAI_ORG_ID", raising=False)
    monkeypatch.delenv("ADAPTIVE_PERSONAL_OPENAI_PROJECT_ID", raising=False)
    monkeypatch.delenv("ADAPTIVE_OPENAI_PERSONAL", raising=False)
    assert Settings.from_env().openai_api_key is None
    monkeypatch.setenv("ADAPTIVE_OPENAI_PERSONAL", "1")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "synthetic-project")
    assert Settings.from_env().openai_api_key is None
    assert Settings.from_env().openai_credential_state == "scope_missing"
    monkeypatch.setenv("ADAPTIVE_PERSONAL_OPENAI_ORG_ID", "org-localTest")
    monkeypatch.setenv("ADAPTIVE_PERSONAL_OPENAI_PROJECT_ID", "proj_localTest")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://external.invalid")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://other.invalid")
    assert Settings.from_env().openai_api_key == personal


def test_shared_core_separates_identity_and_blocks_cross_origin_and_bypass():
    with raises(ConfigurationError):
        CoreCredentials(WEB, WEB)
    settings = Settings(memory_db_path=":memory:")
    with TestClient(create_app(settings)) as old:
        assert old.get("/api/core/status").status_code == 503
    app = create_app(settings, core_credentials=CoreCredentials(WEB, DESK))
    with TestClient(app, base_url="http://127.0.0.1:5173", client=("127.0.0.1", 2345)) as client:
        assert client.get("/api/health").status_code == 401
        identity = client.get("/api/core/status", headers=WEB_HEADER)
        assert identity.json()["client"] == "web"
        assert identity.headers["Cache-Control"] == "no-store"
        assert client.get("/api/core/status", headers=DESK_HEADER).json()["client"] == "desktop"
        assert client.get("/api/health", headers={**WEB_HEADER, "Origin": "http://127.0.0.1:9999"}).status_code == 403
        assert client.get("/api/health", headers={**WEB_HEADER, "Host": "outside.example"}).status_code == 403
        assert client.get("/api/health", headers={**WEB_HEADER, "Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.delete(f"/api/dialogue/sessions/{DESK_SESSION}/active", headers=WEB_HEADER).status_code == 403
        assert client.get(f"/api/dialogue/sessions/{DESK_SESSION}/experience-reflection/settings",
                          headers=WEB_HEADER).status_code == 403
        assert client.delete(f"/api/dialogue/sessions/{WEB_SESSION}", headers=DESK_HEADER).status_code == 403
        assert client.delete("/api/memories", headers=DESK_HEADER).status_code == 403
        turn = {"session_id": DESK_SESSION, "message": "こんにちは"}
        assert client.post("/api/dialogue", json=turn, headers=WEB_HEADER).status_code == 403
        assert client.post("/api/dialogue", json=turn, headers={"Authorization": f"Bearer {DESK}"}).status_code == 409
        assert client.post("/api/dialogue", json=turn, headers=DESK_HEADER).json()["memory_turns"] == 1
        assert client.post("/api/dialogue", json={**turn, "session_id": WEB_SESSION},
                           headers=WEB_HEADER).json()["memory_turns"] == 1
        assert client.delete(f"/api/dialogue/sessions/{DESK_SESSION}", headers=DESK_HEADER).json()["cleared_turns"] == 1


def test_shared_memory_has_one_authority_and_revision_checked_desktop_mutations():
    app = create_app(Settings(memory_db_path=":memory:"), core_credentials=CoreCredentials(WEB, DESK))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2345)) as client:
        item = client.post("/api/memories", headers=WEB_HEADER,
                           json={"content": "架空の月見会は青い栞を使った", "kind": "episodic"}).json()["item"]
        assert client.get("/api/memories", headers=DESK_HEADER).json()["items"][0] == item
        path = f"/api/memories/{item['id']}"
        edit = {"content": "架空の月見会は銀の栞を使った"}
        assert client.patch(path, headers=DESK_HEADER, json=edit).status_code == 428
        updated = client.patch(path, headers=DESK_HEADER, json={**edit, "expected_revision": 1}).json()["item"]
        assert client.patch(path, headers=DESK_HEADER, json={**edit, "expected_revision": 1}).status_code == 409
        forbidden_delete = client.delete(path, headers=DESK_HEADER, params={"expected_revision": updated["revision"]})
        stale_delete = client.delete(path, headers=WEB_HEADER, params={"expected_revision": item["revision"]})
        assert forbidden_delete.status_code == 403
        assert stale_delete.status_code == 409
        assert client.get("/api/memories", headers=WEB_HEADER).json()["items"][0] == updated


def test_streaming_requires_the_same_desktop_authority_as_final_json():
    class MustNotGenerate(MockProvider):
        async def generate_reply(self, *_args, **_kwargs):
            raise AssertionError("scope failures must not reach the model")

    app = create_app(Settings(memory_db_path=":memory:"), core_credentials=CoreCredentials(WEB, DESK),
                     provider=MustNotGenerate())
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2345)) as client:
        headers = desktop_headers(client)
        for path in ("/api/dialogue", "/api/dialogue/stream"):
            assert client.post(path, json=TURN, headers=WEB_HEADER).status_code == 403
            wrong = {**TURN, "session_id": WEB_SESSION}
            assert client.post(path, json=wrong, headers=headers).status_code == 403
            stale = {**headers, "X-Adaptive-Expected-Instance": "old-instance"}
            assert client.post(path, json=TURN, headers=stale).json()["detail"] == "core_instance_changed"
            assert client.post(path, json=TURN, headers={"Authorization": f"Bearer {DESK}"}).status_code == 409
            external = {**headers, "X-Adaptive-Expected-Provider": "openai"}
            assert client.post(path, json=TURN, headers=external).status_code == 409
            for option in ("deep_reasoning", "learning_tools", "experience_reflection", "reflect_after_turn"):
                assert client.post(path, json={**TURN, option: True}, headers=headers).status_code == 409
            assert client.post(path, json={**TURN, "proactive": {"enabled": True}}, headers=headers).status_code == 409
        for action in ("/api/vision/observe/external", "/api/proactive/claim", "/api/memories/shared-decision"):
            assert client.post(action, json={}, headers=headers).status_code == 403


def test_approved_decision_passes_between_interfaces_without_sharing_recent_turns():
    app = create_app(Settings(memory_db_path=":memory:"), core_credentials=CoreCredentials(WEB, DESK))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2345)) as client:
        headers = desktop_headers(client)
        first_web = {**TURN, "session_id": WEB_SESSION, "message": "架空の今日の雑談を覚えずに話そう。"}
        assert client.post("/api/dialogue", json=first_web, headers=WEB_HEADER).json()["memory_turns"] == 1
        created = client.post("/api/memories/shared-decision", headers=WEB_HEADER, json={
            "topic": "紙の案内板", "choice": "丸型", "reason": "曲がり角から見つけやすい", "approved": True,
        }).json()["item"]
        question = {**TURN, "message": "前回、紙の案内板で何を選んだ？ 理由も教えて。"}
        streamed = client.post("/api/dialogue/stream", json=question, headers=headers)
        first = json.loads(streamed.text.splitlines()[-1])["response"]
        assert first["memory_turns"] == 1 and "曲がり角" in first["reply"]
        path = "/api/memories/" + created["id"]
        edited = created["content"].replace("曲がり角から見つけやすい", "色が鮮やかだった")
        patch = {"content": edited, "expected_revision": created["revision"]}
        assert client.patch(path, json=patch, headers=headers).is_success
        return_to_web = client.post("/api/dialogue", json={**question, "session_id": WEB_SESSION}, headers=WEB_HEADER)
        assert "色が鮮やかだった" in return_to_web.json()["reply"]
        assert client.delete(path, headers=WEB_HEADER).is_success
        again = client.post("/api/dialogue", json=question, headers=headers).json()
        assert "確認できなかった" in again["reply"] and not again["ai_context"]["memory_refs"]


def test_desktop_final_pacing_requires_opt_in_and_stays_separate_from_web_wire():
    store = PersistentMemoryStore.in_memory()
    seed_speech_guidance(store)
    app = create_app(Settings(), persistent_memory_store=store, core_credentials=CoreCredentials(WEB, DESK))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2345)) as client:
        headers = desktop_headers(client)
        expected = {"gap_ms": 180, "speed_percent": 92, "speed_source": "approved"}
        posted = client.post("/api/dialogue/stream", headers=headers, json=TURN)
        assert posted.headers["content-type"].startswith("application/x-ndjson")
        captured = [json.loads(line) for line in posted.text.splitlines()]
        assert {"type": "turn_pacing", **expected} in captured
        assert captured[-1]["response"]["speech_guidance"] == expected
        assert client.post("/api/dialogue", headers=headers, json=TURN).json()["speech_guidance"] == expected
        without = client.post("/api/dialogue", headers=headers, json={**TURN, "speech_cadence": False})
        assert without.json()["speech_guidance"] is None
        web = client.post("/api/dialogue", headers=WEB_HEADER, json={**TURN, "session_id": WEB_SESSION})
        assert web.json()["speech_guidance"] is None


def test_learned_speech_rate_keeps_scope_override_and_withdrawal_across_clients():
    app = create_app(Settings(provider="mock", memory_db_path=":memory:"), core_credentials=CoreCredentials(WEB, DESK))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2345)) as client:
        desk_headers = desktop_headers(client)
        consultation = "相談：展示の準備について困っています。"

        def behavior(session, action, target_id=None):
            response = client.post(f"/api/dialogue/sessions/{session}/behavior-reflection", headers=WEB_HEADER,
                                   json={"action": action, **({"target_id": target_id} if target_id else {})})
            assert response.is_success, response.text
            return response.json()

        def pacing_on_both(message, speed=None, source=None):
            expected = {"gap_ms": 0, "speed_percent": speed, "speed_source": source} if speed else None
            for prefix, headers in (("", WEB_HEADER), ("desk-", desk_headers)):
                response = client.post("/api/dialogue/stream", headers=headers,
                                       json={**TURN, "session_id": prefix + uuid4().hex, "message": message})
                assert response.is_success, response.text
                events = [json.loads(line) for line in response.text.splitlines()]
                assert events[-1]["type"] == "complete"
                final = events[-1]["response"]
                assert final["memory_turns"] == 1
                assert [event for event in events if event["type"] == "turn_pacing"] == (
                    [{"type": "turn_pacing", **expected}] if expected else []
                )
                assert final.get("speech_guidance") == (expected if prefix else None)

        evidence = []
        for message in (consultation, "相談：読書会の準備を手伝ってほしい。"):
            session = uuid4().hex
            behavior(session, "enable")
            recorded_turn = {**TURN, "session_id": session, "experience_reflection": True}
            initial = client.post("/api/dialogue", headers=WEB_HEADER, json={**recorded_turn, "message": message})
            assert initial.is_success, initial.text
            # Synthetic client receipts exercise the approval flow without claiming acoustic delivery.
            request_id = initial.json()["request_id"]
            receipt_path = f"/api/dialogue/sessions/{session}/experience-reflection/{request_id}/presentation"
            for receipt in ({"displayed": True, "speech": "started", "segment": 0, "rate_percent": 96},
                            {"speech": "completed", "segment": 0}):
                assert client.post(receipt_path, headers=WEB_HEADER, json=receipt).status_code == 204
            feedback = client.post("/api/dialogue", headers=WEB_HEADER, json={
                **recorded_turn, "message": "さっきの話速は遅すぎて、話の流れを追いにくかった。",
            })
            assert feedback.is_success, feedback.text
            observation, = client.get(f"/api/dialogue/sessions/{session}/behavior-reflection",
                                      headers=WEB_HEADER).json()["observations"]
            evidence.append(observation["id"])
            behavior(session, "save_evidence", observation["id"])

        proposal, = [item for item in behavior(session, "reflect")["hypotheses"] if item["status"] == "pending"]
        assert len(proposal["support"]) == 2
        pacing_on_both(consultation)  # A proposal alone does not affect either interface.
        approved, = behavior(session, "approve", proposal["id"])["policies"]
        assert approved["enabled"] is True
        pacing_on_both(consultation, 108, "approved")
        pacing_on_both("雑談：花の写真について話しましょう。")
        pacing_on_both("相談：今回はゆっくり話して。", 92, "current")
        withdrawn, = behavior(session, "delete_evidence", evidence[0])["policies"]
        assert withdrawn["id"] == approved["id"] and withdrawn["enabled"] is False
        pacing_on_both(consultation)


def test_concurrent_revocation_and_desktop_stop_never_commit_or_deliver_stale_speech_guidance():
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()

        class WaitingProvider(MockProvider):
            async def generate_reply(self, *args, **kwargs):
                entered.set()
                await release.wait()
                return await super().generate_reply(*args, **kwargs)

        store = PersistentMemoryStore.in_memory()
        row = seed_speech_guidance(store)
        app = create_app(Settings(), provider=WaitingProvider(), persistent_memory_store=store,
                         core_credentials=CoreCredentials(WEB, DESK))
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            pending = asyncio.create_task(client.post("/api/dialogue/stream", headers=DESK_HEADER, json=TURN))
            await asyncio.wait_for(entered.wait(), 3)
            disabled = await client.patch("/api/memories/" + row.id, headers=WEB_HEADER,
                                          json={"enabled": False, "content": row.content})
            assert disabled.is_success
            # The old client still understands the same terminal event. With no
            # completed reply or pacing, there is also nothing it can play late.
            revoked = await asyncio.wait_for(asyncio.shield(pending), 3)
            frames = [json.loads(line) for line in revoked.text.splitlines()]
            assert frames[-1]["error"]["code"] == "dialogue_cancelled"
            assert not any(frame["type"] in {"turn_pacing", "complete"} for frame in frames)

            entered.clear()
            release.clear()
            session = f"/api/dialogue/sessions/{DESK_SESSION}"
            pending = asyncio.create_task(client.post("/api/dialogue/stream", headers=DESK_HEADER, json=TURN))
            await asyncio.wait_for(entered.wait(), 3)
            assert (await client.delete(session + "/active", headers=WEB_HEADER)).status_code == 403
            cancel = await client.delete(session + "/active", headers=DESK_HEADER)
            assert cancel.json()["cancelled"] is True
            frames = [json.loads(line) for line in (await pending).text.splitlines()]
            assert frames[-1]["error"]["code"] == "dialogue_cancelled"
            assert (await client.delete(session, headers=DESK_HEADER)).json()["cleared_turns"] == 0
            release.set()
            fresh = await client.post("/api/dialogue/stream", headers=DESK_HEADER, json=TURN)
            frames = [json.loads(line) for line in fresh.text.splitlines()]
            assert frames[-1]["response"]["speech_guidance"] is None
            assert frames[-1]["response"]["memory_turns"] == 1

    asyncio.run(check())


def test_speech_lease_requires_opt_in_one_claim_and_valid_revision():
    store = PersistentMemoryStore(":memory:")
    item, _ = store.create("架空の青い冊子を読む", facet="goal", timeline=MemoryTimeline(horizon="ongoing"))
    options = ProactiveOptions(enabled=True, speak=True, local_minute=600)
    policy = ProactivePolicy(cooldown_seconds=0)

    def offer(message="一区切りだね"):
        return policy.decide(options, message, "general", (item,), has_image=False, turns=2,
                             now=100, session_id=WEB_SESSION)

    assert offer("今日はここまで").speech_offer is None
    lease = offer().speech_offer
    body = ProactiveClaim(offer=lease, session_id=WEB_SESSION, options=options)
    assert policy.claim(body.model_copy(update={"session_id": DESK_SESSION}), store, now=101) is None
    assert policy.claim(body, store, now=101)
    assert policy.claim(body, store, now=101) is None
    body = body.model_copy(update={"offer": offer().speech_offer})
    store.update(item.id, "架空の銀の冊子を読む", expected_revision=1)
    assert policy.claim(body, store, now=101) is None
