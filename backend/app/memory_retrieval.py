from __future__ import annotations

import asyncio
import math
import re
import struct
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol
from urllib.parse import urlsplit

import httpx

from app.conversation import MemoryProvenance, MemorySnippet
from app.living_policy import MemoryQuery
from app.longitudinal_memory import _label_key
from app.memory_fields import FieldSlot, explicit_field_evidence, select_field_evidence
from app.memory_relevance import (
    EvidenceQuery,
    asks_for_prior_decision,
    is_inventory_request,
    links_current_constraint_and_prior_decision,
    names_constraint,
    prior_decision_scores,
    sparse_scores,
    topical_record_recall_scores,
    typed_color_fields,
    wants_multiple,
    without_clock_minutes,
)
from app.memory_timeline import includes_past, overlapping_series, state_series, temporal_match
from app.persistent_memory import PersistentMemory, PersistentMemoryStore, normalize_for_retrieval
from app.shared_decision_recall import (
    DecisionScope,
    VisualEpisodeRecall,
    decision_scope,
    declines_prior_decision,
    is_local_visual_decision,
    is_outbound_visual_episode,
    is_owner_text_decision,
    is_shared_decision,
    named_decision_aliases,
    requires_shared_decision_evidence,
    visual_episode_visible,
)

RetrievalReason = Literal["direct_recall", "lexical", "semantic", "hybrid", "approved_field"]
RetrievalMode = Literal["lexical", "dense", "hybrid"]
EpisodePermission = Literal["none", "owner_text", "foreground_openai", "local"]
_EMBED_BATCH_LIMIT = 16
_MODEL_THRESHOLDS = {"embeddinggemma": 0.40, "bge-m3": 0.55}
_DENSE_RUNNER_UP_MARGIN = 0.045


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    async def cache_identity(self) -> str: ...

    async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]: ...


class EmbeddingError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class OllamaEmbeddingProvider:
    model: str = "embeddinggemma"
    base_url: str = "http://127.0.0.1:11434"
    dimensions: int = 768

    def __post_init__(self) -> None:
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
        ):
            raise ValueError("Ollama embeddings require a plain loopback HTTP endpoint.")
        if parsed.port == 0:
            raise ValueError("Ollama embedding port must be positive.")
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,80}", self.model) or "cloud" in self.model.lower():
            raise ValueError("Ollama embeddings require an installed local model tag.")
        if not 1 <= self.dimensions <= 4096:
            raise ValueError("Embedding dimensions must be between 1 and 4096.")

    def _client(self) -> httpx.AsyncClient:
        # The endpoint is plain loopback HTTP and redirects are forbidden; no system CA scan is needed.
        return httpx.AsyncClient(
            base_url=self.base_url, trust_env=False, follow_redirects=False, verify=False, timeout=30.0,
        )

    async def cache_identity(self) -> str:
        tag = self.model if ":" in self.model else f"{self.model}:latest"
        async with self._client() as client:
            response = await client.get("/api/tags")
            response.raise_for_status()
            payload = response.json()
        for model in payload["models"]:
            if model.get("name") != tag or model.get("remote_model") or model.get("remote_host"):
                continue
            digest = model.get("digest")
            if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest):
                return f"ollama:{tag}:{digest}:retrieval-v1"
        # Never send texts to an uninstalled or cloud-backed model.
        raise EmbeddingError("embedding_model_unavailable")

    async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        if self.model.partition(":")[0] == "embeddinggemma":
            inputs = [f"task: search result | query: {query}", *(f"title: none | text: {s}" for s in documents)]
        else:
            inputs = [query, *documents]
        async with self._client() as client:
            response = await client.post("/api/embed", json={
                "model": self.model, "input": inputs, "truncate": False, "dimensions": self.dimensions,
                "options": {"num_gpu": 0}, "keep_alive": "3m",
            })
            response.raise_for_status()
            vectors = response.json()["embeddings"]
        return tuple(tuple(vector) for vector in vectors)


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    id: str
    revision: int
    score: float
    reason: RetrievalReason


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    hits: tuple[RetrievalHit, ...] = ()
    snippets: tuple[MemorySnippet, ...] = ()
    mode: RetrievalMode = "lexical"
    fallback: str | None = None
    considered: int = 0
    excluded: int = 0
    query_mode: str = "literal"
    selection: Literal["selected", "no_candidate", "missing_evidence", "general_question", "ambiguous"] = "no_candidate"
    window: MemoryQuery | None = None
    fields: tuple[FieldSlot, ...] | None = None
    decision_scope: DecisionScope | None = None
    implicit_episode: tuple[str, str, EpisodePermission] | None = None
    visual_episode_recall: VisualEpisodeRecall = "local"


