"""Resolve requests about an approved choice, not a prior image or a standing preference."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from unicodedata import normalize

from app.automatic_evidence import contains_sensitive_memory_text
from app.longitudinal_memory import SHARED_DECISION_ATTRIBUTE, _label_key
from app.persistent_memory import PersistentMemory
from app.turn_brief import unquoted_text

_JST = timezone(timedelta(hours=9))
_ABSOLUTE_DATE = r"(?:\d{4}-\d{2}-\d{2}|\d{4}年\s*\d{1,2}月\s*\d{1,2}日)"
_PAST = rf"(?:一昨日|おととい|昨日|前回|この前|先日|以前|(?:前|先)に|{_ABSOLUTE_DATE})"
_HISTORICAL = re.compile(_PAST)
_CHOICE = re.compile(
    r"選ん(?:だ|で)|選択|決めた|決め手|決定|決断|採用した|(?:どうして|なぜ).{0,14}(?:にした|そうした)"
)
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


def is_owner_text_decision(row: PersistentMemory) -> bool:
    """Records with certified ordinary owner-text origin, not shared or legacy visual material."""
    return bool(
        is_shared_decision(row) and row.automatic_evidence is not None
        and row.automatic_evidence.decision_provenance == "consented_owner_text"
    )


def is_local_visual_decision(row: PersistentMemory) -> bool:
    return bool(
        row.automatic_evidence is not None
        and row.automatic_evidence.decision_provenance == "local_visual_grounded"
    )


VisualEpisodeRecall = Literal["local", "blocked", "allowed"]


def is_outbound_visual_episode(row: PersistentMemory) -> bool:
    """Recognize only the saved decision summary, never source evidence or a reclassified note."""
    if not is_local_visual_decision(row) or not is_shared_decision(row) or row.lineage or row.adaptation is not None:
        return False
    fields = row.content.split("。 ")
    if (
        len(fields) < 2 or fields[0] != f"一緒に決めたこと：{row.timeline.topic}" or not row.timeline.topic
        or not fields[1].startswith("選んだもの：")
        or len(row.content) > 500 or "\r" in row.content or "\n" in row.content
        or contains_sensitive_memory_text(row.content)
        or (row.timeline.scope is not None and contains_sensitive_memory_text(row.timeline.scope))
    ):
        return False
    keys = tuple(field.partition("：")[0] for field in fields)
    return (
        len(set(keys)) == len(keys)
        and set(keys[2:]) <= {"本人が確認した理由", "比較した候補", "本人が確認した条件"}
        and all(field.partition("：")[2].strip() for field in fields)
    )


def visual_episode_visible(row: PersistentMemory, purpose: VisualEpisodeRecall) -> bool:
    return (
        purpose == "local" or not is_local_visual_decision(row)
        or (purpose == "allowed" and is_outbound_visual_episode(row))
    )


def _project_alias(topic: str | None) -> str | None:
    if not topic:
        return None
    name, separator, subject = normalize("NFKC", topic).partition("の")
    name = name.strip()
    if not separator or not subject.strip() or len(name) < 3 or not re.fullmatch(r"[\wー・ -]{3,36}", name):
        return None
    return name


def named_decision_aliases(message: str, rows: tuple[PersistentMemory, ...]) -> tuple[str, ...]:
    """Recognize an explicit project shorthand, not an arbitrary fuzzy match."""
    text = decision_reference_text(message)
    result: set[str] = set()
    for row in rows:
        if not is_shared_decision(row) or (name := _project_alias(row.timeline.topic)) is None:
            continue
        # A three-character shorthand needs an explicit historical decision,
        # not just a neighboring word that happens to match an episode prefix.
        before = r"(?:決めた|選んだ|採用した)" if len(name) == 3 else (
            r"(?:^|[\s、，。！？!?：:]|(?:一緒に|前回|昨日|先日|以前)(?:の|は)?|前に|決めた|選んだ|採用した)"
        )
        after = r"(?=$|[\s、，。！？!?：:]|の|で|は|を|って|について|に関して)"
        if (len(name) > 3 or _HISTORICAL.search(text)) and re.search(
            rf"{before}{re.escape(name)}{after}", text,
        ) and (key := _label_key(name)):
            result.add(key)
    return tuple(sorted(result))


def requires_shared_decision_evidence(message: str) -> bool:
    text = normalize("NFKC", unquoted_text(message))
    return bool(_YESTERDAY.search(text) or _OTHER_DAY.search(text))


@dataclass(frozen=True, slots=True)
class DecisionScope:
    topics: tuple[str, ...]
    on_date: date | None
    aliases: tuple[str, ...] = ()

    def matches(self, row: PersistentMemory) -> bool:
        occurred = row.timeline.occurred_at
        return (
            is_shared_decision(row)
            and (
                (not self.topics and not self.aliases)
                or _label_key(row.timeline.topic) in self.topics
                or _label_key(_project_alias(row.timeline.topic)) in self.aliases
            )
            and (self.on_date is None or occurred is not None and occurred.astimezone(_JST).date() == self.on_date)
        )


def decision_scope(
    message: str, topics: tuple[str, ...], explicit_date: date | None, now: datetime, *, aliases: tuple[str, ...] = (),
) -> DecisionScope | None:
    text = normalize("NFKC", unquoted_text(message)).strip()
    if not topics and not aliases and not _DEICTIC.match(text):
        return None  # Do not use a unique episode to guess what an unknown named object refers to.
    on_date = explicit_date if re.search(_ABSOLUTE_DATE, text) else None
    if on_date is None:
        if _OTHER_DAY.search(text):
            on_date = now.astimezone(_JST).date() - timedelta(days=2)
        elif _YESTERDAY.search(text):
            on_date = now.astimezone(_JST).date() - timedelta(days=1)
    return DecisionScope(tuple(key for topic in topics if (key := _label_key(topic))), on_date, aliases)
