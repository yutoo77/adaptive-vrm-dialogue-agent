from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.experience_evidence import safe_user_text
from app.longitudinal_memory import (
    MAX_CONSOLIDATION_SOURCES,
    MAX_DISCOVERY_SOURCES,
    ConsolidationModelResult,
    ConsolidationPlanner,
    DiscoveryGroup,
    DiscoveryModelResult,
    DiscoverySeed,
    GroundingExcerpt,
    MemoryDiscoveryPlanner,
    MemorySourceRef,
    MemoryTimeline,
    SemanticConsolidation,
    SemanticMemoryDiscovery,
    consolidate_memories,
    suggested_groups,
    validates_grounding,
    verified_groups,
)
from app.model_usage import ModelRun
from app.persistent_memory import MemoryFacet, MemoryKind, MemoryRevisionError, PersistentMemory, PersistentMemoryStore
from app.shared_decision_recall import is_local_visual_decision

MemoryId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
CandidateOrigin = Literal["extractive", "semantic"]
ReviewedSources = Annotated[list[DiscoverySeed], Field(min_length=2, max_length=MAX_CONSOLIDATION_SOURCES)]


class _ProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_ids: Annotated[list[MemoryId], Field(min_length=2, max_length=MAX_CONSOLIDATION_SOURCES)]
    expected_sources: ReviewedSources | None = None
    topic: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    allow_external: bool = False


class _ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    content: Annotated[str, Field(min_length=1, max_length=500)]
    timeline: MemoryTimeline
    sources: Annotated[list[MemorySourceRef], Field(min_length=2, max_length=MAX_CONSOLIDATION_SOURCES)]


class _EvidenceItem(BaseModel):
    id: str
    revision: int
    content: str
    timeline: MemoryTimeline


class _ConsolidationResponse(BaseModel):
    content: str
    timeline: MemoryTimeline
    sources: list[MemorySourceRef]
    evidence: list[_EvidenceItem]
    origin: CandidateOrigin
    grounding: list[GroundingExcerpt]
    fallback: Literal["planner_unavailable", "proposal_failed"] | None = None
    model_run: ModelRun | None = None


class _ApprovedItem(_EvidenceItem):
    model_config = ConfigDict(from_attributes=True)

    source: str
    created_at: str
    updated_at: str
    use_count: int
    kind: MemoryKind
    facet: MemoryFacet
    enabled: bool
    lineage: tuple[MemorySourceRef, ...]


class _ApprovalResponse(BaseModel):
    item: _ApprovedItem
    created: bool


class _SuggestedGroup(BaseModel):
    topic: str
    source_ids: tuple[str, ...]


class _DiscoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: Annotated[list[DiscoverySeed], Field(min_length=2, max_length=MAX_DISCOVERY_SOURCES)]
    allow_external: Literal[True]

    @field_validator("allow_external", mode="before")
    @classmethod
    def require_explicit_consent(cls, value: object) -> object:
        if value is not True:
            raise ValueError("外部検索には明示的な許可が必要です。")
        return value


class _DiscoverResponse(BaseModel):
    groups: list[DiscoveryGroup] = Field(default_factory=list)
    attempted_sources: int = 0
    model_run: ModelRun | None = None
    fallback: Literal["planner_unavailable", "insufficient_sources", "discovery_failed"] | None = None


