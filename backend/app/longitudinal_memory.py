from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.model_usage import ModelRun

if TYPE_CHECKING:
    from app.persistent_memory import PersistentMemory, PersistentMemoryStore

MemoryHorizon = Literal["stable", "ongoing", "episode", "temporary"]
MAX_CONSOLIDATION_SOURCES = 5
MAX_DISCOVERY_SOURCES = 12
DISCOVERY_TEXT_CHARS = 240
SHARED_DECISION_ATTRIBUTE = "shared_decision"


def shared_decision_content(
    topic: str, choice: str, reason: str | None, *, options: tuple[str, ...] = (),
    conditions: tuple[str, ...] = (),
) -> str:
    # Keep the existing display/recall vocabulary for manual and automatic episodes.
    fields = [f"一緒に決めたこと：{topic}", f"選んだもの：{choice}"]
    if reason is not None:
        fields.append(f"本人が確認した理由：{reason}")
    if options:
        fields.append(f"比較した候補：{'／'.join(options)}")
    if conditions:
        fields.append(f"本人が確認した条件：{'／'.join(conditions)}")
    return "。 ".join(fields)


class MemoryTimeline(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    horizon: MemoryHorizon = "stable"
    occurred_at: datetime | None = None
    expires_at: datetime | None = None
    topic: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    scope: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    attribute: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @field_validator("occurred_at", "expires_at", "valid_from", "valid_until")
    @classmethod
    def normalize_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("日時にはタイムゾーンが必要です。")
        try:
            return value.astimezone(UTC).replace(microsecond=0)
        except OverflowError as error:
            raise ValueError("日時が扱える範囲を超えています。") from error

    @model_validator(mode="after")
    def check_horizon(self) -> MemoryTimeline:
        if self.horizon == "temporary" and self.expires_at is None:
            raise ValueError("一時的な記憶には期限が必要です。")
        if self.occurred_at and self.expires_at and self.occurred_at >= self.expires_at:
            raise ValueError("期限は出来事より後に設定してください。")
        if self.attribute is not None and self.topic is None:
            raise ValueError("項目を指定するには話題が必要です。")
        if self.is_dated_state and self.horizon not in {"stable", "ongoing"}:
            raise ValueError("有効期間は継続・安定した状態にのみ設定してください。")
        if self.valid_from and self.valid_until and self.valid_from >= self.valid_until:
            raise ValueError("有効期間の終了は開始より後に設定してください。")
        if self.valid_from and self.expires_at and self.valid_from >= self.expires_at:
            raise ValueError("記憶の期限は有効期間の開始より後に設定してください。")
        return self

    @property
    def is_dated_state(self) -> bool:
        return self.valid_from is not None or self.valid_until is not None

    def usable_at(self, at: datetime, *, include_historical: bool = False) -> bool:
        if self.horizon == "episode" and self.occurred_at and self.occurred_at > at:
            return False
        if self.valid_from is not None and self.valid_from > at:
            return False
        return include_historical or self.valid_until is None or at < self.valid_until


class MemorySourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, Field(min_length=1, max_length=64)]
    revision: Annotated[int, Field(strict=True, ge=1)]
    content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


@dataclass(frozen=True, slots=True)
class ConsolidationCandidate:
    content: str
    timeline: MemoryTimeline
    sources: tuple[MemorySourceRef, ...]
    evidence: tuple[PersistentMemory, ...]


class GroundingExcerpt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    source_id: Annotated[str, Field(min_length=1, max_length=64)]
    quote: Annotated[str, Field(min_length=3, max_length=180)]


class SemanticConsolidation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    content: Annotated[str, Field(min_length=1, max_length=500)]
    evidence: Annotated[list[GroundingExcerpt], Field(min_length=2, max_length=MAX_CONSOLIDATION_SOURCES)]


@dataclass(frozen=True, slots=True)
class ConsolidationModelResult:
    proposal: SemanticConsolidation
    run: ModelRun


class ConsolidationPlanner(Protocol):
    async def synthesize(
        self, candidate: ConsolidationCandidate,
    ) -> SemanticConsolidation | ConsolidationModelResult: ...


class DiscoverySeed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    revision: Annotated[int, Field(strict=True, ge=1)]


class DiscoveryEvidence(DiscoverySeed):
    quote: Annotated[str, Field(min_length=3, max_length=120)]


class DiscoveryGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    topic: Annotated[str, Field(min_length=1, max_length=64)]
    relation: Literal["related", "change", "contrast"]
    evidence: Annotated[list[DiscoveryEvidence], Field(min_length=2, max_length=MAX_CONSOLIDATION_SOURCES)]


class SemanticMemoryDiscovery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    groups: Annotated[list[DiscoveryGroup], Field(max_length=3)]


@dataclass(frozen=True, slots=True)
class DiscoveryModelResult:
    proposal: SemanticMemoryDiscovery
    run: ModelRun


@runtime_checkable
class MemoryDiscoveryPlanner(Protocol):
    async def discover(
        self, records: tuple[PersistentMemory, ...],
    ) -> SemanticMemoryDiscovery | DiscoveryModelResult: ...


