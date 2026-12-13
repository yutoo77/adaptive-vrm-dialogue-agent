from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import RLock
from typing import Literal
from uuid import uuid4

from pydantic import ValidationError

from app.adaptive_contract import ApprovedAdaptation, PreferenceSlot, preference_slot
from app.automatic_evidence import AutomaticMemoryEvidence
from app.behavior_store import BehaviorStore, PreferenceAdmission, PreferenceGuard
from app.conversation import MemorySnippet
from app.longitudinal_memory import (
    MAX_CONSOLIDATION_SOURCES,
    SHARED_DECISION_ATTRIBUTE,
    MemorySourceRef,
    MemoryTimeline,
    shared_decision_content,
)

MemorySource = Literal["manual", "explicit"]
MemoryKind = Literal["semantic", "episodic"]
MemoryFacet = Literal["general", "preference", "goal", "project", "detail"]
DEFAULT_MEMORY_DB_PATH = Path(__file__).resolve().parents[1] / ".local" / "memory.sqlite3"
_EXPLICIT_MEMORY_PATTERN = re.compile(
    r"^(?:これを)?(?:覚えて(?:おいて)?|記憶して)(?:ね)?\s*[：:、,]\s*(.+)$",
    re.IGNORECASE,
)
_SELECT_MEMORY = """
    SELECT m.*, (SELECT json_group_array(json_object(
        'id', source_id, 'revision', source_revision, 'content_hash', source_hash
    )) FROM memory_lineage l WHERE l.memory_id = m.id) AS lineage_json
    FROM memories m
"""
_VALID_LINEAGE = """
    NOT EXISTS (
        SELECT 1 FROM memory_lineage l LEFT JOIN memories source ON source.id = l.source_id
        WHERE l.memory_id = m.id AND (
            source.id IS NULL OR source.enabled <> 1 OR source.revision <> l.source_revision OR
            memory_hash(source.content) <> l.source_hash OR source.expires_at <= :now
        )
    )
"""
_ACTIVE_MEMORY = f"m.enabled = 1 AND (m.expires_at IS NULL OR m.expires_at > :now) AND {_VALID_LINEAGE}"
_ORDINARY_MEMORY = "NOT EXISTS (SELECT 1 FROM behavior_policies bp WHERE bp.memory_id=m.id)"
_PURGE_DERIVATIVES = """
    DELETE FROM memory_embeddings WHERE memory_id = OLD.id OR memory_id IN (
        SELECT memory_id FROM memory_lineage WHERE source_id = OLD.id
    );
    DELETE FROM memories WHERE id IN (SELECT memory_id FROM memory_lineage WHERE source_id = OLD.id);
    DELETE FROM memory_lineage WHERE source_id = OLD.id OR memory_id NOT IN (SELECT id FROM memories);
"""


@dataclass(frozen=True, slots=True)
class PersistentMemory:
    id: str
    content: str
    source: MemorySource
    created_at: str
    updated_at: str
    use_count: int
    kind: MemoryKind = "semantic"
    facet: MemoryFacet = "general"
    enabled: bool = True
    revision: int = 1
    adaptation: ApprovedAdaptation | None = None
    timeline: MemoryTimeline = MemoryTimeline()
    lineage: tuple[MemorySourceRef, ...] = ()
    automatic_evidence: AutomaticMemoryEvidence | None = None

    @property
    def content_hash(self) -> str:
        return sha256(self.content.encode("utf-8")).hexdigest()


class MemoryRevisionError(ValueError):
    """The reviewed row is no longer the current version."""


class InactiveMemoryError(ValueError):
    """An existing disabled or expired entry must not count as a new save."""


def _owner_policy_slots(item: PersistentMemory | None) -> set[PreferenceSlot]:
    if (item is None or (item.kind, item.facet) != ("semantic", "preference")
            or (item.adaptation is not None and item.adaptation.origin == "behavior_hypothesis")):
        return set()
    # Reuse the runtime compatibility mapping, including older text-only rows and
    # disabled policies. Keep the policy-layer imports out of module initialization.
    from app.adaptive_policy import stored_rules
    from app.interaction_guidance import stored_guidance

    scoped = item if item.enabled else replace(item, enabled=True)
    return {preference_slot(policy) for policy in (*stored_rules(scoped), *stored_guidance(scoped))}


def _wish_text(text: str) -> str:
    return " ".join(text.split()).rstrip("。！？!?")


def _overlapping_quote(wish: str, quote: str, value: str) -> bool:
    # A short value can also occur in another statement of this same turn.
    return bool(wish and value) and value in quote and (
        wish in value or value in wish and (quote in wish or wish in quote)
    )


def _same_wish(
    policy: AutomaticMemoryEvidence, statement: AutomaticMemoryEvidence,
    content: str, timeline: MemoryTimeline,
) -> bool:
    # Reflection may label its value and cite the subject separately.
    # Match the value *inside* both sources, not an entire turn (which can
    # also contain unrelated facts), and never use a generated label as evidence.
    scope = f"／{timeline.scope}" if timeline.scope else ""
    prefix = f"{timeline.topic}（{timeline.attribute}{scope}）："
    value = _wish_text(content.removeprefix(prefix))
    return any(
        origin.request_id == ref.request_id
        and _overlapping_quote(_wish_text(origin.quote), _wish_text(ref.quote), value)
        for origin in policy.signals for ref in statement.signals
    )


