"""Opt-in behavioral evidence: categorical receipts, never ordinary dialogue."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hmac import digest
from typing import TYPE_CHECKING
from uuid import uuid4

from app.behavior_learning import BehaviorEvidence, BehaviorTarget

if TYPE_CHECKING:
    from threading import RLock


@dataclass(frozen=True, slots=True)
class SavedBehaviorPolicy:
    id: str
    target: BehaviorTarget
    step: int
    previous_id: str | None
    enabled: bool
    eligible: bool


class BehaviorStore:
    def __init__(self, connection: sqlite3.Connection, lock: RLock, now: Callable[[], str]) -> None:
        self._db, self._lock, self._now = connection, lock, now
        for statement in (
            """CREATE TABLE IF NOT EXISTS behavior_evidence (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL, created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS behavior_policies (
                memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
                target TEXT NOT NULL, step INTEGER NOT NULL CHECK(step BETWEEN 0 AND 2),
                previous_id TEXT, valid INTEGER NOT NULL DEFAULT 1 CHECK(valid IN (0,1)),
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS behavior_policy_evidence (
                memory_id TEXT NOT NULL REFERENCES behavior_policies(memory_id) ON DELETE CASCADE,
                evidence_id TEXT NOT NULL REFERENCES behavior_evidence(id) ON DELETE RESTRICT,
                PRIMARY KEY(memory_id, evidence_id)
            )""",
            "CREATE INDEX IF NOT EXISTS behavior_policy_evidence_id_idx ON behavior_policy_evidence(evidence_id)",
            """CREATE TABLE IF NOT EXISTS behavior_epochs (
                target TEXT PRIMARY KEY, through_seq INTEGER NOT NULL, version INTEGER NOT NULL
            )""",
            "CREATE TABLE IF NOT EXISTS behavior_local (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS behavior_dismissed (id TEXT PRIMARY KEY)",
        ):
            self._db.execute(statement)
        self._db.execute("INSERT OR IGNORE INTO behavior_local VALUES ('salt', ?)", (uuid4().hex,))
        self._db.execute("INSERT OR IGNORE INTO behavior_local VALUES ('reset', '0')")
        if "version" not in {row["name"] for row in self._db.execute("PRAGMA table_info(behavior_epochs)")}:
            self._db.execute("ALTER TABLE behavior_epochs ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
        self._salt = self._db.execute("SELECT value FROM behavior_local WHERE key='salt'").fetchone()[0]

    def pseudonym(self, session_id: str) -> str:
        return digest(bytes.fromhex(self._salt), session_id.encode(), "sha256").hex()[:32]

    def epoch(self, target: BehaviorTarget) -> tuple[int, int]:
        with self._lock:
            row = self._db.execute(
                "SELECT version FROM behavior_epochs WHERE target=?", (target.model_dump_json(),),
            ).fetchone()
            reset = self._db.execute("SELECT value FROM behavior_local WHERE key='reset'").fetchone()[0]
        return int(reset), int(row[0]) if row else 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        # Store and approver share one connection. Acquire a write transaction before validating
        # the evidence or changing two policy versions, including cross-process writes.
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            yield

    def evidence(self, *, after: BehaviorTarget | None = None) -> tuple[BehaviorEvidence, ...]:
        with self._lock:
            rows = self._db.execute("""
                SELECT payload FROM behavior_evidence
                WHERE seq > coalesce((SELECT through_seq FROM behavior_epochs WHERE target=?), 0) ORDER BY seq
            """, (after.model_dump_json() if after else "",)).fetchall()
        return tuple(BehaviorEvidence.model_validate_json(row["payload"]) for row in rows)

    def save(self, item: BehaviorEvidence, *, epoch: tuple[int, int]) -> None:
        with self.transaction():
            if epoch != self.epoch(item.target):
                raise ValueError("behavior_observation_stale")
            if self._db.execute("SELECT 1 FROM behavior_evidence WHERE id=?", (item.ref.id,)).fetchone():
                return
            if self._db.execute("SELECT COUNT(*) FROM behavior_evidence").fetchone()[0] >= 96:
                raise ValueError("behavior_evidence_limit")
            self._db.execute(
                "INSERT INTO behavior_evidence (id, payload, created_at) VALUES (?, ?, ?)",
                (item.ref.id, item.model_dump_json(), self._now()),
            )

    def advance(self, target: BehaviorTarget) -> None:
        self._db.execute("""
            INSERT INTO behavior_epochs (target, through_seq, version)
            VALUES (?, coalesce((SELECT max(seq) FROM behavior_evidence), 0), 1)
            ON CONFLICT(target) DO UPDATE SET
                through_seq=max(through_seq, excluded.through_seq), version=version+1
        """, (target.model_dump_json(),))

    def policies(self) -> tuple[SavedBehaviorPolicy, ...]:
        with self._lock:
            rows = self._db.execute("""
                SELECT p.*, m.enabled, m.adaptation_json, m.content, m.revision
                FROM behavior_policies p JOIN memories m ON m.id = p.memory_id
                ORDER BY p.created_at DESC, p.rowid DESC
            """).fetchall()
        return tuple(SavedBehaviorPolicy(
            row["memory_id"], BehaviorTarget.model_validate_json(row["target"]),
            row["step"], row["previous_id"], bool(row["enabled"] and row["valid"] and row["adaptation_json"]),
            bool(row["valid"] and row["adaptation_json"]),
        ) for row in rows)

    def disable(self, memory_id: str) -> None:
        self._db.execute(
            "UPDATE memories SET enabled=0, revision=revision+1, updated_at=? WHERE id=? AND enabled=1",
            (self._now(), memory_id),
        )

    def add_policy(
        self, memory_id: str, target: BehaviorTarget, step: int, previous_id: str | None, evidence_ids: tuple[str, ...],
    ) -> None:
        if previous_id:
            self.disable(previous_id)
        self._db.execute(
            "INSERT INTO behavior_policies VALUES (?, ?, ?, ?, 1, ?)",
            (memory_id, target.model_dump_json(), step, previous_id, self._now()),
        )
        self._db.executemany(
            "INSERT INTO behavior_policy_evidence VALUES (?, ?)", ((memory_id, item) for item in evidence_ids),
        )
        self.advance(target)

    def rollback(self, memory_id: str) -> None:
        with self.transaction():
            rows = {row.id: row for row in self.policies()}
            item = rows.get(memory_id)
            if item is None or not item.enabled:
                raise ValueError("behavior_policy_stale")
            self.disable(memory_id)
            self._db.execute("UPDATE behavior_policies SET valid=0 WHERE memory_id=?", (memory_id,))
            self.advance(item.target)
            previous = rows.get(item.previous_id or "")
            if previous and previous.eligible and previous.target == item.target:
                self._db.execute(
                    "UPDATE memories SET enabled=1, revision=revision+1, updated_at=? WHERE id=?",
                    (self._now(), previous.id),
                )

    def delete(self, evidence_id: str) -> None:
        with self.transaction():
            if not self._db.execute("SELECT 1 FROM behavior_evidence WHERE id=?", (evidence_id,)).fetchone():
                raise ValueError("behavior_evidence_stale")
            affected = self._db.execute("""
                WITH RECURSIVE invalid(memory_id) AS (
                    SELECT memory_id FROM behavior_policy_evidence WHERE evidence_id=?
                    UNION
                    SELECT p.memory_id FROM behavior_policies p JOIN invalid t ON p.previous_id=t.memory_id
                )
                SELECT memory_id FROM invalid
            """, (evidence_id,)).fetchall()
            for row in affected:
                policy_id = str(row["memory_id"])
                self.disable(policy_id)
                self._db.execute("UPDATE behavior_policies SET valid=0 WHERE memory_id=?", (policy_id,))
            affected_ids = {str(row["memory_id"]) for row in affected}
            for policy in self.policies():
                if policy.id in affected_ids:
                    self.advance(policy.target)
            self._db.execute("DELETE FROM behavior_policy_evidence WHERE evidence_id=?", (evidence_id,))
            self._db.execute("DELETE FROM behavior_evidence WHERE id=?", (evidence_id,))

    def contains_policy(self, memory_id: str) -> bool:
        return self._db.execute(
            "SELECT 1 FROM behavior_policies WHERE memory_id=?", (memory_id,),
        ).fetchone() is not None

    def dismiss(self, review_id: str) -> None:
        with self.transaction():
            self._db.execute("INSERT OR IGNORE INTO behavior_dismissed VALUES (?)", (review_id,))
            self._db.execute("""
                DELETE FROM behavior_dismissed WHERE rowid IN (
                    SELECT rowid FROM behavior_dismissed ORDER BY rowid DESC LIMIT -1 OFFSET 128
                )
            """)

    def dismissed(self) -> frozenset[str]:
        with self._lock:
            return frozenset(row[0] for row in self._db.execute("SELECT id FROM behavior_dismissed").fetchall())

    def clear(self) -> None:
        self._db.execute("DELETE FROM behavior_policies")
        self._db.execute("DELETE FROM behavior_evidence")
        self._db.execute("DELETE FROM behavior_epochs")
        self._db.execute("DELETE FROM behavior_dismissed")
        self._db.execute("UPDATE behavior_local SET value=CAST(value AS INTEGER)+1 WHERE key='reset'")


def behavior_evidence_fields(item: BehaviorEvidence) -> dict[str, str | int | None]:
    direction = {"less": "less", "more": "more", "keep": "keep"}[item.direction]
    return {"id": item.ref.id, "scene": item.target.scene, "facet": item.target.axis,
            "observed": str(item.observed_step), "valuation": direction}


def canonical_behavior_hash(item: dict[str, str | int | None]) -> str:
    from hashlib import sha256

    return sha256(json.dumps(item, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
