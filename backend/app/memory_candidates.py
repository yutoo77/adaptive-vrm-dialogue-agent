from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Protocol

from app.embodied_feedback import classify_wave_feedback, is_shared_episode
from app.persistent_memory import (
    MemoryFacet,
    MemoryKind,
    PersistentMemory,
    extract_explicit_memory,
    normalize_for_retrieval,
)

CandidateMatchReason = Literal["duplicate", "same_facet"]


class MemoryReadView(Protocol):
    def list(self, limit: int = 200) -> tuple[PersistentMemory, ...]: ...


@dataclass(frozen=True, slots=True)
class CandidateMatch:
    id: str
    revision: int
    reason: CandidateMatchReason
    content: str
    enabled: bool


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    content: str
    kind: MemoryKind
    facet: MemoryFacet
    matches: tuple[CandidateMatch, ...]


_SELF = r"(?:私は|わたしは|僕は|ぼくは|自分は)"
_PATTERNS: tuple[tuple[MemoryKind, MemoryFacet, re.Pattern[str]], ...] = (
    ("semantic", "goal", re.compile(rf"^{_SELF}.{{2,150}}(?:を目指しています|が目標です|を目標にしています)$")),
    ("semantic", "preference", re.compile(rf"^{_SELF}.{{1,150}}(?:が好きです|を好みます|だと助かります)$")),
    ("semantic", "project", re.compile(rf"^{_SELF}.{{2,150}}(?:を勉強しています|を開発しています|を制作しています)$")),
    ("episodic", "detail", re.compile(rf"^{_SELF}.{{2,150}}(?:で発表しました|に参加しました|を完成させました)$")),
)
_SKIP = re.compile(
    r"[?？「」『』\"\x60]|もし|仮に|例えば|今日だけ|今だけ|(?:好き|目標)かも|"
    r"パスワード|暗証番号|秘密鍵|api\s*キー|token|住所|電話番号|[\w.+-]+@[\w.-]+",
    re.IGNORECASE,
)


def propose_memory(message: str, store: MemoryReadView) -> MemoryCandidate | None:
    """One bounded exact user span, no model call and no SQLite write."""
    if extract_explicit_memory(message) is not None or _SKIP.search(message):
        return None
    # Compound requests are not inferred into a durable paraphrase. Only the selected sentence is proposed.
    for sentence in re.split(r"[。\n]", message):
        content = sentence.strip()
        if len(content) > 180:
            continue
        if classify_wave_feedback(content) is not None:
            return MemoryCandidate(content, "semantic", "preference", compare_candidate(content, "preference", store))
        if is_shared_episode(content):
            return MemoryCandidate(content, "episodic", "detail", compare_candidate(content, "detail", store))
        for kind, facet, pattern in _PATTERNS:
            if pattern.fullmatch(content):
                return MemoryCandidate(content, kind, facet, compare_candidate(content, facet, store))
    return None


def compare_candidate(
    content: str, facet: MemoryFacet, store: MemoryReadView,
) -> tuple[CandidateMatch, ...]:
    normalized = normalize_for_retrieval(content)
    wave_feedback = facet == "preference" and classify_wave_feedback(content) is not None
    shared_episode = facet == "detail" and is_shared_episode(content)
    matches = []
    for memory in store.list(limit=500):
        if normalize_for_retrieval(memory.content) == normalized:
            reason: CandidateMatchReason = "duplicate"
        elif wave_feedback:
            if not (
                memory.enabled and memory.kind == "semantic" and memory.facet == "preference"
                and classify_wave_feedback(memory.content)
            ):
                continue
            reason = "same_facet"
        elif shared_episode or classify_wave_feedback(memory.content) is not None or is_shared_episode(memory.content):
            # Don't propose replacing unrelated preferences or distinct, true events.
            continue
        elif memory.enabled and facet != "general" and (
            memory.facet == facet
            or (memory.facet == "general" and _possible_legacy_facet(memory.content, facet))
        ):
            # Shared category is a reviewer hint, not proof of contradiction.
            reason = "same_facet"
        else:
            continue
        matches.append(CandidateMatch(memory.id, memory.revision, reason, memory.content, memory.enabled))
    matches.sort(key=lambda item: item.reason != "duplicate")
    return tuple(matches[:3])


def _possible_legacy_facet(content: str, facet: MemoryFacet) -> bool:
    markers = {
        "goal": ("目標", "目指"),
        "preference": ("好き", "好み", "だと助か"),
        "project": ("勉強", "開発", "制作"),
        "detail": ("発表しました", "参加しました", "完成させました"),
    }
    return any(marker in content for marker in markers.get(facet, ()))