@dataclass(frozen=True, slots=True)
class RetiredWish:
    """Transient veto for an in-flight turn, with no retained copy of the deleted text."""

    turn_id: str
    length: int
    digest: bytes

    @classmethod
    def from_quote(cls, turn_id: str, quote: str) -> RetiredWish:
        text = _wish_text(quote)
        return cls(turn_id, len(text), sha256(f"{turn_id}\0{text}".encode()).digest())

    def covers(self, message: str, quote: str, value: str) -> bool:
        # Only the original, still-authorized turn can reconstruct the span.
        # Test only windows contained in the citation or containing it.
        message, quote, value = _wish_text(message), _wish_text(quote), _wish_text(value)
        pos = message.find(quote)
        if pos < 0 or not value or value not in quote:
            return False
        first, last = sorted((pos, pos + len(quote) - self.length))
        for start in range(max(0, first), min(last, len(message) - self.length) + 1):
            span = message[start:start + self.length]
            if _overlapping_quote(span, quote, value) and self.from_quote(self.turn_id, span) == self:
                return True
        return False


class PersistentMemoryStore:
    """Owner-visible long-term memory stored only in a local SQLite file."""

    def __init__(
        self,
        database_path: str | Path = DEFAULT_MEMORY_DB_PATH,
        max_items: int = 200,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_items < 1:
            raise ValueError("Persistent memory limit must be positive.")
        self.database_path = str(database_path)
        self.max_items = max_items
        self._clock = clock or (lambda: datetime.now(UTC))
        if self.database_path != ":memory:":
            path = Path(self.database_path)
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(self.database_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.create_function("memory_hash", 1, _content_hash, deterministic=True)
        with self._connection:
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    normalized_content TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL CHECK(source IN ('manual', 'explicit')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT,
                    use_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS memories_updated_at_idx ON memories(updated_at DESC)"
            )
            self._migrate()
            self.behavior = BehaviorStore(self._connection, self._lock, self._now)

    def _migrate(self) -> None:
        # Existing IDs, timestamps, and normalized uniqueness are preserved.
        self._connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in self._connection.execute("PRAGMA table_info(memories)")}
        if "kind" not in columns:
            self._connection.execute(
                "ALTER TABLE memories ADD COLUMN kind TEXT NOT NULL DEFAULT 'semantic' "
                "CHECK(kind IN ('semantic', 'episodic'))"
            )
        if "facet" not in columns:
            self._connection.execute(
                "ALTER TABLE memories ADD COLUMN facet TEXT NOT NULL DEFAULT 'general' "
                "CHECK(facet IN ('general', 'preference', 'goal', 'project', 'detail'))"
            )
        if "enabled" not in columns:
            self._connection.execute(
                "ALTER TABLE memories ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1))"
            )
        if "revision" not in columns:
            self._connection.execute("ALTER TABLE memories ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
        if "adaptation_json" not in columns:
            self._connection.execute("ALTER TABLE memories ADD COLUMN adaptation_json TEXT")
        if "timeline_json" not in columns:
            self._connection.execute("ALTER TABLE memories ADD COLUMN timeline_json TEXT")
        if "expires_at" not in columns:
            self._connection.execute("ALTER TABLE memories ADD COLUMN expires_at TEXT")
        if "automatic_evidence_json" not in columns:
            self._connection.execute("ALTER TABLE memories ADD COLUMN automatic_evidence_json TEXT")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_lineage (
                memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
                source_id TEXT NOT NULL,
                source_revision INTEGER NOT NULL,
                source_hash TEXT NOT NULL,
                PRIMARY KEY (memory_id, source_id),
                CHECK (memory_id <> source_id)
            )
            """
        )
        self._connection.execute("CREATE INDEX IF NOT EXISTS lineage_source_idx ON memory_lineage(source_id)")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_embeddings (
                memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL,
                model TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                vector BLOB NOT NULL
            )
            """
        )
        self._install_lineage_triggers()

    def _install_lineage_triggers(self) -> None:
        # Also cover earlier app versions that update body text without maintaining revisions or indexes.
        self._connection.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS memory_lineage_source_update
            AFTER UPDATE OF content, revision, enabled, kind, facet, timeline_json, expires_at, adaptation_json
            ON memories
            WHEN OLD.content IS NOT NEW.content OR OLD.revision IS NOT NEW.revision OR
                 OLD.enabled IS NOT NEW.enabled OR OLD.kind IS NOT NEW.kind OR OLD.facet IS NOT NEW.facet OR
                 OLD.timeline_json IS NOT NEW.timeline_json OR OLD.expires_at IS NOT NEW.expires_at OR
                 OLD.adaptation_json IS NOT NEW.adaptation_json
            BEGIN
                UPDATE memories SET revision = revision + 1 WHERE id = OLD.id AND NEW.revision = OLD.revision;
                {_PURGE_DERIVATIVES}
            END
            """
        )
        self._connection.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS memory_lineage_source_delete
            AFTER DELETE ON memories
            BEGIN
                {_PURGE_DERIVATIVES}
            END
            """
        )
    @classmethod
    def in_memory(cls) -> PersistentMemoryStore:
        return cls(":memory:")

    def count(self) -> int:
        with self._lock:
            row = self._connection.execute(
                f"SELECT COUNT(*) AS count FROM memories m WHERE {_VALID_LINEAGE} AND {_ORDINARY_MEMORY}",
                {"now": self._now()},
            ).fetchone()
        return int(row["count"] if row is not None else 0)

    def list(self, limit: int = 200) -> tuple[PersistentMemory, ...]:
        bounded_limit = min(500, max(1, limit))
        with self._lock:
            rows = self._connection.execute(
                f"{_SELECT_MEMORY} WHERE {_VALID_LINEAGE} AND {_ORDINARY_MEMORY} ORDER BY updated_at DESC LIMIT :limit",
                {"now": self._now(), "limit": bounded_limit},
            ).fetchall()
        return tuple(_row_to_memory(row) for row in rows)

    def active(
        self, limit: int = 500, *, include_historical: bool = False, include_behavior: bool = False,
        include_hypotheses: bool = False,
    ) -> tuple[PersistentMemory, ...]:
        with self._lock:
            at = self.clock_now()
            rows = self._connection.execute(
                f"{_SELECT_MEMORY} WHERE {_ACTIVE_MEMORY} AND (:behavior OR {_ORDINARY_MEMORY}) "
                "ORDER BY updated_at DESC, m.rowid DESC LIMIT 500",
                {"now": at.isoformat(timespec="seconds"), "behavior": include_behavior},
            ).fetchall()
        decoded = (
            _row_to_memory(row, timeline) for row in rows
            if (timeline := _decode_timeline(row)) is not None
            and timeline.usable_at(at, include_historical=include_historical)
        )
        return tuple(
            row for row in decoded if include_hypotheses or row.automatic_evidence is None
            or row.automatic_evidence.origin != "owner_hypothesis"
        )[:min(500, max(1, limit))]

    def get(self, memory_id: str) -> PersistentMemory | None:
        with self._lock:
            row = self._connection.execute(
                f"{_SELECT_MEMORY} WHERE m.id = :id AND {_VALID_LINEAGE}",
                {"id": memory_id, "now": self._now()},
            ).fetchone()
        return None if row is None else _row_to_memory(row)

    def create(
        self,
        content: str,
        source: MemorySource = "manual",
        *,
        kind: MemoryKind = "semantic",
        facet: MemoryFacet = "general",
        adaptation: ApprovedAdaptation | None = None,
        timeline: MemoryTimeline | None = None,
    ) -> tuple[PersistentMemory, bool]:
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            return self._insert_memory(content, source, kind, facet, adaptation, timeline)

    def create_shared_decision(self, topic: str, choice: str, reason: str) -> tuple[PersistentMemory, bool]:
        topic, choice, reason = (_clean_content(value) for value in (topic, choice, reason))
        content = shared_decision_content(topic, choice, reason)
        return self.create(
            content, kind="episodic", facet="detail",
            timeline=MemoryTimeline(
                horizon="episode", topic=topic, attribute=SHARED_DECISION_ATTRIBUTE, occurred_at=self.clock_now(),
            ),
        )

    def save_automatic(
        self,
        content: str,
        evidence: AutomaticMemoryEvidence,
        *,
        kind: MemoryKind,
        facet: MemoryFacet,
        timeline: MemoryTimeline,
        predecessor: PersistentMemory | None = None,
        transition: Literal["correct", "change"] | None = None,
        adaptation: ApprovedAdaptation | None = None,
        singleton: bool = False,
        preference_guard: PreferenceGuard | None = None,
    ) -> tuple[PersistentMemory, bool]:
        """CAS and timeline updates run in the write transaction; never revive an inactive duplicate."""
        if (predecessor is None) != (transition is None):
            raise ValueError("自動記憶の更新には照合した版が必要です。")
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            ordered = self._require_preference_guard(preference_guard)
            now = self._now()
            if kind == "semantic" and (
                evidence.origin == "owner_adaptation" or evidence.origin == "owner_statement"
            ):
                # Reflection and adaptation can finish in either order. A
                # second auto-copy of the same wish in the same request
                # would remain active even after its dedicated policy is retired.
                for item in self.list(limit=500):
                    other = item.automatic_evidence
                    if (
                        not other or item.kind != "semantic"
                        or {other.origin, evidence.origin} != {"owner_adaptation", "owner_statement"}
                    ):
                        continue
                    if evidence.origin == "owner_statement":
                        if _same_wish(other, evidence, content, timeline):
                            raise MemoryRevisionError("この希望は接し方の設定で管理します。")
                        continue
                    if not _same_wish(evidence, other, item.content, item.timeline):
                        continue
                    if not item.enabled or item.revision != 1 or item.lineage or item.adaptation is not None:
                        raise MemoryRevisionError("この希望は変更されています。")
                    if predecessor is None:
                        # Promote an untouched automatic copy in place.
                        predecessor, transition = item, "correct"
                        continue
                    self._connection.execute(
                        "UPDATE memories SET enabled=0, revision=revision+1, updated_at=? WHERE id=?",
                        (now, item.id),
                    )
            if predecessor is not None:
                current = self.get(predecessor.id)
                if current is None or not current.enabled or (
                    current.revision, current.content_hash
                ) != (predecessor.revision, predecessor.content_hash):
                    raise MemoryRevisionError("記憶が変更されています。もう一度確認してください。")
                if current.lineage or self.behavior.contains_policy(current.id) or (
                    current.adaptation is not None and adaptation is None
                ):
                    raise ValueError("この記憶は専用の管理画面で変更してください。")
                if current.automatic_evidence and current.automatic_evidence.decision_provenance == (
                    "local_visual_grounded"
                ) and evidence.decision_provenance != "local_visual_grounded":
                    raise ValueError("共有資料の記憶は元の利用範囲を維持します。")
                if transition == "correct" or current.timeline.valid_from == timeline.valid_from:
                    # A retraction is not evidence that the old value was ever true.
                    # Timestamp resolution is seconds; a same-second change cannot open a distinct interval.
                    result = self._correct_automatic(
                        current, content, evidence, kind, facet, timeline, adaptation, ordered=ordered is not None,
                    )
                    if ordered:
                        self.behavior.record_preference_order(*ordered)
                    return result
            normalized = _normalize(_clean_content(content))
            duplicate = self._connection.execute(
                f"{_SELECT_MEMORY} WHERE normalized_content = :content AND {_VALID_LINEAGE}",
                {"content": normalized, "now": now},
            ).fetchone()
            if duplicate is not None:
                existing = _row_to_memory(duplicate)
                if transition is not None or not existing.enabled or (
                    existing.timeline.expires_at is not None and existing.timeline.expires_at <= self.clock_now()
                ) or not existing.timeline.usable_at(self.clock_now()):
                    raise InactiveMemoryError("同じ内容が別の記憶にあるため、自動更新は行いませんでした。")
                return existing, False
            if singleton and predecessor is None and any(
                row.timeline.topic == timeline.topic and row.timeline.attribute == timeline.attribute
                and row.timeline.scope == timeline.scope
                for row in self.active(limit=500, include_hypotheses=evidence.origin == "owner_hypothesis")
            ):
                raise MemoryRevisionError("同じ話題の現在の記憶が変わったため、上書きしませんでした。")
            if self.count() >= self.max_items:
                # Only retire expired automatic rows. Manual records and an owner's
                # disabled-but-kept records remain under their control.
                expired = self._connection.execute(
                    f"SELECT id FROM memories m WHERE automatic_evidence_json IS NOT NULL AND expires_at <= ? "
                    f"AND enabled = 1 AND {_ORDINARY_MEMORY} "
                    "AND json_valid(automatic_evidence_json) "
                    "AND json_extract(automatic_evidence_json, '$.origin') <> 'owner_correction' "
                    "ORDER BY expires_at, id LIMIT 1", (now,),
                ).fetchone()
                if expired is not None:
                    expired_memory = self.get(expired["id"])
                    self._connection.execute("DELETE FROM memories WHERE id = ?", (expired["id"],))
                    self.behavior.advance_owner_preferences(_owner_policy_slots(expired_memory))
            if transition == "change" and predecessor is not None:
                # Preserve the original valid state for an explicitly temporal query.
                cutoff = timeline.valid_from
                if cutoff is None:
                    raise ValueError("状態が変わった日時が指定されていません。")
                ended = MemoryTimeline.model_validate({
                    **predecessor.timeline.model_dump(), "valid_until": cutoff,
                    "expires_at": predecessor.timeline.expires_at or (
                        cutoff + timedelta(days=365) if predecessor.automatic_evidence is not None else None
                    ),
                })
                encoded_ended, ended_expiry = _encode_timeline(ended)
                self._connection.execute(
                    "UPDATE memories SET timeline_json = ?, expires_at = ?, revision = revision + 1, updated_at = ? "
                    "WHERE id = ?",
                    (encoded_ended, ended_expiry, now, predecessor.id),
                )
                self.behavior.advance_owner_preferences(_owner_policy_slots(predecessor))
            record, created = self._insert_memory(
                content, "manual", kind, facet, adaptation, timeline, ordered=ordered is not None,
            )
            if created:
                self._connection.execute("UPDATE memories SET automatic_evidence_json = ? WHERE id = ?",
                                         (evidence.model_dump_json(), record.id))
                record = self.get(record.id) or record
                if ordered:
                    self.behavior.record_preference_order(*ordered)
            return record, created

    def _correct_automatic(
        self,
        current: PersistentMemory,
        content: str,
        evidence: AutomaticMemoryEvidence,
        kind: MemoryKind,
        facet: MemoryFacet,
        timeline: MemoryTimeline,
        adaptation: ApprovedAdaptation | None,
        *,
        ordered: bool = False,
    ) -> tuple[PersistentMemory, bool]:
        cleaned = _clean_content(content)
        normalized = _normalize(cleaned)
        if not normalized:
            raise ValueError("長期記憶には文字または数字を含めてください。")
        if self._connection.execute(
            "SELECT 1 FROM memories WHERE normalized_content = ? AND id <> ?", (normalized, current.id),
        ).fetchone() is not None:
            raise ValueError("訂正後の内容と一致する別の記憶があります。")
        timeline_json, expires = _encode_timeline(timeline)
        self._connection.execute(
            """
            UPDATE memories SET content = ?, normalized_content = ?, kind = ?, facet = ?, updated_at = ?,
                revision = revision + 1, adaptation_json = ?, timeline_json = ?, expires_at = ?,
                automatic_evidence_json = ? WHERE id = ?
            """,
            (cleaned, normalized, kind, facet, self._now(), _encode_adaptation(adaptation, cleaned),
             timeline_json, expires, evidence.model_dump_json(), current.id),
        )
        corrected = self.get(current.id)
        if corrected is None:
            raise MemoryRevisionError("記憶が変更されています。もう一度確認してください。")
        self.behavior.invalidate_for_owner_policy(current.adaptation, corrected.adaptation)
        if not ordered:
            self.behavior.advance_owner_preferences(_owner_policy_slots(current) | _owner_policy_slots(corrected))
        return corrected, False

    def insert_behavior_memory(self, content: str, adaptation: ApprovedAdaptation) -> PersistentMemory:
        """Internal insertion inside the behavior transaction after explicit approval."""
        if not self._connection.in_transaction or adaptation.origin != "behavior_hypothesis":
            raise RuntimeError("Behavior policy changes require the approval transaction.")
        row, created = self._insert_memory(content, "manual", "semantic", "preference", adaptation, None)
        if not created:
            raise MemoryRevisionError("The policy already exists.")
        return row

    def consolidation_sources(self, source_ids: tuple[str, ...]) -> tuple[PersistentMemory, ...]:
        """Capture at most five currently active facts, never generated derivatives or temporary states."""
        if not 2 <= len(source_ids) <= MAX_CONSOLIDATION_SOURCES or len(set(source_ids)) != len(source_ids):
            raise ValueError("統合する異なる記憶を2〜5件選んでください。")
        with self._lock:
            active = {item.id: item for item in self.active() if not item.lineage}
            records = tuple(active.get(memory_id) for memory_id in source_ids)
        if any(
            row is None or row.timeline.horizon == "temporary" or row.timeline.is_dated_state
            or (row.automatic_evidence is not None
                and row.automatic_evidence.decision_provenance == "local_visual_grounded")
            for row in records
        ):
            raise MemoryRevisionError("統合元として利用できない記憶が含まれています。")
        return tuple(row for row in records if row is not None)

    def create_consolidated(
        self,
        content: str,
        sources: tuple[MemorySourceRef, ...],
        *,
        timeline: MemoryTimeline,
        kind: MemoryKind = "semantic",
        facet: MemoryFacet = "project",
    ) -> tuple[PersistentMemory, bool]:
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            records = self.consolidation_sources(tuple(ref.id for ref in sources))
            if any(
                ref.revision != row.revision or ref.content_hash != row.content_hash
                for ref, row in zip(sources, records, strict=True)
            ):
                raise MemoryRevisionError("統合元の記憶が変更されています。もう一度確認してください。")
            expiries = [row.timeline.expires_at for row in records if row.timeline.expires_at is not None]
            if expiries and (timeline.expires_at is None or timeline.expires_at > min(expiries)):
                raise ValueError("統合した記憶の期限を元の記憶より延長できません。")
            return self._insert_memory(content, "manual", kind, facet, None, timeline, sources)

    def _insert_memory(
        self,
        content: str,
        source: MemorySource,
        kind: MemoryKind,
        facet: MemoryFacet,
        adaptation: ApprovedAdaptation | None,
        timeline: MemoryTimeline | None,
        sources: tuple[MemorySourceRef, ...] = (),
        *,
        ordered: bool = False,
    ) -> tuple[PersistentMemory, bool]:
        cleaned = _clean_content(content)
        normalized = _normalize(cleaned)
        if not normalized:
            raise ValueError("長期記憶には文字または数字を含めてください。")
        now = self._now()
        encoded_adaptation = _encode_adaptation(adaptation, cleaned)
        encoded_timeline, expires = _encode_timeline(timeline)
        if expires is not None and expires <= now:
            raise ValueError("記憶の期限は現在より後に設定してください。")
        # Prune stale derivatives so they never shadow new owner-approved content.
        self._connection.execute(f"DELETE FROM memories AS m WHERE NOT ({_VALID_LINEAGE})", {"now": now})
        existing = self._connection.execute(
            f"{_SELECT_MEMORY} WHERE normalized_content = ?", (normalized,),
        ).fetchone()
        if existing is not None:
            record = _row_to_memory(existing)
            if self.behavior.contains_policy(record.id):
                raise ValueError("その内容はすでに接し方の方針に使われています。")
            # Explicit dialogue returns a save acknowledgement in its reply.
            # Keep the existing idempotent response for manual/decision POSTs.
            if source == "explicit" and (
                not record.enabled or (existing["expires_at"] is not None and existing["expires_at"] <= now)
            ):
                raise InactiveMemoryError(
                    "同じ内容の記憶は利用停止中か期限切れです。今回は保存していません。"
                    "必要なら記憶の一覧で利用状態や期限を確認してください。"
                )
            if sources and (set(record.lineage) != set(sources) or not record.enabled):
                raise ValueError("同じ内容の別の記憶がすでにあります。")
            return record, False
        is_behavior = adaptation is not None and adaptation.origin == "behavior_hypothesis"
        if is_behavior:
            policy_count = self._connection.execute("SELECT count(*) FROM behavior_policies").fetchone()[0]
            if policy_count >= 96:
                raise ValueError("経験から承認できる接し方は、履歴を含めて96件までです。")
        else:
            count_row = self._connection.execute(
                f"SELECT COUNT(*) AS count FROM memories m WHERE {_ORDINARY_MEMORY}",
            ).fetchone()
            if count_row is not None and int(count_row["count"]) >= self.max_items:
                raise ValueError(f"長期記憶は最大{self.max_items}件です。不要な項目を削除してください。")
        memory_id = uuid4().hex
        self._connection.execute(
            """
            INSERT INTO memories (
                id, content, normalized_content, source, created_at, updated_at,
                kind, facet, adaptation_json, timeline_json, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_id, cleaned, normalized, source, now, now, kind, facet,
                encoded_adaptation, encoded_timeline, expires,
            ),
        )
        if sources:
            self._connection.executemany(
                """
                INSERT INTO memory_lineage (memory_id, source_id, source_revision, source_hash)
                VALUES (?, ?, ?, ?)
                """,
                ((memory_id, ref.id, ref.revision, ref.content_hash) for ref in sources),
            )
        record = self.get(memory_id)
        if record is None:
            raise MemoryRevisionError("統合元の記憶が変更されています。もう一度確認してください。")
        if (kind, facet) == ("semantic", "preference"):
            self.behavior.invalidate_for_owner_policy(record.adaptation)
            if not ordered:
                self.behavior.advance_owner_preferences(_owner_policy_slots(record))
        return record, True

    def update(
        self,
        memory_id: str,
        content: str,
        *,
        kind: MemoryKind | None = None,
        facet: MemoryFacet | None = None,
        enabled: bool | None = None,
        expected_revision: int | None = None,
        adaptation: ApprovedAdaptation | None = None,
        timeline: MemoryTimeline | None = None,
        preference_guard: PreferenceGuard | None = None,
    ) -> PersistentMemory | None:
        cleaned = _clean_content(content)
        normalized = _normalize(cleaned)
        if not normalized:
            raise ValueError("長期記憶には文字または数字を含めてください。")
        now = self._now()
        with self._lock, self._connection:
            # BEGIN also protects the CAS from another process using the same SQLite database.
            self._connection.execute("BEGIN IMMEDIATE")
            ordered = self._require_preference_guard(preference_guard)
            current = self.get(memory_id)
            if current is None:
                return None
            if current.adaptation and current.adaptation.origin == "behavior_hypothesis":
                raise ValueError("経験から承認した方針は「行動の振り返り」から取り消してください。")
            if expected_revision is not None and current.revision != expected_revision:
                raise MemoryRevisionError("記憶が変更されています。最新の内容を確認してください。")
            if current.lineage and (
                cleaned != current.content or kind not in {None, current.kind} or facet not in {None, current.facet}
                or adaptation is not None or (timeline is not None and timeline != current.timeline)
            ):
                raise ValueError("統合した記憶の内容を変更するには、元の記憶からもう一度統合してください。")
            existing = self._connection.execute(
                "SELECT id FROM memories WHERE normalized_content = ? AND id <> ?",
                (normalized, memory_id),
            ).fetchone()
            if existing is not None:
                raise ValueError("同じ内容の長期記憶がすでにあります。")
            next_kind = kind or current.kind
            next_facet = facet or current.facet
            if adaptation is None and cleaned == current.content and (next_kind, next_facet) == (
                current.kind, current.facet,
            ):
                adaptation = current.adaptation
            encoded_adaptation = _encode_adaptation(adaptation, cleaned)
            encoded_timeline, expires = _encode_timeline(timeline)
            if timeline is not None and expires is not None and expires <= now:
                raise ValueError("記憶の期限は現在より後に設定してください。")
            drop_receipts = cleaned != current.content or (timeline is not None and timeline != current.timeline)
            protected_marker = (
                AutomaticMemoryEvidence(
                    origin="owner_edit_protected", signals=(), decision_provenance="local_visual_grounded",
                ).model_dump_json()
                if drop_receipts and current.automatic_evidence is not None
                and current.automatic_evidence.decision_provenance == "local_visual_grounded" else None
            )
            self._connection.execute(
                """
                UPDATE memories SET content = ?, normalized_content = ?, updated_at = ?, revision = revision + 1,
                    enabled = ?, kind = ?, facet = ?, adaptation_json = ?,
                    timeline_json = coalesce(?, timeline_json), expires_at = CASE WHEN ? THEN ? ELSE expires_at END,
                    automatic_evidence_json = CASE WHEN ? THEN ? ELSE automatic_evidence_json END
                    WHERE id = ?
                """,
                (
                    cleaned, normalized, now, current.enabled if enabled is None else enabled,
                    next_kind, next_facet, encoded_adaptation, encoded_timeline, timeline is not None, expires,
                    drop_receipts, protected_marker,
                    memory_id,
                ),
            )
            updated = self.get(memory_id)
            if ordered:
                self.behavior.record_preference_order(*ordered)
            else:
                self.behavior.advance_owner_preferences(_owner_policy_slots(current) | _owner_policy_slots(updated))
            if updated is not None and (
                (current.enabled, current.kind, current.facet, current.adaptation)
                != (updated.enabled, updated.kind, updated.facet, updated.adaptation)
            ):
                self.behavior.invalidate_for_owner_policy(
                    current.adaptation if (current.kind, current.facet) == ("semantic", "preference") else None,
                    updated.adaptation if (updated.kind, updated.facet) == ("semantic", "preference") else None,
                )
            return updated

    def set_enabled(
        self, memory_id: str, enabled: bool, *, expected_revision: int | None = None,
        preference_guard: PreferenceGuard | None = None,
    ) -> PersistentMemory | None:
        with self._lock:
            current = self.get(memory_id)
            if current is None:
                return None
            return self.update(
                memory_id, current.content, enabled=enabled,
                expected_revision=current.revision if expected_revision is None else expected_revision,
                preference_guard=preference_guard,
            )

    def _require_preference_guard(
        self, guard: PreferenceGuard | None,
    ) -> tuple[PreferenceSlot, PreferenceAdmission] | None:
        if guard is not None and not self.behavior.preference_allows(guard):
            raise MemoryRevisionError("接し方の方針が変更されています。最新の内容を確認してください。")
        if guard is not None and isinstance(guard[1], PreferenceAdmission):
            return guard[0], guard[1]
        return None

    def reaffirm_preference(
        self, guard: tuple[PreferenceSlot, PreferenceAdmission], existing: PersistentMemory | None,
    ) -> None:
        """Record a validated no-op without fabricating a new version or saved-evidence receipt."""
        with self.behavior.transaction():
            self._require_preference_guard(guard)
            if existing is not None:
                current = self.get(existing.id)
                if current is None or not current.enabled or current.revision != existing.revision:
                    raise MemoryRevisionError("接し方の方針が変更されています。最新の内容を確認してください。")
            elif any(guard[0] in _owner_policy_slots(row) for row in self.list(limit=500)):
                raise MemoryRevisionError("接し方の方針が変更されています。最新の内容を確認してください。")
            self.behavior.record_preference_order(*guard)

    def current_versions(
        self, versions: dict[str, tuple[int, str]], *, include_historical: bool = False, content_is_hash: bool = False,
    ) -> set[str]:
        if not versions:
            return set()
        keys = {f"id_{index}": memory_id for index, memory_id in enumerate(versions)}
        placeholders = ",".join(f":{key}" for key in keys)
        with self._lock:
            at = self.clock_now()
            rows = self._connection.execute(
                "SELECT id, revision, content, kind, facet, timeline_json FROM memories m "
                f"WHERE id IN ({placeholders}) AND {_ACTIVE_MEMORY}",
                {"now": at.isoformat(timespec="seconds"), **keys},
            ).fetchall()
        return {
            row["id"] for row in rows
            if versions[row["id"]] == (
                row["revision"], _content_hash(row["content"]) if content_is_hash else row["content"],
            )
            and (timeline := _decode_timeline(row)) is not None
            and timeline.usable_at(at, include_historical=include_historical)
        }

    def read_embedding_cache(self, model: str, dimensions: int) -> dict[str, tuple[int, str, bytes]]:
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT e.memory_id, e.revision, e.content_hash, e.vector
                FROM memory_embeddings e JOIN memories m ON m.id = e.memory_id
                WHERE e.model = :model AND e.dimensions = :dimensions AND e.revision = m.revision AND {_ACTIVE_MEMORY}
                LIMIT 500
                """,
                {"model": model, "dimensions": dimensions, "now": self._now()},
            ).fetchall()
        return {row["memory_id"]: (row["revision"], row["content_hash"], row["vector"]) for row in rows}

    def write_embedding_cache(
        self, model: str, dimensions: int, rows: list[tuple[PersistentMemory, bytes]],
    ) -> None:
        if not rows:
            return
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self.current_versions(
                {m.id: (m.revision, m.content) for m, _ in rows}, include_historical=True,
            )
            self._connection.executemany(
                """
                INSERT OR REPLACE INTO memory_embeddings
                (memory_id, revision, model, dimensions, content_hash, vector)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    (memory.id, memory.revision, model, dimensions, memory.content_hash, vector)
                    for memory, vector in rows if memory.id in current
                ),
            )

    def delete(self, memory_id: str, *, expected_revision: int | None = None) -> bool:
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            if self.behavior.contains_policy(memory_id):
                return False  # This can only be reversed from the behavior owner's panel.
            current = self.get(memory_id)
            if expected_revision is None:
                cursor = self._connection.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            else:
                cursor = self._connection.execute(
                    "DELETE FROM memories WHERE id = ? AND revision = ?", (memory_id, expected_revision),
                )
                if cursor.rowcount == 0 and self._connection.execute(
                    "SELECT 1 FROM memories WHERE id = ?", (memory_id,),
                ).fetchone() is not None:
                    raise MemoryRevisionError("記憶が変更されています。「再読込」で最新の内容を確認してください。")
            if cursor.rowcount > 0 and current and (current.kind, current.facet) == ("semantic", "preference"):
                self.behavior.invalidate_for_owner_policy(current.adaptation)
                self.behavior.advance_owner_preferences(_owner_policy_slots(current))
        return cursor.rowcount > 0

    def clear(self) -> int:
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            visible_count = self.count()
            self.behavior.clear()
            self._connection.execute("DELETE FROM memories")
        return visible_count

    def search(self, query: str, limit: int = 3) -> tuple[MemorySnippet, ...]:
        memories = self.active(limit=500)
        if not memories:
            return ()
        normalized_query = _normalize(query)
        generic_recall = any(phrase in normalized_query for phrase in ("何を覚えて", "記憶一覧", "長期記憶"))
        scored = [(_relevance_score(normalized_query, memory.content), memory) for memory in memories]
        relevant = [item for score, item in sorted(scored, key=lambda item: item[0], reverse=True) if score > 0]
        selected = (relevant or list(memories) if generic_recall else relevant)[: max(1, min(5, limit))]
        return tuple(MemorySnippet(id=memory.id, content=memory.content) for memory in selected)

    def mark_used(self, memory_ids: tuple[str, ...]) -> None:
        if not memory_ids:
            return
        now = self._now()
        with self._lock, self._connection:
            self._connection.executemany(
                f"""
                UPDATE memories AS m SET last_used_at = :now, use_count = use_count + 1
                WHERE id = :id AND {_ACTIVE_MEMORY}
                """,
                ({"now": now, "id": memory_id} for memory_id in memory_ids),
            )

    def _now(self) -> str:
        return self.clock_now().isoformat(timespec="seconds")

    def clock_now(self) -> datetime:
        return self._clock().astimezone(UTC).replace(microsecond=0)

    def close(self) -> None:
        with self._lock:
            self._connection.close()


def extract_explicit_memory(message: str) -> str | None:
    match = _EXPLICIT_MEMORY_PATTERN.fullmatch(" ".join(message.split()))
    if match is None:
        return None
    content = match.group(1).strip()
    shortened = content[:500]
    return shortened if _normalize(shortened) else None


def _clean_content(content: str) -> str:
    cleaned = " ".join(content.split())
    if not cleaned:
        raise ValueError("長期記憶の内容を入力してください。")
    if len(cleaned) > 500:
        raise ValueError("長期記憶は500文字以内にしてください。")
    return cleaned


def _normalize(content: str) -> str:
    return re.sub(r"[^0-9a-zぁ-んァ-ヶ一-龠]+", "", content.casefold())


def normalize_for_retrieval(content: str) -> str:
    return _normalize(unicodedata.normalize("NFKC", content))


def _relevance_score(query: str, content: str) -> float:
    candidate = _normalize(content)
    if not query or not candidate:
        return 0
    score = 0.0
    if candidate in query or query in candidate:
        score += 3.0
    query_grams = _character_grams(query)
    candidate_grams = _character_grams(candidate)
    if query_grams:
        score += len(query_grams & candidate_grams) / len(query_grams)
    query_characters = set(query)
    candidate_characters = set(candidate)
    shared_characters = query_characters & candidate_characters
    if len(shared_characters) >= 2:
        score += 0.5 * len(shared_characters) / len(query_characters)
    return score


def _character_grams(value: str) -> set[str]:
    if len(value) < 2:
        return {value} if value else set()
    return {value[index : index + 2] for index in range(len(value) - 1)}


def _row_to_memory(row: sqlite3.Row, timeline: MemoryTimeline | None = None) -> PersistentMemory:
    content = str(row["content"])
    adaptation = None
    if raw := row["adaptation_json"]:
        try:
            parsed = ApprovedAdaptation.model_validate_json(raw)
            if parsed.content_hash == _content_hash(content):
                adaptation = parsed
        except (ValidationError, TypeError, ValueError):
            pass
    timeline = timeline or _decode_timeline(row) or _legacy_timeline(row)
    lineage = tuple(MemorySourceRef.model_validate(item) for item in json.loads(row["lineage_json"]))
    automatic_evidence = None
    if raw := row["automatic_evidence_json"]:
        try:
            automatic_evidence = AutomaticMemoryEvidence.model_validate_json(raw)
        except (ValidationError, TypeError, ValueError):
            pass
    return PersistentMemory(
        id=str(row["id"]),
        content=content,
        source=str(row["source"]),  # type: ignore[arg-type]
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        use_count=int(row["use_count"]),
        kind=row["kind"],
        facet=row["facet"],
        enabled=bool(row["enabled"]),
        revision=int(row["revision"]),
        adaptation=adaptation,
        timeline=timeline,
        lineage=lineage,
        automatic_evidence=automatic_evidence,
    )


def _decode_timeline(row: sqlite3.Row) -> MemoryTimeline | None:
    if raw := row["timeline_json"]:
        try:
            return MemoryTimeline.model_validate_json(raw)
        except (ValidationError, TypeError, ValueError):
            # The editor can still show and repair the row; never treat bad bounds as timeless model evidence.
            return None
    return _legacy_timeline(row)


def _legacy_timeline(row: sqlite3.Row) -> MemoryTimeline:
    if row["kind"] == "episodic":
        return MemoryTimeline(horizon="episode")
    if row["facet"] in {"goal", "project"}:
        return MemoryTimeline(horizon="ongoing")
    return MemoryTimeline()


def _encode_timeline(timeline: MemoryTimeline | None) -> tuple[str | None, str | None]:
    if timeline is None:
        return None, None
    expires = timeline.expires_at
    return timeline.model_dump_json(exclude_none=True), expires.isoformat(timespec="seconds") if expires else None


def _content_hash(content: str) -> str:
    return sha256(content.encode("utf-8")).hexdigest()


def _encode_adaptation(adaptation: ApprovedAdaptation | None, content: str) -> str | None:
    if adaptation is None:
        return None
    if adaptation.content_hash != _content_hash(content):
        raise ValueError("適応の内容が承認した記憶と一致しません。")
    return adaptation.model_dump_json()
