"""Bounded, owner-grounded hints. A hint is neither a fact nor an adaptive policy."""

from __future__ import annotations

from datetime import timedelta
from difflib import SequenceMatcher

from app.automatic_evidence import AutomaticMemoryEvidence, OwnerMemorySignal
from app.longitudinal_memory import MemoryTimeline
from app.persistent_memory import (
    MemoryRevisionError,
    PersistentMemory,
    PersistentMemoryStore,
    normalize_for_retrieval,
)

HYPOTHESIS_ATTRIBUTE = "learned_tendency"
HYPOTHESIS_PREFIX = "未確認の傾向："
_TTL = timedelta(days=21)
APPLICABILITY = {
    "learning_support": "何かを理解するために説明や比較を求めている。仕組みと違いを分かりやすく学びたい。",
    "workflow_support": "作業を進める手順や整理方法を相談したい。実務や開発の進め方。",
    "presentation_format": "資料や文章を作る。相手への見せ方や内容の書式を考えたい。",
}


def is_hypothesis(row: PersistentMemory) -> bool:
    return row.automatic_evidence is not None and row.automatic_evidence.origin == "owner_hypothesis"


def merge_independent(
    before: tuple[OwnerMemorySignal, ...], incoming: tuple[OwnerMemorySignal, ...],
) -> tuple[OwnerMemorySignal, ...]:
    result = list(before)
    for signal in incoming:
        normalized = normalize_for_retrieval(signal.quote)
        if len(normalized) < 6 or any(
            prior.request_id == signal.request_id
            or SequenceMatcher(None, normalized, normalize_for_retrieval(prior.quote)).ratio() >= .84
            for prior in result
        ):
            continue
        result.append(signal)
    return tuple(result[-3:])


def store_hypothesis(
    store: PersistentMemoryStore, topic: str, value: str, signals: tuple[OwnerMemorySignal, ...],
    *, domain: str, target: PersistentMemory | None = None,
) -> tuple[PersistentMemory | None, str]:
    content = f"{HYPOTHESIS_PREFIX}{topic}：{value}"
    now = store.clock_now()
    previous = target
    if previous is None:
        # An exact identity is only a collision guard, not proof that a model
        # identified a distinct supporting experience.
        existing = [row for row in store.list(limit=500) if is_hypothesis(row) and row.content == content]
        if existing:
            return None, "hypothesis_target_required"
    if previous is not None and (
        not is_hypothesis(previous) or not previous.enabled or previous.timeline.expires_at is None
    ):
        return None, "inactive_or_conflicting_hypothesis"
    expired = previous is not None and previous.timeline.expires_at <= now
    if expired and any(signal.recorded_at <= previous.timeline.expires_at for signal in signals):
        return None, "expired_hypothesis_evidence"
    if previous is not None:
        topic = previous.timeline.topic or topic
        content = previous.content
        domain = previous.timeline.scope or domain
    old = previous.automatic_evidence.signals if previous and previous.automatic_evidence and not expired else ()
    if old and any(signal.recorded_at < old[-1].recorded_at for signal in signals):
        return None, "out_of_order_hypothesis_evidence"
    merged = merge_independent(old, signals)
    if not merged or merged == old:
        return None, "same_hypothesis_evidence"
    timeline = MemoryTimeline(
        topic=topic, attribute=HYPOTHESIS_ATTRIBUTE, horizon="temporary",
        expires_at=now + _TTL, scope=domain,
    )
    row, created = store.save_automatic(
        content, AutomaticMemoryEvidence(origin="owner_hypothesis", signals=merged),
        kind="semantic", facet="general", timeline=timeline,
        predecessor=previous, transition="correct" if previous else None,
        singleton=True,
    )
    if not is_hypothesis(row) or (previous is None and not created):
        return None, "existing_record_is_not_new_evidence"
    return row, "hypothesis_reformed" if expired else "hypothesis_supported"


def refute_hypothesis(store: PersistentMemoryStore, target: PersistentMemory) -> PersistentMemory:
    row = store.set_enabled(target.id, False, expected_revision=target.revision)
    if row is None:
        raise MemoryRevisionError("The supported hypothesis changed.")
    return row


def relevant_hypothesis(
    message: str, rows: tuple[PersistentMemory, ...], *, semantic: dict[str, float] | None = None,
    floor: float = .55, applicability: str | None = None,
) -> PersistentMemory | None:
    question = normalize_for_retrieval(message)
    matched = [
        row for row in rows if is_hypothesis(row) and row.automatic_evidence is not None
        and len(row.automatic_evidence.signals) >= 2
        and len(topic := normalize_for_retrieval(row.timeline.topic or "")) >= 3 and topic in question
    ]
    # It is better not to guess if more than one tentative hint is eligible.
    if semantic:
        ranked = sorted(
            ((semantic[row.id], row) for row in rows if is_hypothesis(row) and row.automatic_evidence
             and len(row.automatic_evidence.signals) >= 2 and semantic.get(row.id, -1) >= floor),
            key=lambda item: item[0], reverse=True,
        )
        if ranked:
            return ranked[0][1] if len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= .06 else None
    if applicability is not None:
        eligible_domains = {applicability}
        if applicability == "learning_support":
            eligible_domains.add("presentation_format")
        applicable = [
            row for row in rows if row.timeline.scope in eligible_domains and is_hypothesis(row)
            and row.automatic_evidence and len(row.automatic_evidence.signals) >= 2
        ]
        if applicable:
            return applicable[0] if len(applicable) == 1 else None
    return matched[0] if len(matched) == 1 else None


def classify_applicability(scores: tuple[float, ...], *, model: str) -> str | None:
    """Use a calibrated, abstaining intent comparison, not aliases in the query."""
    if model.partition(":")[0] != "embeddinggemma" or len(scores) != len(APPLICABILITY):
        return None
    (first, domain), (second, _), _ = sorted(zip(scores, APPLICABILITY, strict=True), reverse=True)
    if first >= .21 and first - second >= .04:
        return domain
    return None