class MemoryRetriever:
    """Immutable row snapshots across awaited local model calls; revalidate at dispatch."""

    def __init__(
        self,
        store: PersistentMemoryStore,
        provider: EmbeddingProvider | None = None,
        *,
        dense_threshold: float | None = None,
        timeout_seconds: float = 4.0,
    ) -> None:
        if dense_threshold is None:
            name = provider.model.partition(":")[0] if provider is not None else ""
            dense_threshold = _MODEL_THRESHOLDS.get(name, 0.62)
        if not 0 < dense_threshold <= 1 or not 0 < timeout_seconds <= 30:
            raise ValueError("Invalid memory retrieval limits.")
        self.store = store
        self.provider = provider
        self.dense_threshold = dense_threshold
        self.timeout_seconds = timeout_seconds
        self._embedding_lane = asyncio.Lock()

    def retrieve_shared_decision(
        self, message: str, query: MemoryQuery, topics: tuple[str, ...], *,
        visual_episode_recall: VisualEpisodeRecall = "local",
    ) -> RetrievalResult | None:
        rows = tuple(
            row for row in self.store.active() if visual_episode_visible(row, visual_episode_recall)
        )
        aliases = named_decision_aliases(message, rows) if not topics else ()
        scope = decision_scope(message, topics, query.on_date, self.store.clock_now(), aliases=aliases)
        if scope is None:
            if not requires_shared_decision_evidence(message):
                return None
            return RetrievalResult(query_mode="shared_decision", selection="missing_evidence")
        # Keep the old named-recall path where dates are unspecific. For "yesterday" an
        # undated note with the same label cannot substitute for a removed decision.
        if scope.topics and not any(
            is_shared_decision(row) and _label_key(row.timeline.topic) in scope.topics for row in rows
        ):
            if requires_shared_decision_evidence(message):
                return RetrievalResult(query_mode="shared_decision", selection="missing_evidence")
            return None
        if len(scope.topics) > 1:
            return RetrievalResult(query_mode="shared_decision", selection="ambiguous")
        return self.revalidate(replace(self._resolve_decision_scope(scope, rows),
                                       visual_episode_recall=visual_episode_recall))

    def _resolve_decision_scope(self, scope: DecisionScope, rows: tuple[PersistentMemory, ...]) -> RetrievalResult:
        matches = [row for row in rows if scope.matches(row)]
        if len(matches) != 1:
            return RetrievalResult(
                query_mode="shared_decision", considered=len(rows), excluded=len(rows),
                selection="ambiguous" if matches else "missing_evidence", decision_scope=scope,
            )
        return replace(
            _selected([(matches[0], 1.0, "direct_recall")], 1, considered=len(rows), at=self.store.clock_now()),
            query_mode="shared_decision", decision_scope=scope,
        )

    async def retrieve(
        self, query: str, limit: int = 3, *, strategy: RetrievalMode = "hybrid", plan: MemoryQuery | None = None,
        fields_only: bool = False, episode_permission: EpisodePermission = "none",
        visual_episode_recall: VisualEpisodeRecall = "local",
    ) -> RetrievalResult:
        if plan and plan.mode == "no_retrieval":
            return RetrievalResult(query_mode=plan.mode)
        query_mode = plan.mode if plan else "literal"
        bounded_query = (plan.text if plan else query).strip()[:1000]
        normalized = normalize_for_retrieval(bounded_query)
        if len(normalized) < 2:
            return RetrievalResult(query_mode=query_mode)
        limit = max(1, min(5, limit))
        at = self.store.clock_now()
        snapshot = tuple(row for row in self.store.active(include_historical=True)
                         if visual_episode_visible(row, visual_episode_recall))
        # Keep only the time/scene constraint for later revalidation, not a copy of the query text.
        window = replace(plan, text="", required_topics=()) if plan else None
        strengths = {
            item.id: (item, temporal_match(item, plan, at)) for item in snapshot
        }
        visible = tuple(item for item, bias in strengths.values() if bias is not None)
        if not visible:
            return RetrievalResult(query_mode=query_mode)
        if is_inventory_request(normalize_for_retrieval(query)):
            if fields_only:
                return RetrievalResult(query_mode=query_mode)
            if visual_episode_recall != "local":
                # The new grant is for a relevant shared experience, not a memory dump.
                visible = tuple(row for row in visible if not is_local_visual_decision(row))
            return self.revalidate(replace(_selected(
                [(m, 1.0, "direct_recall") for m in visible], limit, considered=len(visible), at=at,
            ), query_mode=query_mode, window=window, visual_episode_recall=visual_episode_recall))
        # Episodes can provide context, never stand in for typed fields or current facts.
        # Only dialogue supplies the additional permission; background callers default to none.
        episodes = tuple(
            row for row in visible if _episode_allowed(row, episode_permission, at)
        ) if not declines_prior_decision(query) else ()
        snapshot = tuple(item for item in snapshot if not is_shared_decision(item))
        visible = tuple(item for item in visible if not is_shared_decision(item))
        requirement = EvidenceQuery.classify(
            query[:1000], bounded_query, visible, plan,
            topic_catalog=tuple(item.timeline.topic for item in (*snapshot, *episodes) if item.timeline.topic),
        )
        if requirement.bypass:
            return RetrievalResult(
                query_mode=query_mode, considered=len(visible), excluded=len(visible), selection="general_question",
            )
        numbers = _quantities(query)
        labels = _declared_attributes(snapshot, requirement)
        color_fields, color_slots = typed_color_fields(query, labels) if (
            requirement.facets and requirement.facets[0].kind == "color"
        ) else (set(), set())
        if color_fields and not color_slots:
            return RetrievalResult(
                query_mode=query_mode, considered=len(visible), excluded=len(visible),
                selection="ambiguous" if len(color_fields) > 1 else "missing_evidence",
            )
        requested_attributes = color_slots or _requested_attributes(query, labels)
        compound = bool(
            len(requirement.known_topics) == 1 and requested_attributes
            and (plan is None or (plan.on_date is None and plan.temporal in {None, "current"}))
            and links_current_constraint_and_prior_decision(query)
        )
        explicit = explicit_field_evidence(query[:1000], snapshot, visible, requirement, window, at, limit) if (
            not compound
        ) else None
        if explicit is not None:
            if explicit.status != "selected" or any(
                _quantity_conflict(numbers, _quantities(row.content)) for row in explicit.rows
            ):
                return RetrievalResult(
                    query_mode=query_mode, considered=len(visible), excluded=len(visible),
                    selection="ambiguous" if explicit.status == "ambiguous" else "missing_evidence",
                    fields=explicit.slots,
                )
            selected = _selected(
                [(row, 1.0, "approved_field") for row in explicit.rows], limit, considered=len(visible), at=at,
            )
            return self.revalidate(replace(selected, query_mode=query_mode, window=window, fields=explicit.slots))
        if fields_only:
            return RetrievalResult(query_mode=query_mode)
        past_decision = (
            len(requirement.known_topics) == 1 and not requested_attributes and not requirement.facets
            and plan is not None and plan.temporal == "past" and plan.on_date is None
            and asks_for_prior_decision(query)
        )
        eligible = tuple(
            row for row in visible if requirement.supports(
                row, require_facet=not compound and _label_key(row.timeline.attribute) not in color_slots,
                # A declared project-wide budget can constrain a subtask even if its note does not name that subtask.
                # A color component was already resolved against the declared label, not the note's prose.
                require_subject=(not compound or _label_key(row.timeline.attribute) not in requested_attributes)
                and _label_key(row.timeline.attribute) not in color_slots,
            )
            and not _quantity_conflict(numbers, _quantities(row.content))
        )
        decisions = {
            row_id: score for row_id, score in prior_decision_scores(
                bounded_query, requirement.known_topics, eligible,
            ).items() if score > 0
        } if compound or past_decision else {}
        memories = tuple(
            row for row in eligible if (not past_decision or row.id in decisions)
            and (not requested_attributes or _label_key(row.timeline.attribute) in requested_attributes
                 or row.id in decisions)
        )
        matches_by_topic = {_label_key(label) for label in requirement.known_topics}
        episode_candidates = tuple(
            row for row in episodes if requirement.supports(row, require_facet=False)
            and (not matches_by_topic or _label_key(row.timeline.topic) in matches_by_topic)
        ) if (
            not requested_attributes and not requirement.facets and not compound and not past_decision
            and (plan is None or plan.temporal != "current")
        ) else ()
        if not (memories or episode_candidates):
            return RetrievalResult(
                query_mode=query_mode, considered=len(visible), excluded=len(visible), selection="missing_evidence",
            )
        topical_scores = topical_record_recall_scores(query[:1000], memories) if (
            query_mode == "literal" and not (requirement.topics or requirement.facets or requested_attributes)
            and (plan is None or (plan.on_date is None and plan.temporal is None))
        ) else None
        lexical = sparse_scores(bounded_query, memories) if topical_scores is None else topical_scores
        _use_declared_labels(lexical, memories, requirement, requested_attributes)
        for row_id, score in decisions.items():
            lexical[row_id] = max(lexical[row_id], score)
        for row in episode_candidates:
            # Prefer a declared subject as an index key; semantic matches without it need a strong vector margin.
            lexical[row.id] = .65 if _label_key(row.timeline.topic) in matches_by_topic else 0.0

        conflicted = overlapping_series(visible, plan, at)

        dense: dict[str, float] = {}
        fallback = None
        mode: RetrievalMode = "lexical"
        if self.provider is not None and strategy != "lexical":
            try:
                async with asyncio.timeout(self.timeout_seconds), self._embedding_lane:
                    dense = await self._embed(bounded_query, (*memories, *episode_candidates), lexical)
                mode = strategy
                if len(dense) < len(memories) + len(episode_candidates):
                    fallback = "partial_index"
            except TimeoutError:
                fallback = "embedding_timeout"
            except (EmbeddingError, httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError, OverflowError):
                fallback = "embedding_unavailable"

        ranked = []
        for memory in memories:
            match = 0.0 if mode == "dense" else lexical[memory.id]
            cosine = dense.get(memory.id, -1)
            semantic = cosine >= self.dense_threshold
            if match <= 0 and not semantic:
                continue
            score = match + (cosine if semantic else 0) + (strengths[memory.id][1] or 0.0)
            reason: RetrievalReason = "hybrid" if match and semantic else "lexical" if match else "semantic"
            ranked.append((memory, score, reason))
        ranked.sort(key=lambda item: item[1], reverse=True)
        multiple = (
            compound or past_decision or wants_multiple(query) or (plan is not None and plan.temporal == "comparison")
        )
        had_conflict = bool(ranked) and state_series(ranked[0][0]) in conflicted
        if conflicted:
            ranked = [hit for hit in ranked if state_series(hit[0]) not in conflicted]
        if had_conflict and (not multiple or not ranked):
            return RetrievalResult(
                mode=mode, fallback=fallback, considered=len(visible), excluded=len(visible),
                query_mode=query_mode, selection="ambiguous",
            )
        if ranked and not multiple:
            top, best, first_reason = ranked[0]
            if first_reason == "semantic" and _has_close_neighbor(top, dense):
                return RetrievalResult(
                    mode=mode, fallback=fallback, considered=len(visible), excluded=len(visible),
                    query_mode=query_mode, selection="ambiguous",
                )
            # Never pad a strong hit with loosely similar notes merely to fill the context window.
            ranked = [ranked[0], *(row for row in ranked[1:] if row[1] >= max(0.18, best * 0.58))]
        if len(ranked) >= 2 and plan is not None and plan.temporal == "comparison" and limit >= 2:
            _prefer_state_pair(ranked, at)
        if compound or past_decision:
            paired = _compound_slots(ranked, requested_attributes, decisions, query)
            if past_decision and ranked and not paired:
                return RetrievalResult(
                    mode=mode, fallback=fallback, considered=len(visible), excluded=len(visible),
                    query_mode=query_mode, selection="ambiguous",
                )
            ranked = paired
        episode = _supporting_episode(
            episode_candidates, matches_by_topic, dense, threshold=max(.72, self.dense_threshold + .1),
        )
        implicit_episode = None
        if episode is not None and len(ranked) < limit:
            row = episode[0]
            ranked.append(episode)  # Supplemental, behind any applicable current facts.
            assert row.timeline.topic is not None
            implicit_episode = (row.id, row.timeline.topic, episode_permission)
        result = _selected(ranked, limit, mode, fallback, considered=len(visible) + len(episode_candidates), at=at)
        if topical_scores is not None and not result.hits:
            result = replace(result, selection="missing_evidence")
        return self.revalidate(replace(result, query_mode=query_mode, window=window, implicit_episode=implicit_episode,
                                       visual_episode_recall=visual_episode_recall))

    def revalidate(self, result: RetrievalResult) -> RetrievalResult:
        if not result.hits:
            return result
        if result.decision_scope is not None:
            rows = tuple(row for row in self.store.active()
                         if visual_episode_visible(row, result.visual_episode_recall))
            current = replace(self._resolve_decision_scope(result.decision_scope, rows),
                              visual_episode_recall=result.visual_episode_recall)
            if current.hits != result.hits or current.snippets != result.snippets:
                # In-flight results cannot switch to a newly approved or edited decision.
                return replace(
                    current, hits=(), snippets=(), excluded=current.considered,
                    selection="ambiguous" if current.selection == "ambiguous" else "missing_evidence",
                )
            return current
        contents = {item.id: item.content for item in result.snippets}
        versions = {hit.id: (hit.revision, contents[hit.id]) for hit in result.hits}
        snippets = result.snippets
        check_series = any(item.provenance and item.provenance.attribute for item in result.snippets)
        if includes_past(result.window) or check_series:
            # A new competing value can change retrieval without changing any selected row's revision.
            at = self.store.clock_now()
            available = tuple(
                row for row in self.store.active(include_historical=includes_past(result.window))
                if temporal_match(row, result.window, at) is not None
                and visual_episode_visible(row, result.visual_episode_recall)
            )
            if result.fields:
                still_selected = select_field_evidence(
                    result.fields, available, EvidenceQuery((), (), (), result.window.scene if result.window else None),
                    result.window, at, len(result.hits),
                )
                if tuple(row.id for row in still_selected.rows) != tuple(hit.id for hit in result.hits):
                    return replace(
                        result, hits=(), snippets=(), excluded=result.considered,
                        selection=still_selected.status if still_selected.status != "selected" else "missing_evidence",
                    )
            conflicts = overlapping_series(available, result.window, at)
            valid = {
                row.id for row in available if versions.get(row.id) == (row.revision, row.content)
                and state_series(row) not in conflicts
            }
            rows = {row.id: row for row in available if row.id in valid}
            snippets = tuple(_snippet(rows[item.id], at) for item in result.snippets if item.id in rows)
        else:
            valid = self.store.current_versions(versions)
        if result.implicit_episode:
            episode_id, topic, permission = result.implicit_episode
            at = self.store.clock_now()
            competing = [
                row.id for row in self.store.active() if _episode_allowed(row, permission, at)
                and temporal_match(row, result.window, at) is not None
                and _label_key(row.timeline.topic) == _label_key(topic)
            ]
            if competing != [episode_id]:
                valid.discard(episode_id)
        hits = tuple(hit for hit in result.hits if hit.id in valid)
        if result.fields and len(hits) != len(result.hits):
            return replace(result, hits=(), snippets=(), excluded=result.considered, selection="missing_evidence")
        return replace(
            result,
            hits=hits,
            snippets=tuple(item for item in snippets if item.id in valid),
            excluded=result.excluded + len(result.hits) - len(hits),
            selection=result.selection if hits or not result.hits else "no_candidate",
        )

    async def _embed(
        self,
        query: str,
        memories: tuple[PersistentMemory, ...],
        lexical: dict[str, float],
    ) -> dict[str, float]:
        provider = self.provider
        assert provider is not None
        dimensions = provider.dimensions
        identity = await provider.cache_identity()
        cache = self.store.read_embedding_cache(identity, dimensions)
        vectors: dict[str, tuple[float, ...]] = {}
        for memory in memories:
            cached = cache.get(memory.id)
            if cached is None:
                continue
            revision, content_hash, vector = cached
            if revision == memory.revision and content_hash == memory.content_hash and len(vector) == dimensions * 4:
                try:
                    vectors[memory.id] = _unit_vector(struct.unpack(f"<{dimensions}f", vector), dimensions)
                except EmbeddingError:
                    continue
        # First uncached queries only index a bounded batch, prioritizing likely lexical matches.
        missing = sorted(
            (memory for memory in memories if memory.id not in vectors), key=lambda m: lexical[m.id], reverse=True,
        )[:_EMBED_BATCH_LIMIT]
        encoded = await provider.embed(query, tuple(memory.content for memory in missing))
        if len(encoded) != 1 + len(missing):
            raise EmbeddingError("embedding_invalid_shape")
        query_vector = _unit_vector(encoded[0], dimensions)
        cache_writes = []
        for memory, raw_vector in zip(missing, encoded[1:], strict=True):
            vector = _unit_vector(raw_vector, dimensions)
            vectors[memory.id] = vector
            cache_writes.append((memory, struct.pack(f"<{dimensions}f", *vector)))
        # A same-tag model replacement must not poison the cache with a different vector space.
        if identity != await provider.cache_identity():
            raise EmbeddingError("embedding_model_changed")
        self.store.write_embedding_cache(identity, dimensions, cache_writes)
        return {
            memory_id: max(-1.0, min(1.0, math.fsum(
                x * y for x, y in zip(query_vector, vector, strict=True)
            )))
            for memory_id, vector in vectors.items()
        }

    async def bounded_semantic_scores(
        self, query: str, rows: tuple[PersistentMemory, ...], *, timeout: float = 1.0,
    ) -> dict[tuple[str, int], float]:
        """On-device, uncached comparison. Never reinsert vectors for deleted versions."""
        scores = await self.bounded_text_scores(query, tuple(row.content for row in rows), timeout=timeout)
        return {(row.id, row.revision): score for row, score in zip(rows, scores, strict=True)} if scores else {}

    async def bounded_text_scores(self, query: str, documents: tuple[str, ...], *, timeout: float) -> tuple[float, ...]:
        """Reusable local comparison with no persistent cache."""
        provider = self.provider
        if provider is None or not documents or len(documents) > _EMBED_BATCH_LIMIT:
            return ()
        try:
            async with asyncio.timeout(timeout), self._embedding_lane:
                identity = await provider.cache_identity()
                dimensions = provider.dimensions
                vectors = await provider.embed(query[:1000], documents)
                if len(vectors) != len(documents) + 1 or identity != await provider.cache_identity():
                    return ()
                reference = _unit_vector(vectors[0], dimensions)
                return tuple(
                    math.fsum(
                        a * b for a, b in zip(reference, _unit_vector(vector, dimensions), strict=True)
                    )
                    for vector in vectors[1:]
                )
        except (TimeoutError, EmbeddingError, httpx.HTTPError, AttributeError, KeyError,
                TypeError, ValueError, OverflowError):
            return ()


