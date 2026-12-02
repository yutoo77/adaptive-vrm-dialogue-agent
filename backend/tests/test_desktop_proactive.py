import json

import pytest
from fastapi.testclient import TestClient

from app import core_speech_lease
from app.config import Settings
from app.core_auth import DESKTOP_PROACTIVE_CAPABILITY, CoreCredentials
from app.living_policy import ProactivePolicy
from app.longitudinal_memory import MemoryTimeline
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore

WEB = {"Authorization": "Bearer " + "w" * 40}
DESKTOP = {"Authorization": "Bearer " + "d" * 40}
SESSION = "desk-" + "a" * 32
OPTIONS = {"enabled": True, "display": True, "speak": False, "local_minute": 720}
TOPIC = "架空の灯籠模型"
PROACTIVE = "/api/proactive/"
PIN = "X-Adaptive-Expected-Instance"
FEATURE = "X-Adaptive-Desktop-Proactive"
PROVIDER = "X-Adaptive-Expected-Provider"
LEASE = "X-Adaptive-Speech-Lease"
ACTIVITY_PATH = core_speech_lease.CORE_SPEECH_ACTIVITY_PATH
LEASE_PATH = core_speech_lease.CORE_SPEECH_LEASE_PATH


@pytest.fixture()
def core(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(core_speech_lease, "monotonic", lambda: now[0])
    store = PersistentMemoryStore.in_memory()
    item, _ = store.create(
        f"{TOPIC}では青い紙を選んだ。", kind="episodic", facet="project",
        timeline=MemoryTimeline(topic=TOPIC, horizon="episode"),
    )
    app = create_app(
        Settings(memory_db_path=":memory:"), persistent_memory_store=store,
        core_credentials=CoreCredentials("w" * 40, "d" * 40),
        injected_proactive_policy=ProactivePolicy(cooldown_seconds=0),
    )
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2345)) as client:
        status = client.get("/api/core/status", headers=DESKTOP).json()
        assert DESKTOP_PROACTIVE_CAPABILITY in status["capabilities"]
        desk = {**DESKTOP, PIN: status["instance"], PROVIDER: "mock", FEATURE: DESKTOP_PROACTIVE_CAPABILITY}
        yield client, desk, {**WEB, PIN: status["instance"]}, item, now


def turn(client, headers, message, opts=None):
    body = {"session_id": SESSION, "message": message, **({} if opts is None else {"proactive": opts})}
    return client.post("/api/dialogue/stream", headers=headers, json=body)


def committed(response):
    assert response.status_code == 200, response.text
    final = json.loads(response.text.splitlines()[-1])
    assert final["type"] == "complete", final
    return final["response"]["proactive"]


def checkpoint(client, desk, opts=OPTIONS):
    return committed(turn(client, desk, f"{TOPIC}の続きを話そう。一区切りだね。", opts))


def with_offer(token, options=OPTIONS, session=SESSION):
    return {"offer": token, "session_id": session, "options": options}


def cancel(client, headers, token):
    return client.post(PROACTIVE + "cancel", headers=headers, json={"offer": token, "session_id": SESSION})


def test_offer_is_opt_in_single_use_session_scoped_and_no_labels_leak_early(core):
    client, desk, web, _, _ = core
    assert committed(turn(client, desk, f"{TOPIC}を作った。")) is None
    assert committed(turn(client, desk, f"{TOPIC}の続きを話そう。一区切りだね。")) is None
    denied = turn(client, desk, f"{TOPIC}の続きを話そう。", {"enabled": True})
    assert denied.status_code == 422
    assert client.post(ACTIVITY_PATH, headers=desk).status_code == 204
    proposal = checkpoint(client, desk)
    assert proposal["action"] == "suggest" and proposal["speech_offer"] is None
    assert proposal["label"] is proposal["memory_id"] is proposal["preview"] is None
    body = with_offer(proposal["display_offer"])
    path = PROACTIVE + "presentation"
    assert client.post(path, headers=desk, json={**body, "session_id": "desk-" + "b" * 32}).status_code == 409
    assert client.post(path, headers=web, json=body).status_code == 403
    unpinned = {key: val for key, val in desk.items() if key != PIN}
    assert client.post(path, headers=unpinned, json=body).status_code == 428
    assert client.post(path, headers={**desk, PROVIDER: "openai"}, json=body).status_code == 409
    assert client.post(path, headers={**desk, PIN: "previous"}, json=body).status_code == 409
    assert client.post(path, headers=desk, json=body).json() == {"label": TOPIC}
    assert client.post(path, headers=desk, json=body).status_code == 409


