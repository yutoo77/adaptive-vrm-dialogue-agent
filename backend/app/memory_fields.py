"""Resolve explicit, user-approved metadata without treating nearby values as interchangeable."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.living_policy import MemoryQuery, asks_for_time_comparison
from app.longitudinal_memory import _label_key
from app.memory_relevance import EvidenceQuery
from app.memory_timeline import overlapping_series, state_series
from app.persistent_memory import PersistentMemory

_QUOTED = re.compile(r'「[^」]*(?:」|$)|『[^』]*(?:』|$)|“[^”]*(?:”|$)|"[^"]*(?:"|$)|`[^`]*(?:`|$)')
_CLAUSE_END = re.compile(r"[。!?;\n]")
_SUBJECT_LIST = re.compile(r"(?:\s|[、,・/&+]|と|および|及び|ならびに)+")
_DISTRIBUTION = re.compile(r"それぞれ|両方|各々")
_REVERSAL = re.compile(r"ではなく|じゃなく|でもなく|でなく")
_NAME_EDGE = r"a-z0-9_一-龯々ァ-ヺー"


@dataclass(frozen=True, slots=True)
class FieldSlot:
    topic: str
    attribute: str
    scope: str | None = None


@dataclass(frozen=True, slots=True)
class FieldEvidence:
    slots: tuple[FieldSlot, ...] = ()
    rows: tuple[PersistentMemory, ...] = ()
    status: Literal["selected", "missing_evidence", "ambiguous"] = "missing_evidence"


@dataclass(frozen=True, slots=True)
class _Mention:
    start: int
    end: int
    label: str


def _mentions(literal: str, names: set[str], *, minimum: int = 2) -> tuple[_Mention, ...]:
    result = []
    for name in names:
        if len(name) < minimum:
            continue
        pattern = rf"(?<![{_NAME_EDGE}]){re.escape(name)}(?![{_NAME_EDGE}])"
        result.extend(_Mention(match.start(), match.end(), name) for match in re.finditer(pattern, literal))
    maximal: list[_Mention] = []
    for hit in sorted(result, key=lambda hit: (hit.start, -hit.end, hit.label)):
        if not maximal or hit.start >= maximal[-1].end:
            maximal.append(hit)
    return tuple(maximal)


def explicit_field_evidence(
    raw: str,
    snapshot: tuple[PersistentMemory, ...],
    visible: tuple[PersistentMemory, ...],
    requirement: EvidenceQuery,
    window: MemoryQuery | None,
    at: datetime,
    limit: int,
) -> FieldEvidence | None:
    """None: not an explicit metadata query. An unresolvable explicit query cannot fall back to loose ranking."""
    known_topics = {name for label in requirement.known_topics if (name := _label_key(label))}
    if not known_topics:
        return None
    if window and window.temporal == "comparison" and not asks_for_time_comparison(raw):
        return None  # A broader time window alone does not establish an explicit chronological pair.
    literal = _QUOTED.sub(lambda match: " " * len(match[0]), _label_key(raw) or "")
    subjects = _mentions(literal, known_topics)
    if {hit.label for hit in subjects} != known_topics:
        return None  # Unresolved/prior referent: keep the existing semantic retrieval and its safeguards.
    catalog: dict[tuple[str, str | None, str], set[str]] = {}
    for row in snapshot:
        if _label_key(row.timeline.topic) in known_topics and (key := state_series(row)) is not None:
            names = catalog.setdefault(key, set())
            if (scope := _label_key(row.timeline.scope)) is not None:
                names.add(scope)
    fields = tuple(
        match for match in _mentions(literal, {key[2] for key in catalog}, minimum=1)
        if all(match.end <= subject.start or match.start >= subject.end for subject in subjects)
    )
    if not fields:
        return None
    if _REVERSAL.search(literal):
        return FieldEvidence(status="ambiguous")

    # Bind across a subject list only when the user's wording explicitly gives the same field to each.
    distributed = (
        len(subjects) > 1 and fields[0].start >= subjects[-1].end and _DISTRIBUTION.search(literal)
        and all(_SUBJECT_LIST.fullmatch(literal[left.end:right.start])
                for left, right in zip(subjects, subjects[1:], strict=False))
        and not _CLAUSE_END.search(literal[subjects[-1].end:fields[-1].end])
    )
    slots: list[FieldSlot] = []
    for field in fields:
        preceding = [subject for subject in subjects if subject.end <= field.start]
        if not preceding:
            return FieldEvidence(status="ambiguous")
        bound = subjects if distributed else (preceding[-1],)
        for subject in bound:
            bridge = literal[subject.end:field.start]
            if not distributed and _CLAUSE_END.search(bridge):
                return FieldEvidence(status="ambiguous")
            # Otherwise consider the scope surrounding the pair, not a scope stated in another clause.
            left = max((m.end() for m in _CLAUSE_END.finditer(literal, 0, subject.start)), default=0)
            right = next((m.start() for m in _CLAUSE_END.finditer(literal, field.end)), len(literal))
            if not distributed:
                subject_pos = subjects.index(subject)
                if subject_pos > 0:
                    left = max(left, subjects[subject_pos - 1].end)
                if subject_pos + 1 < len(subjects):
                    right = min(right, subjects[subject_pos + 1].start)
            scopes = {alias: scope for (topic, scope, attribute), aliases in catalog.items()
                      if topic == subject.label and scope is not None and attribute == field.label
                      for alias in aliases | {scope}}
            named_scopes = {scopes[name.label] for name in _mentions(literal[left:right], set(scopes))}
            if len(named_scopes) > 1:
                return FieldEvidence(status="ambiguous")
            slot = FieldSlot(subject.label, field.label, next(iter(named_scopes), None))
            if slot not in slots:
                slots.append(slot)
    if {slot.topic for slot in slots} != known_topics:
        return FieldEvidence(status="ambiguous")
    return select_field_evidence(tuple(slots), visible, requirement, window, at, limit)


def select_field_evidence(
    slots: tuple[FieldSlot, ...],
    visible: tuple[PersistentMemory, ...],
    requirement: EvidenceQuery,
    window: MemoryQuery | None,
    at: datetime,
    limit: int,
) -> FieldEvidence:
    """Resolve complete slot sets. Gaps and conflicts never become a partially answered comparison."""
    keys = {(slot.topic, slot.attribute) for slot in slots}
    by_slot: dict[tuple[str, str], list[tuple[str | None, PersistentMemory]]] = {}
    for row in visible:
        pair = _label_key(row.timeline.topic), _label_key(row.timeline.attribute)
        if pair in keys and (key := state_series(row)) is not None:
            by_slot.setdefault((key[0], key[2]), []).append((key[1], row))
    comparison = window is not None and window.temporal == "comparison" and window.on_date is None
    if len(slots) * (2 if comparison else 1) > limit:
        return FieldEvidence(status="missing_evidence")
    candidates = tuple(row for slot in slots for scope, row in by_slot.get((slot.topic, slot.attribute), ())
                       if slot.scope in {None, scope})
    conflicts = overlapping_series(tuple({row.id: row for row in candidates}.values()), window, at)
    selected = []
    for slot in slots:
        group = [
            row for scope, row in by_slot.get((slot.topic, slot.attribute), ())
            if slot.scope in {None, scope} and requirement.supports(row, require_facet=False, require_subject=False)
        ]
        if not group:
            return FieldEvidence(status="missing_evidence")
        series = {state_series(row) for row in group}
        if len(series) != 1 or series.intersection(conflicts):
            return FieldEvidence(status="ambiguous")
        if comparison:
            current = [row for row in group if row.timeline.usable_at(at)]
            prior = [row for row in group if row.timeline.valid_until is not None and row.timeline.valid_until <= at]
            if len(current) != 1 or not prior:
                return FieldEvidence(status="missing_evidence")
            closest_end = max(row.timeline.valid_until for row in prior)
            newest = [row for row in prior if row.timeline.valid_until == closest_end]
            if len(newest) != 1:
                return FieldEvidence(status="ambiguous")
            selected.extend((*newest, *current))
        elif len(group) != 1:
            return FieldEvidence(status="ambiguous")
        else:
            selected.extend(group)
    if len({row.id for row in selected}) != len(selected):
        return FieldEvidence(status="ambiguous")
    return FieldEvidence(slots, tuple(selected), "selected")