def _unit_vector(vector: tuple[float, ...], dimensions: int) -> tuple[float, ...]:
    if len(vector) != dimensions or not all(
        type(value) in {float, int} and math.isfinite(value) for value in vector
    ):
        raise EmbeddingError("embedding_invalid_vector")
    norm = math.hypot(*vector)
    if norm <= 0 or not math.isfinite(norm):
        raise EmbeddingError("embedding_invalid_norm")
    return tuple(value / norm for value in vector)


def _has_close_neighbor(top: PersistentMemory, dense: dict[str, float]) -> bool:
    score = dense[top.id]
    return any(score - value < _DENSE_RUNNER_UP_MARGIN for row_id, value in dense.items() if row_id != top.id)


def _episode_allowed(row: PersistentMemory, permission: EpisodePermission, at: datetime) -> bool:
    occurred_at = row.timeline.occurred_at
    return (
        is_shared_decision(row) and occurred_at is not None and occurred_at <= at and row.timeline.topic is not None
        and (
            permission == "local"
            or (permission in {"owner_text", "foreground_openai"} and is_owner_text_decision(row))
            or (permission == "foreground_openai" and is_outbound_visual_episode(row))
        )
    )


def _supporting_episode(
    rows: tuple[PersistentMemory, ...], named: set[str | None], dense: dict[str, float], *, threshold: float,
) -> tuple[PersistentMemory, float, RetrievalReason] | None:
    if named:
        return (rows[0], .65, "lexical") if len(rows) == 1 else None
    scored = sorted(((dense.get(row.id, -1.0), row) for row in rows), key=lambda pair: pair[0], reverse=True)
    if not scored or scored[0][0] < threshold:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < _DENSE_RUNNER_UP_MARGIN:
        return None
    score, row = scored[0]
    return row, score, "semantic"


