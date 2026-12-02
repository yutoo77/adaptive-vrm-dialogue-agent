import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app import core_speech_lease
from app.config import Settings
from app.core_auth import CoreCredentials
from app.main import create_app

CORE = "/api/core/status"
LEASE = core_speech_lease.CORE_SPEECH_LEASE_PATH
ACTIVITY = core_speech_lease.CORE_SPEECH_ACTIVITY_PATH
TTL_MS = core_speech_lease.SPEECH_LEASE_TTL_MS
TTL_S = TTL_MS / 1_000
WEB = {"Authorization": "Bearer " + "w" * 40}
DESKTOP = {"Authorization": "Bearer " + "d" * 40}
PIN = "X-Adaptive-Expected-Instance"
LEASE_HEADER = "X-Adaptive-Speech-Lease"


@pytest.fixture()
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(core_speech_lease, "monotonic", lambda: now[0])

    def advance(seconds):
        now[0] += seconds

    return advance


def app():
    return create_app(Settings(memory_db_path=":memory:"), core_credentials=CoreCredentials("w" * 40, "d" * 40))


def client_for(core):
    return TestClient(core, base_url="http://127.0.0.1", client=("127.0.0.1", 2345))


def pin(client, headers):
    status = client.get(CORE, headers=headers)
    assert status.json()["protocol"] == 1
    assert core_speech_lease.CORE_SPEECH_LEASE_CAPABILITY in status.json()["capabilities"]
    return {**headers, PIN: status.json()["instance"]}


def post(client, headers, kind="manual"):
    return client.post(LEASE, headers=headers, json={"kind": kind})


def renew(client, headers, lease):
    return client.patch(LEASE, headers=headers, json={"lease_id": lease})


def release(client, headers, lease):
    return client.delete(LEASE, headers={**headers, LEASE_HEADER: lease})


def test_lease_is_bound_to_local_auth_and_instance(clock):
    with TestClient(create_app(Settings(memory_db_path=":memory:"))) as unconfigured:
        assert post(unconfigured, WEB).status_code == 404
        assert unconfigured.post(ACTIVITY).status_code == 404

    with client_for(app()) as client:
        assert post(client, {}).status_code == 401
        assert client.post(ACTIVITY).status_code == 401
        for identity in (WEB, DESKTOP):
            assert post(client, identity).status_code == 428
            assert post(client, {**identity, PIN: "other"}).json()["detail"] == "core_instance_changed"
            assert client.post(ACTIVITY, headers=identity).status_code == 428
            assert client.post(ACTIVITY, headers={**identity, PIN: "other"}).status_code == 409
        web = pin(client, WEB)
        desktop = pin(client, DESKTOP)
        assert post(client, {**desktop, "Origin": "http://external.invalid"}).status_code == 403
        assert post(client, desktop, "invalid").status_code == 422
        assert client.post(LEASE, json={"kind": "manual", "role": "web"}, headers=desktop).status_code == 422
        assert client.post(ACTIVITY, headers=desktop, json={}).status_code == 400
        assert client.get(ACTIVITY, headers=desktop).status_code == 403
        assert client.get("/api/vision/status", headers=desktop).status_code == 403
        assert client.post("/api/proactive/claim", headers=desktop, json={}).status_code == 403
        assert post(client, web).json()["detail"] == "speech_lease_starting"
        clock(TTL_S)
        granted = post(client, desktop)
        assert granted.status_code == 200
        assert granted.headers["Cache-Control"] == "no-store"
        assert granted.json()["ttl_ms"] == TTL_MS


