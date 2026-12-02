import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.embodied_feedback import classify_wave_feedback
from app.main import create_app
from app.memory_candidates import propose_memory
from app.persistent_memory import PersistentMemoryStore

SESSION = "embodied-review-test"
EXPRESSIVE = "もう少し大きく手を振ってくれる方が好き"
RESTRAINED = "手を振るときは控えめにしてほしい"


@pytest.mark.parametrize(("message", "style"), [
    (EXPRESSIVE, "expressive"),
    ("私は、ちょっと大きめに手を振ってもらうほうが好きです！", "expressive"),
    (RESTRAINED, "restrained"),
    ("手振りは小さめの方が好み。", "restrained"),
    ("手を振る時は控えめな方が好き", "restrained"),
    ("今回は小さく手を振って", None),
    ("私は大きく手を振ってくれる方が好きじゃない", None),
    ("大きく手を振ってくれる方が好き？", None),
    ("「大きく手を振ってくれる方が好き」", None),
])
def test_only_natural_explicit_durable_wave_feedback(message: str, style: str | None) -> None:
    assert classify_wave_feedback(message) == style


def test_wave_replacement_only_suggests_active_wave_preferences() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        old, _ = store.create(RESTRAINED, facet="preference")
        store.create("説明は短めが好み", facet="preference")
        disabled, _ = store.create("手を振るときは小さくしてほしい", facet="preference")
        store.set_enabled(disabled.id, False, expected_revision=disabled.revision)
        proposal = propose_memory(EXPRESSIVE + "。", store)
        assert proposal is not None
        assert [match.id for match in proposal.matches] == [old.id]
        assert proposal.matches[0].revision == old.revision
        assert store.count() == 3

        other_preference = propose_memory("私は丁寧な説明が好きです。", store)
        assert other_preference is not None
        assert all(match.id != old.id for match in other_preference.matches)


def test_explicit_shared_events_are_preserved_as_distinct_episodes() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store:
        event = "しずくと一緒に星図を見たのが楽しかった"
        store.create("しずくと一緒に紙の月を作った", kind="episodic", facet="detail")
        proposal = propose_memory(event, store)
        assert proposal is not None
        assert (proposal.content, proposal.kind, proposal.facet) == (event, "episodic", "detail")
        assert proposal.matches == ()
        assert store.count() == 1
        for text in (
            "例えば、しずくと一緒に星図を見たのが楽しかった",
            "しずくと一緒に星図を見た？",
            "カメラが手を検出した",
            "今回は小さく手を振って",
        ):
            assert propose_memory(text, store) is None


@pytest.mark.parametrize("stream", [False, True])
def test_committed_feedback_waits_for_review_and_can_be_edited(stream: bool) -> None:
    store = PersistentMemoryStore.in_memory()
    with TestClient(create_app(Settings(), persistent_memory_store=store)) as client:
        path = "/api/dialogue/stream" if stream else "/api/dialogue"
        request = {"message": EXPRESSIVE, "session_id": SESSION}
        response = client.post(path, json=request)
        assert response.status_code == 200
        data = json.loads(response.text.splitlines()[-1])["response"] if stream else response.json()
        assert data["memory_candidate"] is None

        response = client.post(path, json={**request, "suggest_memory": True})
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()] if stream else []
        if stream:
            assert all("memory_candidate" not in event for event in events[:-1])
        data = events[-1]["response"] if stream else response.json()
        review = data["memory_candidate"]
        assert review["content"] == EXPRESSIVE
        assert data["saved_memory"] is None
        assert store.count() == 0

        saved = client.post("/api/memories", json={
            "content": RESTRAINED, "kind": review["kind"], "facet": review["facet"],
        })
        assert saved.status_code == 200
        row = saved.json()["item"]
        assert (row["content"], row["facet"], row["enabled"]) == (RESTRAINED, "preference", True)
        assert store.count() == 1