def consolidation_router(
    store: PersistentMemoryStore,
    *,
    planner: ConsolidationPlanner | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/memory-consolidation")
    # Bounded wait and concurrency for user-initiated optional proposals.
    planner_lane = asyncio.Lock()

    @router.get("/suggested", response_model=list[_SuggestedGroup])
    async def suggested() -> list[_SuggestedGroup]:
        return [_SuggestedGroup(topic=topic, source_ids=ids) for topic, ids in suggested_groups(store)]

    @router.post("/discover", response_model=_DiscoverResponse)
    async def discover(request: _DiscoverRequest) -> _DiscoverResponse:
        by_id = {
            row.id: row for row in store.active()
            if not row.lineage and row.timeline.horizon != "temporary"
        }
        if len({item.id for item in request.sources}) != len(request.sources):
            raise _memory_error(422, "invalid_sources", ValueError("異なる記憶を選んでください。"))
        if any(
            (row := by_id.get(seed.id)) is None or row.revision != seed.revision for seed in request.sources
        ):
            raise _memory_error(409, "stale_sources", ValueError("記憶が変更されています。もう一度確認してください。"))
        records = tuple(
            row for seed in request.sources if _safe_to_discover(row := by_id[seed.id])
        )
        if not isinstance(planner, MemoryDiscoveryPlanner):
            return _DiscoverResponse(fallback="planner_unavailable")
        if len(records) < 2:
            return _DiscoverResponse(fallback="insufficient_sources")
        attempted = 0
        model_run = None
        try:
            async with asyncio.timeout(12), planner_lane:
                _check_current(store, records)
                attempted = len(records)
                result = await planner.discover(records)
                if isinstance(result, DiscoveryModelResult):
                    model_run, result = result.run, result.proposal
                result = SemanticMemoryDiscovery.model_validate(result)
        except HTTPException:
            raise
        except Exception:
            # Never surface provider payload or write candidate state on failure.
            return _DiscoverResponse(attempted_sources=attempted, model_run=model_run, fallback="discovery_failed")

        _check_current(store, records)
        return _DiscoverResponse(
            groups=verified_groups(result, records, store.active()), attempted_sources=attempted, model_run=model_run,
        )

    @router.post("/propose", response_model=_ConsolidationResponse)
    async def propose(request: _ProposeRequest) -> _ConsolidationResponse:
        try:
            candidate = consolidate_memories(store, tuple(request.source_ids), topic=request.topic)
        except MemoryRevisionError as error:
            raise _memory_error(409, "stale_sources", error) from error
        except ValueError as error:
            raise _memory_error(422, "invalid_sources", error) from error

        if request.expected_sources is not None and (
            len(request.expected_sources) != len(candidate.sources) or
            {(seed.id, seed.revision) for seed in request.expected_sources} !=
            {(ref.id, ref.revision) for ref in candidate.sources}
        ):
            raise _memory_error(409, "stale_sources", ValueError("統合元の記憶が変更されています。"))

        origin: CandidateOrigin = "extractive"
        content = candidate.content
        grounding: list[GroundingExcerpt] = []
        model_run = None
        fallback: Literal["planner_unavailable", "proposal_failed"] | None = None
        if request.allow_external:
            if planner is None:
                fallback = "planner_unavailable"
            else:
                try:
                    async with asyncio.timeout(12), planner_lane:
                        _check_current(store, candidate.evidence)
                        result = await planner.synthesize(candidate)
                        if isinstance(result, ConsolidationModelResult):
                            model_run = result.run
                            result = result.proposal
                        result = SemanticConsolidation.model_validate(result)
                except HTTPException:
                    raise
                except Exception:
                    # A failed optional model must not block extractive review or leak provider error text.
                    fallback = "proposal_failed"
                else:
                    if validates_grounding(candidate, result):
                        origin, content, grounding = "semantic", result.content, result.evidence
                    else:
                        fallback = "proposal_failed"
        _check_current(store, candidate.evidence)
        return _ConsolidationResponse(
            content=content, timeline=candidate.timeline, sources=list(candidate.sources),
            evidence=[
                _EvidenceItem(id=row.id, revision=row.revision, content=row.content, timeline=row.timeline)
                for row in candidate.evidence
            ],
            origin=origin, grounding=grounding, fallback=fallback,
            model_run=model_run,
        )

    @router.post("/approve", response_model=_ApprovalResponse)
    async def approve(request: _ApproveRequest) -> _ApprovalResponse:
        try:
            item, created = store.create_consolidated(
                request.content, tuple(request.sources), timeline=request.timeline,
            )
        except MemoryRevisionError as error:
            raise _memory_error(409, "stale_sources", error) from error
        except ValueError as error:
            raise _memory_error(422, "invalid_consolidation", error) from error
        return _ApprovalResponse(item=_ApprovedItem.model_validate(item), created=created)

    return router


def _check_current(store: PersistentMemoryStore, records: tuple[PersistentMemory, ...]) -> None:
    snapshots = {row.id: (row.revision, row.content) for row in records}
    if store.current_versions(snapshots) != snapshots.keys():
        raise _memory_error(409, "stale_sources", ValueError("統合元が変更されています。もう一度確認してください。"))


def _safe_to_discover(row: PersistentMemory) -> bool:
    return not is_local_visual_decision(row) and all(
        safe_user_text(value) for value in (row.content, row.timeline.topic, row.timeline.scope) if value
    )


def _memory_error(status: int, code: str, error: ValueError) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": str(error)})