def test_manual_claim_interrupts_initiative_without_overlapping(clock):
    with client_for(app()) as client:
        web, desktop = pin(client, WEB), pin(client, DESKTOP)
        clock(TTL_S)
        previous = post(client, web, "initiative").json()["lease_id"]
        assert renew(client, desktop, previous).json()["detail"] == "speech_lease_lost"
        assert release(client, desktop, previous).status_code == 204
        assert post(client, desktop).json()["detail"] == "speech_lease_busy"
        assert renew(client, web, previous).json()["detail"] == "speech_lease_interrupted"
        assert post(client, desktop).json()["detail"] == "speech_lease_busy"

        assert release(client, web, previous).status_code == 204
        assert post(client, web, "initiative").json()["detail"] == "speech_lease_busy"
        granted = post(client, desktop).json()["lease_id"]
        assert release(client, web, previous).status_code == 204
        assert release(client, desktop, previous).status_code == 204
        assert renew(client, desktop, granted).is_success
        assert post(client, web).json()["detail"] == "speech_lease_busy"


def test_manual_activity_suppresses_initiative_without_stopping_manual_or_stealing(clock):
    with client_for(app()) as client:
        web, desktop = pin(client, WEB), pin(client, DESKTOP)
        clock(TTL_S)
        active = post(client, desktop, "initiative").json()["lease_id"]
        # The stale marker cannot change the policy or the old owner's lease.
        assert client.post(ACTIVITY, headers={**web, PIN: "previous"}).status_code == 409
        assert renew(client, desktop, active).is_success
        assert client.post(ACTIVITY, headers=web).status_code == 204
        assert renew(client, desktop, active).json()["detail"] == "speech_lease_interrupted"
        assert post(client, web).json()["detail"] == "speech_lease_busy"
        assert release(client, desktop, active).status_code == 204
        assert post(client, desktop, "initiative").json()["detail"] == "speech_lease_busy"
        manual = post(client, web).json()["lease_id"]
        assert client.post(ACTIVITY, headers=desktop).status_code == 204
        assert renew(client, web, manual).is_success
        assert release(client, web, manual).status_code == 204
        clock(5)
        assert post(client, desktop, "initiative").is_success


def test_expiry_and_restart_reject_late_requests(clock):
    with client_for(app()) as client:
        prior = pin(client, WEB)
        clock(TTL_S)
        old_lease = post(client, prior).json()["lease_id"]
        clock(TTL_S - 1)
        assert renew(client, prior, old_lease).is_success
        clock(2)
        assert post(client, pin(client, DESKTOP)).status_code == 409  # Renew extended the lease.
        clock(TTL_S)
        assert renew(client, prior, old_lease).json()["detail"] == "speech_lease_lost"
        last_lease = post(client, prior).json()["lease_id"]
        with client_for(app()) as restarted:
            current = pin(restarted, DESKTOP)
            assert renew(restarted, prior, last_lease).json()["detail"] == "core_instance_changed"
            assert release(restarted, prior, last_lease).status_code == 409
            assert post(restarted, current).json()["detail"] == "speech_lease_starting"
            clock(TTL_S)
            assert post(restarted, current).is_success


def test_quarantine_begins_on_lifespan_start_not_construction(clock):
    core = app()
    clock(60)
    with client_for(core) as client:
        web = pin(client, WEB)
        early = post(client, web)
        assert early.json()["detail"] == "speech_lease_starting"
        assert early.headers["Retry-After"] == str(TTL_MS // 1_000)
        clock(TTL_S)
        assert post(client, web).is_success


@pytest.mark.parametrize(("first", "second"), ((WEB, DESKTOP), (WEB, WEB), (DESKTOP, DESKTOP)))
def test_concurrent_clients_never_receive_two_leases(clock, first, second):
    async def check():
        core = app()
        transport = httpx.ASGITransport(app=core, client=("127.0.0.1", 2345))
        async with core.router.lifespan_context(core), httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1",
        ) as client:
            clock(TTL_S)
            instance = (await client.get(CORE, headers=WEB)).json()["instance"]
            calls = await asyncio.gather(*(
                client.post(LEASE, headers={**identity, PIN: instance}, json={"kind": "manual"})
                for identity in (first, second)
            ))
            assert sorted(response.status_code for response in calls) == [200, 409]

    asyncio.run(check())