def _declared_attributes(rows: tuple[PersistentMemory, ...], requirement: EvidenceQuery) -> set[str]:
    known = {_label_key(label) for label in requirement.known_topics}
    return {
        key[2] for row in rows if (key := state_series(row)) is not None and key[0] in known
    }


def _requested_attributes(query: str, labels: set[str]) -> set[str]:
    literal = _label_key(query) or ""
    return {
        key for key in labels if names_constraint(key, literal) or (
            key in literal and (
                len(key) >= 2 or re.search(rf"{re.escape(key)}(?:は|を|だけ|も|について|[?？])", literal)
            )
        )
    }


def _use_declared_labels(
    scores: dict[str, float], rows: tuple[PersistentMemory, ...], requirement: EvidenceQuery,
    requested: set[str],
) -> None:
    """An approved exact topic + attribute identifies facts even if their body omits the labels."""
    topics = {_label_key(label) for label in requirement.known_topics}
    if not topics:
        return
    for row in rows:
        if _label_key(row.timeline.topic) not in topics:
            continue
        if requirement.facets or _label_key(row.timeline.attribute) in requested:
            scores[row.id] = max(scores[row.id], .82)


def _prefer_state_pair(ranked: list[tuple[PersistentMemory, float, RetrievalReason]], at: datetime) -> None:
    key = state_series(ranked[0][0])
    if key is None:
        return
    matching = [item for item in ranked if state_series(item[0]) == key and item[0].timeline.is_dated_state]
    now = next((item for item in matching if item[0].timeline.usable_at(at)), None)
    ended = [item for item in matching if not item[0].timeline.usable_at(at)]
    if now is None or not ended:
        return
    prior = max(ended, key=lambda item: item[0].timeline.valid_until or at)
    picked = {prior[0].id, now[0].id}
    ranked[:] = [prior, now, *(item for item in ranked if item[0].id not in picked)]