def test_revision_remote_draft_and_explicit_cancellation_stop_old_proposals(core):
    client, desk, web, item, now = core
    assert committed(turn(client, desk, f"{TOPIC}を作った。")) is None
    first = checkpoint(client, desk)["display_offer"]
    second = checkpoint(client, desk)["display_offer"]
    assert first != second
    # A late local cancellation for an older candidate cannot clear the current offer.
    assert cancel(client, desk, first).status_code == 204
    assert client.post(PROACTIVE + "presentation", headers=desk, json=with_offer(second)).status_code == 200
    third = checkpoint(client, desk)["display_offer"]
    assert client.post(ACTIVITY_PATH, headers=web).status_code == 204
    assert client.post(PROACTIVE + "presentation", headers=desk, json=with_offer(third)).status_code == 409
    assert checkpoint(client, desk) is None  # Another client's unsubmitted draft is still active.
    now[0] += 6
    fourth = checkpoint(client, desk)["display_offer"]
    assert cancel(client, desk, fourth).status_code == 204
    assert client.post(PROACTIVE + "presentation", headers=desk, json=with_offer(fourth)).status_code == 409
    fifth = checkpoint(client, desk)["display_offer"]
    path = "/api/memories/" + item.id
    assert client.patch(path, headers=web, json={"content": item.content, "enabled": False}).is_success
    assert client.post(PROACTIVE + "presentation", headers=desk, json=with_offer(fifth)).status_code == 409


def test_voice_only_needs_separate_opt_in_valid_lease_and_one_use_delivery(core):
    client, desk, _, _, now = core
    assert committed(turn(client, desk, f"{TOPIC}を作った。")) is None
    options = {**OPTIONS, "display": False, "speak": True}
    offer = checkpoint(client, desk, options)
    assert offer["action"] == "suggest" and offer["display_offer"] is None
    body = with_offer(offer["speech_offer"], options)
    claim = client.post(PROACTIVE + "claim", headers=desk, json=body)
    assert claim.json()["delivery_token"] == offer["speech_offer"] and claim.json()["text"]
    assert client.post(PROACTIVE + "claim", headers=desk, json=body).status_code == 409
    assert client.post(PROACTIVE + "delivery", headers=desk, json=body).json()["detail"] == (
        "proactive_initiative_lease_required"
    )
    now[0] += 6
    manual = client.post(LEASE_PATH, headers=desk, json={"kind": "manual"}).json()
    manual_headers = {**desk, LEASE: manual["lease_id"]}
    assert client.post(PROACTIVE + "delivery", headers=manual_headers, json=body).status_code == 409
    assert client.delete(LEASE_PATH, headers=manual_headers).is_success
    now[0] += 5
    initiative = client.post(LEASE_PATH, headers=desk, json={"kind": "initiative"}).json()
    bound = {**desk, LEASE: initiative["lease_id"]}
    assert client.post(PROACTIVE + "delivery", headers=bound, json=body).status_code == 204
    assert client.post(PROACTIVE + "delivery", headers=bound, json=body).status_code == 409


@pytest.mark.parametrize("change", ["edit_memory", "remote_input", "local_quiet"])
def test_voice_delivery_is_rechecked_after_claim(core, change):
    client, desk, web, item, now = core
    assert committed(turn(client, desk, f"{TOPIC}を作った。")) is None
    assert checkpoint(client, desk, {**OPTIONS, "local_minute": 30})["reason"] == "quiet"
    options = {**OPTIONS, "speak": True}
    candidate = checkpoint(client, desk, options)
    body = with_offer(candidate["speech_offer"], options)
    assert client.post(PROACTIVE + "claim", headers=desk, json=body).status_code == 200
    now[0] += 6
    initiative = client.post(LEASE_PATH, headers=desk, json={"kind": "initiative"}).json()
    if change == "remote_input":
        assert client.post(ACTIVITY_PATH, headers=web).status_code == 204
    elif change == "edit_memory":
        edit = {"content": item.content.replace("青", "白")}
        assert client.patch("/api/memories/" + item.id, headers=web, json=edit).is_success
    else:
        body["options"] = {**options, "paused": True}
    result = client.post(PROACTIVE + "delivery", headers={**desk, LEASE: initiative["lease_id"]}, json=body)
    assert result.status_code == 409
