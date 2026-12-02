"""Resolve requests about an approved choice, not a prior image or a standing preference."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from unicodedata import normalize

from app.longitudinal_memory import SHARED_DECISION_ATTRIBUTE, _label_key
from app.persistent_memory import PersistentMemory
from app.turn_brief import unquoted_text

_JST = timezone(timedelta(hours=9))
_ABSOLUTE_DATE = r"(?:\d{4}-\d{2}-\d{2}|\d{4}年\s*\d{1,2}月\s*\d{1,2}日)"
_PAST = rf"(?:一昨日|おととい|昨日|前回|この前|先日|以前|(?:前|先)に|{_ABSOLUTE_DATE})"
_HISTORICAL = re.compile(_PAST)
_CHOICE = re.compile(r"選んだ|選択|決めた|決め手|決定|決断|採用した|(?:どうして|なぜ).{0,14}にした")
_COMPARE = re.compile(r"どっち|どちら|比べ|比較|違い|どう違|と照らし")
_ASK = re.compile(r"[?？]|思い出|教えて|何(?:だった|だっけ)|どうして|なぜ|確認したい|知りたい")
_DEICTIC = re.compile(
    rf"^(?:(?:じゃあ|では|それなら)[、,\s]*)?{_PAST}\s*"
    r"(?:(?:一緒に)?(?:選んだ|決めた)(?:の|もの)|の(?:分|選択)?)(?:と|の(?:理由|決め手))"
)
_DONT_USE = re.compile(
    rf"{_PAST}[^。！？!?\n]{{0,30}}(?:忘れて|考慮せず|使わず|参考にしな(?:い|くて)|抜きで"
    r"|比べな(?:いで|くていい)|比較しな(?:いで|くていい)|比較せず|比べず|持ち出さないで)"
)
_YESTERDAY = re.compile(r"(?<![一お])昨日")
_OTHER_DAY = re.compile(r"一昨日|おととい")
_CURRENT = re.compile(r"今日|今回|現在|(?:いま|今)(?:の|見せ)|この(?:画像|画面|写真|図)")


def prior_decision_request(message: str) -> bool:
    text = normalize("NFKC", unquoted_text(message)).strip()
    return bool(
        not _DONT_USE.search(text)
        and (_HISTORICAL.search(text) or "一緒に" in text)
        and ((_CHOICE.search(text) and (_ASK.search(text) or _COMPARE.search(text)))
             or (_DEICTIC.match(text) and _COMPARE.search(text)))
    )


def declines_prior_decision(message: str) -> bool:
    return bool(_DONT_USE.search(normalize("NFKC", unquoted_text(message))))


def compares_prior_decision(message: str) -> bool:
    return prior_decision_request(message) and bool(_COMPARE.search(unquoted_text(message)))


def decision_reference_text(message: str) -> str:
    text = normalize("NFKC", unquoted_text(message)).strip()
    if _DEICTIC.match(text):
        return ""  # A name in the current half does not identify the unnamed historical choice.
    past = _HISTORICAL.search(text)
    if past:
        start = past.start() if _CURRENT.search(text[:past.start()]) else 0
        current = _CURRENT.search(text, past.end())
        return text[start:current.start() if current else len(text)]
    return text


def is_shared_decision(row: PersistentMemory) -> bool:
    return (
        row.kind == "episodic" and row.timeline.horizon == "episode"
        and row.timeline.attribute == SHARED_DECISION_ATTRIBUTE
        and row.timeline.occurred_at is not None
    )


def requires_shared_decision_evidence(message: str) -> bool:
    text = normalize("NFKC", unquoted_text(message))
    return bool(_YESTERDAY.search(text) or _OTHER_DAY.search(text))


@dataclass(frozen=True, slots=True)
class DecisionScope:
    topics: tuple[str, ...]
    on_date: date | None

    def matches(self, row: PersistentMemory) -> bool:
        occurred = row.timeline.occurred_at
        return (
            is_shared_decision(row)
            and (not self.topics or _label_key(row.timeline.topic) in self.topics)
            and (self.on_date is None or occurred is not None and occurred.astimezone(_JST).date() == self.on_date)
        )


def decision_scope(
    message: str, topics: tuple[str, ...], explicit_date: date | None, now: datetime,
) -> DecisionScope | None:
    text = normalize("NFKC", unquoted_text(message)).strip()
    if not topics and not _DEICTIC.match(text):
        return None  # Do not use a unique episode to guess what an unknown named object refers to.
    on_date = explicit_date if re.search(_ABSOLUTE_DATE, text) else None
    if on_date is None:
        if _OTHER_DAY.search(text):
            on_date = now.astimezone(_JST).date() - timedelta(days=2)
        elif _YESTERDAY.search(text):
            on_date = now.astimezone(_JST).date() - timedelta(days=1)
    return DecisionScope(tuple(key for topic in topics if (key := _label_key(topic))), on_date)
