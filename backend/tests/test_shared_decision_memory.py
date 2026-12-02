from contextlib import closing
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core_auth import CoreCredentials
from app.main import create_app
from app.persistent_memory import PersistentMemoryStore

PATH = "/api/memories/shared-decision"
DECISION = {
    "topic": "作業机の照明",
    "choice": "琥珀色のランプ",
    "reason": "夜に本を読むときに落ち着くから",
    "approved": True,
}


@pytest.mark.parametrize("payload", [
    {key: value for key, value in DECISION.items() if key != "approved"},
    DECISION | {"approved": False},
    DECISION | {"approved": "true"},
    DECISION | {"approved": 1},
    DECISION | {"topic": "窓"},
    DECISION | {"topic": "灯" * 65},
    DECISION | {"choice": "灯" * 101},
    DECISION | {"reason": "　\n"},
    DECISION | {"reason": "灯" * 241},
    DECISION | {"image": "image-is-not-part-of-the-contract"},
    DECISION | {"transcript": "nor-is-unapproved-history"},
    DECISION | {"observation_id": "not-saved"},
])
def test_save_requires_explicit_confirmation_and_only_the_reviewed_fields(payload: dict) -> None:
    with closing(PersistentMemoryStore.in_memory()) as store, TestClient(
        create_app(settings=Settings(), persistent_memory_store=store),
    ) as client:
        assert client.post(PATH, json=payload).status_code == 422
        assert client.get("/api/memories").json()["items"] == []


def test_approved_decision_persists_as_one_dated_and_editable_memory(tmp_path) -> None:
    database = tmp_path / "isolated.sqlite3"
    registered_at = datetime(2026, 12, 1, 15, 5, tzinfo=UTC)
    with closing(PersistentMemoryStore(database, clock=lambda: registered_at)) as store, TestClient(
        create_app(settings=Settings(), persistent_memory_store=store),
    ) as client:
        created = client.post(PATH, json=DECISION)
        assert created.status_code == 200
        assert created.headers["Cache-Control"] == "no-store"
        assert created.json()["created"] is True
        item = created.json()["item"]
        assert item["content"] == (
            "一緒に決めたこと：作業机の照明。 選んだもの：琥珀色のランプ。 "
            "本人が確認した理由：夜に本を読むときに落ち着くから"
        )
        assert (item["source"], item["kind"], item["facet"], item["lineage"]) == ("manual", "episodic", "detail", [])
        assert item["timeline"]["occurred_at"] == "2026-12-01T15:05:00Z"
        assert item["timeline"]["topic"] == "作業机の照明"
        assert item["timeline"]["horizon"] == "episode"
        assert item["timeline"]["attribute"] == "shared_decision"
        repeated = client.post(PATH, json=DECISION)
        assert repeated.json() == {"created": False, "item": item}

    next_day = datetime(2026, 12, 2, 15, 5, tzinfo=UTC)
    with closing(PersistentMemoryStore(database, clock=lambda: next_day)) as store, TestClient(
        create_app(settings=Settings(), persistent_memory_store=store),
    ) as client:
        assert client.get("/api/memories").json()["items"] == [item]
        path = f"/api/memories/{item['id']}"
        changed = item["content"].replace("夜に本を読むときに落ち着くから", "壁に反射しにくかったから")
        patched = client.patch(path, json={"content": changed, "expected_revision": 1}).json()["item"]
        assert patched["content"] == changed and patched["revision"] == 2
        assert patched["timeline"] == item["timeline"]
        assert store.active()[0].content == changed
        assert client.patch(path, json={"content": item["content"], "expected_revision": 1}).status_code == 409

        disabled = client.patch(path, json={"content": changed, "expected_revision": 2, "enabled": False})
        assert disabled.status_code == 200 and disabled.json()["item"]["enabled"] is False
        assert store.active() == ()
        assert client.delete(path).json()["deleted"] is True
        assert client.get("/api/memories").json()["items"] == []


def test_repeat_click_cannot_enable_a_disabled_decision() -> None:
    with closing(PersistentMemoryStore.in_memory()) as store, TestClient(
        create_app(settings=Settings(), persistent_memory_store=store),
    ) as client:
        item = client.post(PATH, json=DECISION).json()["item"]
        path = f"/api/memories/{item['id']}"
        client.patch(path, json={"content": item["content"], "enabled": False}).raise_for_status()
        repeated = client.post(PATH, json=DECISION).json()
        assert repeated["created"] is False
        assert repeated["item"]["enabled"] is False
        assert store.active() == ()


def test_shared_core_keeps_review_write_web_scoped_but_allows_desktop_to_read() -> None:
    web_token, desktop_token = "w" * 40, "d" * 40
    web, desktop = ({"Authorization": f"Bearer {token}"} for token in (web_token, desktop_token))
    app = create_app(Settings(memory_db_path=":memory:"), core_credentials=CoreCredentials(web_token, desktop_token))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2345)) as client:
        assert client.post(PATH, json=DECISION).status_code == 401
        assert client.post(PATH, json=DECISION, headers=desktop).status_code == 403
        assert client.get("/api/memories", headers=desktop).json()["total"] == 0
        saved = client.post(PATH, json=DECISION, headers=web).json()["item"]
        assert client.get("/api/memories", headers=desktop).json()["items"] == [saved]
