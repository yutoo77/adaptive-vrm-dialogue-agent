"""Opt-in behavioral evidence: categorical receipts, never ordinary dialogue."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from hmac import digest
from typing import TYPE_CHECKING
from uuid import uuid4

from app.adaptive_contract import ApprovedAdaptation, PreferenceSlot, Scene
from app.behavior_learning import MAX_BEHAVIOR_EVIDENCE, BehaviorAxis, BehaviorEvidence, BehaviorTarget
from app.conversation import MemoryDependency

if TYPE_CHECKING:
    from threading import RLock

_AUTOMATIC_EVIDENCE_DAYS = 90
_BEHAVIOR_SCENES: tuple[Scene, ...] = ("general", "casual", "consultation", "learning", "development")
PreferenceStamp = tuple[int, dict[PreferenceSlot, int]]


@dataclass(frozen=True, slots=True)
class PreferenceAdmission:
    owner: PreferenceStamp
    dialogue_order: int


PreferenceGuard = tuple[PreferenceSlot, PreferenceStamp | PreferenceAdmission]


def unchanged_preference(target: PreferenceSlot, before: PreferenceStamp, after: PreferenceStamp) -> bool:
    if before[0] != after[0]:
        return False
    scene, axis = target
    old, new = before[1], after[1]
    return all(
        old.get(slot) == new.get(slot) for slot in old.keys() | new.keys()
        if slot[1] == axis and (slot[0] == scene or "general" in {scene, slot[0]})
    )


@dataclass(frozen=True, slots=True)
class SavedBehaviorPolicy:
    id: str
    target: BehaviorTarget
    step: int
    previous_id: str | None
    enabled: bool
    eligible: bool
    automatic: bool

    def restore_target(self, rows: dict[str, SavedBehaviorPolicy]) -> SavedBehaviorPolicy | None:
        """Preview and commit follow the same link, rechecked in the write transaction."""
        previous = rows.get(self.previous_id or "")
        if self.enabled and previous and previous.eligible and previous.target == self.target:
            return previous
        return None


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
                created_at TEXT NOT NULL, automatic INTEGER NOT NULL DEFAULT 0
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
            """CREATE TABLE IF NOT EXISTS owner_preference_epochs (
                scene TEXT NOT NULL, axis TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(scene, axis)
            )""",
            """CREATE TABLE IF NOT EXISTS dialogue_preference_orders (
                scene TEXT NOT NULL, axis TEXT NOT NULL, dialogue_order INTEGER NOT NULL, PRIMARY KEY(scene, axis)
            )""",
            "CREATE TABLE IF NOT EXISTS behavior_local (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS behavior_dismissed (id TEXT PRIMARY KEY)",
        ):
            self._db.execute(statement)
        self._db.execute("INSERT OR IGNORE INTO behavior_local VALUES ('salt', ?)", (uuid4().hex,))
        self._db.execute("INSERT OR IGNORE INTO behavior_local VALUES ('reset', '0')")
        self._db.execute("INSERT OR IGNORE INTO behavior_local VALUES ('preference_order', '0')")
        if "version" not in {row["name"] for row in self._db.execute("PRAGMA table_info(behavior_epochs)")}:
            self._db.execute("ALTER TABLE behavior_epochs ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
        if "automatic" not in {row["name"] for row in self._db.execute("PRAGMA table_info(behavior_policies)")}:
            self._db.execute("ALTER TABLE behavior_policies ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0")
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

    def epochs(self, targets: tuple[BehaviorTarget, ...]) -> dict[BehaviorTarget, tuple[int, int]]:
        if not targets:
            return {}
        keys = {target: target.model_dump_json() for target in targets}
        params = ", ".join("?" for _ in keys)
        # A single read gets one consistent snapshot of both the reset
        # generation and the targeted revisions, including across processes.
        with self._lock:
            rows = self._db.execute(
                "SELECT key AS target, CAST(value AS INTEGER) AS version FROM behavior_local WHERE key='reset'"
                f" UNION ALL SELECT target, version FROM behavior_epochs WHERE target IN ({params})",
                tuple(keys.values()),
            ).fetchall()
        versions = {row["target"]: row["version"] for row in rows}
        return {target: (versions["reset"], versions.get(key, 0)) for target, key in keys.items()}

    def preference_stamp(self) -> PreferenceStamp:
        """Read an atomic reset + typed slot snapshot without retaining any memory content or IDs."""
        with self._lock:
            rows = self._db.execute(
                "SELECT '' AS scene, '' AS axis, CAST(value AS INTEGER) AS version "
                "FROM behavior_local WHERE key='reset' "
                "UNION ALL SELECT scene, axis, version FROM owner_preference_epochs",
            ).fetchall()
        versions = {(row["scene"], row["axis"]): row["version"] for row in rows}
        return versions.pop(("", "")), versions

    def admit_preference(self) -> PreferenceAdmission:
        """Bound the owner revision and dialogue order before starting asynchronous work."""
        with self.transaction():
            row = self._db.execute(
                "UPDATE behavior_local SET value=CAST(value AS INTEGER)+1 WHERE key='preference_order' RETURNING value",
            ).fetchone()
            return PreferenceAdmission(self.preference_stamp(), int(row[0]))

    def preference_allows(self, guard: PreferenceGuard) -> bool:
        slot, expected = guard
        with self._lock:
            owner = expected.owner if isinstance(expected, PreferenceAdmission) else expected
            if not unchanged_preference(slot, owner, self.preference_stamp()):
                return False
            if not isinstance(expected, PreferenceAdmission):
                return True
            row = self._db.execute(
                "SELECT dialogue_order FROM dialogue_preference_orders WHERE scene=? AND axis=?", slot,
            ).fetchone()
            return row is None or row[0] < expected.dialogue_order

    def record_preference_order(self, slot: PreferenceSlot, admission: PreferenceAdmission) -> None:
        if not self._db.in_transaction:
            raise RuntimeError("Validated dialogue order must commit with the preference decision.")
        # The same slot's older dialogue must never undo this decision, even
        # when it finishes later. Do not advance the manual owner revision:
        # a later admitted, validated wish still has authority to replace it.
        self._db.execute(
            "INSERT INTO dialogue_preference_orders (scene, axis, dialogue_order) VALUES (?, ?, ?) "
            "ON CONFLICT (scene, axis) DO UPDATE SET dialogue_order=max(dialogue_order, excluded.dialogue_order)",
            (*slot, admission.dialogue_order),
        )

    def advance_owner_preferences(self, slots: set[PreferenceSlot]) -> None:
        if not slots:
            return
        if not self._db.in_transaction:
            raise RuntimeError("Preference revisions must commit with the owner write.")
        # The closed scene/axis contract bounds this table; the row has no per-memory data.
        self._db.executemany(
            "INSERT INTO owner_preference_epochs VALUES (?, ?, 1) "
            "ON CONFLICT (scene, axis) DO UPDATE SET version=version+1",
            sorted(slots),
        )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        # Store and approver share one connection. Acquire a write transaction before validating
        # the evidence or changing two policy versions, including cross-process writes.
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            yield

    def _cutoff(self) -> str:
        return (datetime.fromisoformat(self._now()) - timedelta(days=_AUTOMATIC_EVIDENCE_DAYS)).isoformat(
            timespec="seconds",
        )

    def evidence(self, *, after: BehaviorTarget | None = None, recent: bool = False) -> tuple[BehaviorEvidence, ...]:
        with self._lock:
            cutoff = self._cutoff() if recent else None
            rows = self._db.execute("""
                SELECT payload FROM behavior_evidence
                WHERE seq > coalesce((SELECT through_seq FROM behavior_epochs WHERE target=?), 0)
                  AND (? IS NULL OR created_at > ?) ORDER BY seq
            """, (after.model_dump_json() if after else "", cutoff, cutoff)).fetchall()
        return tuple(BehaviorEvidence.model_validate_json(row["payload"]) for row in rows)

    def save(self, item: BehaviorEvidence, *, epoch: tuple[int, int]) -> bool:
        with self.transaction():
            if epoch != self.epoch(item.target):
                raise ValueError("behavior_observation_stale")
            if self._db.execute("SELECT 1 FROM behavior_evidence WHERE id=?", (item.ref.id,)).fetchone():
                return False
            count = self._db.execute("SELECT COUNT(*) FROM behavior_evidence").fetchone()[0]
            if count >= MAX_BEHAVIOR_EVIDENCE and not (item.automatic and self._retire_unused_evidence()):
                raise ValueError("behavior_evidence_limit")
            self._db.execute(
                "INSERT INTO behavior_evidence (id, payload, created_at) VALUES (?, ?, ?)",
                (item.ref.id, item.model_dump_json(), self._now()),
            )
            return True

    def _retire_unused_evidence(self) -> bool:
        # Do not evict owner-saved evidence, policy lineage, or fresh
        # counterexamples from the current comparison window.
        epochs = {row["target"]: row["through_seq"] for row in self._db.execute(
            "SELECT target, through_seq FROM behavior_epochs",
        )}
        cutoff = self._cutoff()
        rows = self._db.execute("""
            SELECT e.id, e.seq, e.payload, e.created_at FROM behavior_evidence e
            WHERE NOT EXISTS (SELECT 1 FROM behavior_policy_evidence p WHERE p.evidence_id=e.id)
            ORDER BY seq
        """)
        for row in rows:
            item = BehaviorEvidence.model_validate_json(row["payload"])
            if item.automatic and (row["created_at"] <= cutoff or row["seq"] <= epochs.get(
                item.target.model_dump_json(), 0,
            )):
                self._db.execute("DELETE FROM behavior_evidence WHERE id=?", (row["id"],))
                return True
        return False

    def advance(self, target: BehaviorTarget, *, consume: bool = True) -> None:
        self._db.execute("""
            INSERT INTO behavior_epochs (target, through_seq, version)
            VALUES (?, CASE WHEN ? THEN coalesce((SELECT max(seq) FROM behavior_evidence), 0) ELSE 0 END, 1)
            ON CONFLICT(target) DO UPDATE SET
                through_seq=max(through_seq, excluded.through_seq), version=version+1
        """, (target.model_dump_json(), consume))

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
            bool(row["automatic"]),
        ) for row in rows)

    def policy_evidence_ids(self) -> dict[str, tuple[str, ...]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT memory_id, evidence_id FROM behavior_policy_evidence ORDER BY memory_id, evidence_id",
            ).fetchall()
        items: dict[str, list[str]] = {}
        for row in rows:
            items.setdefault(row["memory_id"], []).append(row["evidence_id"])
        return {policy: tuple(evidence) for policy, evidence in items.items()}

    def disable(self, memory_id: str) -> None:
        self._db.execute(
            "UPDATE memories SET enabled=0, revision=revision+1, updated_at=? WHERE id=? AND enabled=1",
            (self._now(), memory_id),
        )

    def add_policy(
        self, memory_id: str, target: BehaviorTarget, step: int, previous_id: str | None, evidence_ids: tuple[str, ...],
        *, automatic: bool = False,
    ) -> None:
        if previous_id:
            self.disable(previous_id)
        self._db.execute(
            "INSERT INTO behavior_policies (memory_id, target, step, previous_id, created_at, automatic)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (memory_id, target.model_dump_json(), step, previous_id, self._now(), automatic),
        )
        self._db.executemany(
            "INSERT INTO behavior_policy_evidence VALUES (?, ?)", ((memory_id, item) for item in evidence_ids),
        )
        self.advance(target)

    def retire(self, target: BehaviorTarget, *, include_manual: bool = False) -> None:
        """An explicit correction/withdrawal cannot revive an earlier hypothesis."""
        with self.transaction():
            self._retire(target, include_manual=include_manual)

    def invalidate_for_owner_policy(self, *policies: ApprovedAdaptation | None) -> None:
        """In the owner's write transaction, supersede matching inferred generations."""
        if not self._db.in_transaction:
            raise RuntimeError("Explicit policy and inferred-policy invalidation must commit together.")
        slots: set[tuple[Scene, BehaviorAxis]] = set()
        for policy in policies:
            if policy is None or policy.origin == "behavior_hypothesis":
                continue
            slots.update((rule.scene, "motion") for rule in policy.rules if rule.axis == "motion")
            for guide in policy.guidance:
                facet = guide.facet
                if facet in {"explanation", "speech_rate", "cadence"}:
                    slots.add((guide.scene, facet))
        for scene, axis in sorted({
            (target_scene, axis) for scope, axis in slots
            for target_scene in (_BEHAVIOR_SCENES if scope == "general" else (scope,))
        }):
            # Move the epoch even if there is no stored hypothesis yet. A model
            # can be reviewing a delivery from before the owner's change.
            self._retire(BehaviorTarget(scene=scene, axis=axis), include_manual=False)

    def _retire(self, target: BehaviorTarget, *, include_manual: bool) -> None:
        rows = self._db.execute(
            "SELECT memory_id FROM behavior_policies WHERE target=? AND (automatic=1 OR ?)",
            (target.model_dump_json(), include_manual),
        ).fetchall()
        for row in rows:
            self.disable(row["memory_id"])
            self._db.execute("UPDATE behavior_policies SET valid=0 WHERE memory_id=?", (row["memory_id"],))
        self.advance(target)

    def rollback(self, memory_id: str) -> None:
        with self.transaction():
            self._rollback(memory_id)

    def rollback_observed(
        self, reference: MemoryDependency, target: BehaviorTarget, epoch: tuple[int, int],
    ) -> None:
        memory_id, revision, content_hash = reference
        with self.transaction():
            observed = self._db.execute("""
                SELECT m.revision, memory_hash(m.content) AS hash
                FROM memories m JOIN behavior_policies p ON p.memory_id=m.id
                WHERE m.id=? AND m.enabled=1 AND p.valid=1 AND p.automatic=1 AND p.target=?
            """, (memory_id, target.model_dump_json())).fetchone()
            if (
                observed is None or (observed["revision"], observed["hash"]) != (revision, content_hash)
                or epoch != self.epoch(target)
            ):
                raise ValueError("behavior_policy_stale")
            self._rollback(memory_id)

    def _rollback(self, memory_id: str) -> None:
        rows = {row.id: row for row in self.policies()}
        item = rows.get(memory_id)
        if item is None or not item.enabled:
            raise ValueError("behavior_policy_stale")
        self.disable(memory_id)
        self._db.execute("UPDATE behavior_policies SET valid=0 WHERE memory_id=?", (memory_id,))
        self.advance(item.target)
        previous = item.restore_target(rows)
        if previous:
            self._db.execute(
                "UPDATE memories SET enabled=1, revision=revision+1, updated_at=? WHERE id=?",
                (self._now(), previous.id),
            )

    def delete(self, evidence_id: str) -> None:
        with self.transaction():
            witness = self._db.execute(
                "SELECT payload FROM behavior_evidence WHERE id=?", (evidence_id,),
            ).fetchone()
            if witness is None:
                raise ValueError("behavior_evidence_stale")
            target = BehaviorEvidence.model_validate_json(witness["payload"]).target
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
            affected_targets = {policy.target for policy in self.policies() if policy.id in affected_ids}
            for scope in affected_targets:
                self.advance(scope)
            if target not in affected_targets:
                # Deleting an unused signal still revokes delayed writes for
                # that receipt, but must not drop other unrelated saved votes.
                self.advance(target, consume=False)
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
        self._db.execute("DELETE FROM owner_preference_epochs")
        self._db.execute("DELETE FROM dialogue_preference_orders")
        self._db.execute("DELETE FROM behavior_dismissed")
        self._db.execute("UPDATE behavior_local SET value=CAST(value AS INTEGER)+1 WHERE key='reset'")


def behavior_evidence_fields(item: BehaviorEvidence) -> dict[str, str | int | None]:
    direction = {"less": "less", "more": "more", "keep": "keep"}[item.direction]
    return {"id": item.ref.id, "scene": item.target.scene, "facet": item.target.axis,
            "observed": str(item.observed_step), "valuation": direction}


def canonical_behavior_hash(item: dict[str, str | int | None]) -> str:
    from hashlib import sha256

    return sha256(json.dumps(item, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