def _compound_slots(
    ranked: list[tuple[PersistentMemory, float, RetrievalReason]], attributes: set[str],
    decisions: dict[str, float], query: str,
) -> list[tuple[PersistentMemory, float, RetrievalReason]]:
    selected: list[tuple[PersistentMemory, float, RetrievalReason]] = []
    for attr in sorted(attributes, key=lambda value: query.find(value)):
        choices = [item for item in ranked if _label_key(item[0].timeline.attribute) == attr]
        if len(choices) > 1:
            literal = _label_key(query) or ""
            choices = [item for item in choices if (scope := _label_key(item[0].timeline.scope)) and scope in literal]
        if len(choices) == 1:
            selected.append(choices[0])
    past = sorted((item for item in ranked if item[0].id in decisions), key=lambda item: -decisions[item[0].id])
    if past and (len(past) == 1 or decisions[past[0][0].id] - decisions[past[1][0].id] >= .06):
        if not any(item[0].id == past[0][0].id for item in selected):
            selected.insert(0, past[0])
    return selected


_QUANTITY = re.compile(
    r"(?<![\d.,+-])([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
    r"(件|分|時間|回|個|人|冊|枚|本|台|kg|km|円)",
    re.IGNORECASE,
)


def _quantities(value: str) -> dict[str, set[Decimal]]:
    values: dict[str, set[Decimal]] = {}
    normalized = without_clock_minutes(unicodedata.normalize("NFKC", value))
    for number, unit in _QUANTITY.findall(normalized):
        values.setdefault(unit.lower(), set()).add(Decimal(number.replace(",", "")))
    return values


