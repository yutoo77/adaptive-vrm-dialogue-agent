"""Exercise real FastAPI and NDJSON using isolated, synthetic browser acknowledgments."""

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore


@pytest.fixture
def api():
    with closing(PersistentMemoryStore.in_memory()) as store, TestClient(create_app(
        Settings(provider="mock"), persistent_memory_store=store,
    )) as client:
        yield client, store


def _turn(client, session: str, message: str, **choices):
    response = client.post("/api/dialogue/stream", json={
        "session_id": session, "message": message, "use_persistent_memory": True,
        "auto_learn_behavior": True, "speech_cadence": True, "speech_rate_adaptation": True,
        **choices,
    })
    response.raise_for_status()
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1]["type"] == "complete"
    pacing = next((event for event in events if event["type"] == "turn_pacing"), {})
    return events[-1]["response"], pacing.get("gap_ms", 0)


def _presentation(client, session: str, turn: dict, **report):
    return client.post(
        f"/api/dialogue/sessions/{session}/experience-reflection/{turn['request_id']}/presentation",
        json=report,
    )


def _behavior(client, session: str, **command):
    path = f"/api/dialogue/sessions/{session}/behavior-reflection"
    response = client.post(path, json=command) if command else client.get(path)
    response.raise_for_status()
    return response.json()


def _complete_two_segments(client, session: str, turn: dict, gap: int) -> None:
    for index in range(2):
        started = {"speech": "started", "segment": index, "rate_percent": 96}
        if index and gap:
            started["cadence_wait_ms"] = gap
        assert _presentation(client, session, turn, **started).status_code == 204
        assert _presentation(client, session, turn, speech="completed", segment=index).status_code == 204


def test_late_and_reset_receipts_are_distinct_from_a_current_report(api):
    client, store = api
    home, other = "presentation-home-alpha", "presentation-other-bravo"
    baseline, _ = _turn(client, home, "相談：架空の展示の順番を考えたい。")
    assert _presentation(client, home, baseline, speech="started", segment=0, rate_percent=96).status_code == 204
    # A late network body cannot retroactively become proof for completed feedback.
    current, _ = _turn(client, home, "さっきの話速は少し速すぎた。")
    assert not store.behavior.evidence()
    superseded = _presentation(client, home, baseline, speech="completed", segment=0)
    assert superseded.status_code == 404
    assert superseded.json()["detail"] == "experience_presentation_turn_superseded"
    assert not store.behavior.evidence()
    assert _presentation(client, home, current, displayed=True).status_code == 204
    _turn(client, other, "相談：別の合成場面です。")
    foreign = _presentation(client, other, current, displayed=True)
    assert foreign.status_code == 404 and foreign.json()["detail"] == "experience_presentation_turn_not_found"

    _behavior(client, home, action="pause_automatic")
    paused = _presentation(client, home, current, speech="completed", segment=0)
    assert paused.status_code == 404 and paused.json()["detail"] == "experience_presentation_tracking_stopped"
    assert client.delete(f"/api/dialogue/sessions/{home}").status_code == 200
    old_session = _presentation(client, home, current, displayed=True)
    assert old_session.status_code == 404 and old_session.json()["detail"] == "experience_presentation_session_inactive"
    new, _ = _turn(client, home, "相談：ここから新しい合成の会話。")
    assert _presentation(client, home, new, displayed=True).status_code == 204
    absent = _presentation(client, home, current, displayed=True)
    assert absent.status_code == 404 and absent.json()["detail"] == "experience_presentation_turn_not_found"


def test_independent_confirmed_evaluations_change_next_reply_cadence_and_rollback(api):
    client, store = api
    direction = "相談：架空の標本展を二文で一緒に考えて。"
    # First: two independent, actually delivered short/no-additional-gap replies.
    for index, session in enumerate(("cadence-feedback-one", "cadence-feedback-two")):
        prior, gap = _turn(client, session, direction)
        assert gap == 0
        _complete_two_segments(client, session, prior, gap)
        _turn(client, session, "さっきの文間は短すぎた。")
        assert len(store.behavior.evidence()) == index + 1
        if index == 0:
            assert not _behavior(client, session)["policies"]
    check = "cadence-check-next-response"
    assert _turn(client, check, direction)[1] == 180
    assert _turn(client, check, "学習：架空の実験の仕組みを教えて。")[1] == 0
    previous, = [row for row in _behavior(client, check)["policies"] if row["enabled"]]
    assert previous["automatic"] and previous["facet"] == "cadence" and previous["scene"] == "consultation"

    # Now the opposite reaction is about the actually applied 180-ms spacing, not the old baseline.
    for session in ("cadence-correction-one", "cadence-correction-two"):
        prior, gap = _turn(client, session, direction)
        assert gap == 180
        _complete_two_segments(client, session, prior, gap)
        _turn(client, session, "さっきの文間は長すぎた。")
    current, = [row for row in _behavior(client, check)["policies"] if row["enabled"]]
    assert current["id"] != previous["id"] and current["has_previous"]
    assert _turn(client, check, direction)[1] == 0
    reverted = _behavior(client, check, action="rollback", target_id=current["id"])
    assert [row["id"] for row in reverted["policies"] if row["enabled"]] == [previous["id"]]
    assert _turn(client, "cadence-check-after-undo", direction)[1] == 180


def test_local_ongoing_preference_temporal_scene_does_not_leak_to_other_scenes(api):
    client, store = api
    owner = "local-explicit-scope-owner"
    _turn(client, owner, "これから学習するときは文の間を少し空けてほしい。", auto_learn_adaptation=True)
    saved, = store.active()
    assert saved.adaptation is not None
    rule, = saved.adaptation.guidance
    assert (rule.scene, rule.mode) == ("learning", "brief_pause")
    other = "local-explicit-scope-check"
    assert _turn(client, other, "学習：架空の実験を続けよう。")[1] == 180
    assert _turn(client, other, "相談：架空の展示を一緒に考えて。")[1] == 0