def discovery_excerpt(row: PersistentMemory) -> str:
    return row.content[:DISCOVERY_TEXT_CHARS]


def verified_groups(
    proposal: SemanticMemoryDiscovery,
    records: tuple[PersistentMemory, ...],
    existing: tuple[PersistentMemory, ...],
) -> list[DiscoveryGroup]:
    """Verify identity, scope and exact quotes from the payload, not semantic entailed truth."""
    indexed = {row.id: row for row in records}
    completed = {frozenset(ref.id for ref in row.lineage) for row in existing if row.lineage}
    groups: list[DiscoveryGroup] = []
    for group in proposal.groups:
        ids = frozenset(ref.id for ref in group.evidence)
        if len(ids) != len(group.evidence) or any(ids <= seen for seen in completed):
            continue
        if any(
            (row := indexed.get(ref.id)) is None or ref.revision != row.revision or
            not ref.quote.strip() or ref.quote not in discovery_excerpt(row)
            for ref in group.evidence
        ):
            continue
        scopes = {_label_key(indexed[ref.id].timeline.scope) for ref in group.evidence}
        # Don't silently merge preferences from different situations into one rule.
        if len(scopes) > 1 and (group.relation != "contrast" or None in scopes):
            continue
        completed.add(ids)
        groups.append(group)
    return groups


def _label_key(label: str | None) -> str | None:
    if not label:
        return None
    return " ".join(unicodedata.normalize("NFKC", label).casefold().split()) or None


def suggested_groups(store: PersistentMemoryStore) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Canonical approved topic and distinct occurrence days; no transcript/model."""
    active = store.active()
    completed = {frozenset(ref.id for ref in row.lineage) for row in active if row.lineage}
    groups: dict[tuple[str, str | None], list[PersistentMemory]] = {}
    labels: dict[tuple[str, str | None], str] = {}
    for row in active:
        timing = row.timeline
        if (row.lineage or timing.is_dated_state or not timing.topic or not timing.occurred_at
                or timing.horizon not in {"ongoing", "episode"}):
            continue
        topic_key = _label_key(timing.topic)
        if topic_key is not None:
            key = (topic_key, _label_key(timing.scope))
            groups.setdefault(key, []).append(row)
            labels.setdefault(key, timing.topic)
    suggestions = []
    for key, rows in groups.items():
        recent_days = {}
        for row in sorted(rows, key=lambda item: item.updated_at, reverse=True):
            assert row.timeline.occurred_at is not None
            recent_days.setdefault(row.timeline.occurred_at.date(), row.id)
        ids = tuple(item for _, item in sorted(recent_days.items(), reverse=True)[:MAX_CONSOLIDATION_SOURCES])
        if len(ids) >= 2 and frozenset(ids) not in completed:
            suggestions.append((labels[key], ids))
    return tuple(suggestions[:3])


def validates_grounding(candidate: ConsolidationCandidate, proposal: SemanticConsolidation) -> bool:
    """Check source coverage and exact quotes; this is not an entailment judgment."""
    records = {row.id: row.content for row in candidate.evidence}
    return (
        len(proposal.evidence) == len(records)
        and {quote.source_id for quote in proposal.evidence} == records.keys()
        and all(quote.quote in records[quote.source_id] for quote in proposal.evidence)
    )


def consolidate_memories(
    store: PersistentMemoryStore, source_ids: tuple[str, ...], *, topic: str | None = None,
) -> ConsolidationCandidate:
    """Prepare a bounded, editable, extractive candidate from reviewed root records."""
    records = tuple(sorted(
        store.consolidation_sources(source_ids),
        key=lambda row: row.timeline.occurred_at.isoformat() if row.timeline.occurred_at else row.created_at,
    ))
    common_topic = records[0].timeline.topic
    if any(row.timeline.topic != common_topic for row in records):
        common_topic = None
    common_scope = records[0].timeline.scope
    if any(row.timeline.scope != common_scope for row in records):
        common_scope = None
    expires = [row.timeline.expires_at for row in records if row.timeline.expires_at is not None]
    timing = MemoryTimeline(
        horizon="temporary" if expires else "ongoing",
        occurred_at=records[-1].timeline.occurred_at,
        expires_at=min(expires) if expires else None,
        topic=topic or common_topic,
        scope=common_scope,
    )
    per_item_chars = 380 // len(records)
    fragments = []
    for row in records:
        date = row.timeline.occurred_at.date().isoformat() if row.timeline.occurred_at else None
        marker = f"{date}の出来事" if date else f"{row.created_at[:10]}に登録"
        excerpt = row.content[:per_item_chars] + ("…" if len(row.content) > per_item_chars else "")
        fragments.append(f"{marker}：{excerpt}")
    return ConsolidationCandidate(
        content=" / ".join(fragments),
        timeline=timing,
        sources=tuple(
            MemorySourceRef(id=row.id, revision=row.revision, content_hash=row.content_hash) for row in records
        ),
        evidence=records,
    )
