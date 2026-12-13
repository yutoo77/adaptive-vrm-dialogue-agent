import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from app.config import Settings
from app.learning_consent import (
    LearningConsentConflict,
    LearningConsentStore,
    LearningConsentUnavailable,
    LearningConsentUpdate,
    learning_scope,
)


def change(purpose, allowed, revision):
    return LearningConsentUpdate(purpose=purpose, allowed=allowed, expected_revision=revision)


def test_server_persists_each_explicit_grant_and_blocks_stale_or_missing_revisions(tmp_path: Path) -> None:
    database = str(tmp_path / "outbound-learning.sqlite3")
    scopes = {"memory": "memory-scope-a", "adaptation": "adaptation-scope-a"}
    store = LearningConsentStore(database, scopes)
    before = store.read()
    assert not before.memory.allowed and not before.adaptation.allowed
    assert before.memory.available and before.adaptation.available
    granted, modified = store.update(change("memory", True, before.memory.revision))
    assert modified and granted.memory.allowed and not granted.adaptation.allowed
    assert granted.adaptation == before.adaptation
    assert not store.authorize("memory", None)
    assert not store.authorize("memory", before.memory.revision)
    assert not store.authorize("adaptation", granted.memory.revision)
    assert store.authorize("memory", granted.memory.revision)
    store.close()

    reopened = LearningConsentStore(database, scopes)
    second = LearningConsentStore(database, scopes)
    try:
        assert reopened.read() == granted == second.read()
        withdrawn, modified = reopened.update(change("memory", False, granted.memory.revision))
        assert modified and not withdrawn.memory.allowed
        assert not second.authorize("memory", granted.memory.revision)
        with pytest.raises(LearningConsentConflict):
            second.update(change("memory", True, granted.memory.revision))
        renewed, modified = second.update(change("memory", True, withdrawn.memory.revision))
        assert modified and reopened.authorize("memory", renewed.memory.revision)
        assert not reopened.authorize("memory", granted.memory.revision)
    finally:
        reopened.close()
        second.close()


def test_material_scope_change_does_not_reinstate_an_earlier_grant(tmp_path: Path) -> None:
    database = str(tmp_path / "outbound-learning.sqlite3")
    store = LearningConsentStore(database, {"memory": "scope-before", "adaptation": None})
    initial = store.read()
    with pytest.raises(LearningConsentUnavailable):
        store.update(change("adaptation", True, initial.adaptation.revision))
    granted, _ = store.update(change("memory", True, initial.memory.revision))
    store.close()
    unavailable = LearningConsentStore(database, {"memory": None, "adaptation": None})
    assert not unavailable.read().memory.available and not unavailable.read().memory.allowed
    unavailable.close()
    restored = LearningConsentStore(database, {"memory": "scope-before", "adaptation": None})
    try:
        assert restored.read().memory.available and not restored.read().memory.allowed
        assert not restored.authorize("memory", granted.memory.revision)
    finally:
        restored.close()


def test_scope_pins_destination_models_and_purpose_without_retaining_secret_rotation() -> None:
    before = Settings(
        openai_organization_id="synthetic-org", openai_project_id="synthetic-project", openai_api_key="one",
    )
    rotated = replace(before, openai_api_key="two")
    moved = replace(before, openai_project_id="other-project")
    initial = learning_scope(before, "memory", ("first-stage", "verification-stage"))
    assert initial == learning_scope(rotated, "memory", ("first-stage", "verification-stage"))
    assert initial != learning_scope(moved, "memory", ("first-stage", "verification-stage"))
    assert initial != learning_scope(before, "adaptation", ("first-stage", "verification-stage"))
    assert initial != learning_scope(before, "memory", ("verification-stage", "first-stage"))


def test_previous_sqlite_schema_keeps_existing_grants_and_adds_one_default_off(tmp_path: Path) -> None:
    path = str(tmp_path / "previous.sqlite3")
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE outbound_learning_consent ("
            "purpose TEXT PRIMARY KEY CHECK (purpose IN ('memory','adaptation')), scope TEXT, "
            "allowed INTEGER NOT NULL CHECK (allowed IN (0,1)), revision TEXT NOT NULL)"
        )
        db.executemany("INSERT INTO outbound_learning_consent VALUES (?, ?, ?, ?)", (
            ("memory", "memory-scope", 1, "a" * 32), ("adaptation", "adaptation-scope", 0, "b" * 32),
        ))
    first = LearningConsentStore(path, {
        "memory": "memory-scope", "adaptation": "adaptation-scope", "shared_experience_dialogue": "new-project",
    })
    before = first.read()
    assert before.memory.allowed and before.memory.revision == "a" * 32
    assert not before.adaptation.allowed and before.adaptation.revision == "b" * 32
    assert before.shared_experience_dialogue.available and not before.shared_experience_dialogue.allowed
    assert first.active_revision("shared_experience_dialogue") is None
    enabled, _ = first.update(change("shared_experience_dialogue", True, before.shared_experience_dialogue.revision))
    first.close()
    reopened = LearningConsentStore(path, {
        "memory": "memory-scope", "adaptation": "adaptation-scope", "shared_experience_dialogue": "new-project",
    })
    try:
        assert reopened.read() == enabled
        assert reopened.active_revision("shared_experience_dialogue") == enabled.shared_experience_dialogue.revision
    finally:
        reopened.close()
