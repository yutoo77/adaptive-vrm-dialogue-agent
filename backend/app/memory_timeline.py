"""Select approved states by effective time, without inferring it from when a row was edited."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import TYPE_CHECKING

from app.longitudinal_memory import _label_key
from app.memory_relevance import canonical_scope

if TYPE_CHECKING:
    from app.living_policy import MemoryQuery
    from app.persistent_memory import PersistentMemory


# The Japanese dialogue UI records dates as Japanese calendar days, not UTC days.
_JST = timezone(timedelta(hours=9))
Series = tuple[str, str | None, str]


def includes_past(plan: MemoryQuery | None) -> bool:
    return plan is not None and (plan.on_date is not None or plan.temporal in {"past", "comparison"})


def state_series(row: PersistentMemory) -> Series | None:
    topic, attribute = _label_key(row.timeline.topic), _label_key(row.timeline.attribute)
    return (topic, canonical_scope(row.timeline.scope), attribute) if topic and attribute else None


def temporal_match(row: PersistentMemory, plan: MemoryQuery | None, at: datetime) -> float | None:
    """None means outside the requested time; a numeric bias never supplies evidence by itself."""
    timeline = row.timeline
    if not timeline.usable_at(at, include_historical=includes_past(plan)):
        return None
    if plan is None:
        return 0.0
    if plan.on_date is not None:
        day = _day_bounds(plan.on_date, at)
        if day is None:
            return None
        if timeline.is_dated_state:
            return 0.23 if _intersects(timeline.valid_from, timeline.valid_until, *day) else None
        return 0.15 if timeline.occurred_at and day[0] <= timeline.occurred_at < day[1] else None
    if timeline.is_dated_state:
        is_past = timeline.valid_until is not None and timeline.valid_until <= at
        if plan.temporal == "past":
            return .24 if is_past else None
        return .20
    if plan.temporal == "past" and timeline.horizon == "episode":
        return .18
    if plan.temporal == "current" and timeline.horizon == "ongoing":
        return .10  # Edit time is not evidence that this is the latest factual state.
    return .13 if timeline.scope == plan.scene else 0.0


def overlapping_series(rows: tuple[PersistentMemory, ...], plan: MemoryQuery | None, at: datetime) -> set[Series]:
    """Multiple user-approved values for one declared slot are not automatically a correction."""
    groups: dict[Series, list[PersistentMemory]] = {}
    for row in rows:
        key = state_series(row)
        if key is not None and row.timeline.horizon in {"stable", "ongoing"}:
            groups.setdefault(key, []).append(row)
    if plan is not None and plan.on_date is not None:
        day = _day_bounds(plan.on_date, at)
        if day is None:
            return set()
        window = day
    elif not includes_past(plan):
        # Current rows are already selected by usable_at().
        return {key for key, group in groups.items() if len(group) > 1}
    else:
        window = (None, at + timedelta(microseconds=1))
    conflicts: set[Series] = set()
    for key, group in groups.items():
        periods = [(row.timeline.valid_from, row.timeline.valid_until) for row in group]
        for i, (start, end) in enumerate(periods):
            for other_start, other_end in periods[i + 1:]:
                left = max((term for term in (start, other_start, window[0]) if term is not None), default=None)
                right = min((term for term in (end, other_end, window[1]) if term is not None), default=None)
                if left is None or right is None or left < right:
                    conflicts.add(key)
    return conflicts


def _day_bounds(value: date, at: datetime) -> tuple[datetime, datetime] | None:
    if value > at.astimezone(_JST).date():
        return None
    try:
        start = datetime.combine(value, time.min, tzinfo=_JST).astimezone(UTC)
        end = min(start + timedelta(days=1), at + timedelta(microseconds=1))
    except OverflowError:
        return None
    return start, end


def _intersects(start: datetime | None, end: datetime | None, left: datetime, right: datetime) -> bool:
    return (start is None or start < right) and (end is None or left < end)