def _quantity_conflict(query: dict[str, set[Decimal]], candidate: dict[str, set[Decimal]]) -> bool:
    return any(query[unit].isdisjoint(candidate[unit]) for unit in query.keys() & candidate.keys())


def _selected(
    ranked: list[tuple[PersistentMemory, float, RetrievalReason]],
    limit: int,
    mode: RetrievalMode = "lexical",
    fallback: str | None = None,
    *,
    considered: int,
    at: datetime,
) -> RetrievalResult:
    selected = ranked[:limit]
    return RetrievalResult(
        hits=tuple(
            RetrievalHit(memory.id, memory.revision, round(score, 4), reason)
            for memory, score, reason in selected
        ),
        snippets=tuple(_snippet(memory, at) for memory, _, _ in selected),
        mode=mode,
        fallback=fallback,
        considered=considered,
        excluded=considered - len(selected),
        selection="selected" if selected else "no_candidate",
    )


def _snippet(memory: PersistentMemory, at: datetime) -> MemorySnippet:
    timeline = memory.timeline
    if timeline.horizon == "episode":
        temporal_status = "event"
    elif timeline.is_dated_state:
        temporal_status = "former_state" if timeline.valid_until and timeline.valid_until <= at else "current_state"
    else:
        temporal_status = "undated"
    return MemorySnippet(memory.id, memory.content, MemoryProvenance(
        kind=memory.kind, horizon=timeline.horizon, topic=timeline.topic, scope=timeline.scope,
        occurred_at=timeline.occurred_at.isoformat() if timeline.occurred_at else None,
        reviewed_summary=bool(memory.lineage),
        learning_origin=memory.automatic_evidence.origin if memory.automatic_evidence else None,
        recorded_at=memory.created_at,
        attribute=timeline.attribute,
        valid_from=timeline.valid_from.isoformat() if timeline.valid_from else None,
        valid_until=timeline.valid_until.isoformat() if timeline.valid_until else None,
        revision=memory.revision,
        edited_at=memory.updated_at if memory.revision > 1 else None,
        temporal_status=temporal_status,
    ))
