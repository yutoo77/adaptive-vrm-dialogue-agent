"""Bounded, local learning from the owner's words after a completed turn."""

from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Literal

from app.automatic_evidence import AutomaticMemoryEvidence, OwnerMemorySignal, contains_sensitive_memory_text
from app.longitudinal_memory import SHARED_DECISION_ATTRIBUTE, MemoryHorizon, MemoryTimeline, shared_decision_content
from app.persistent_memory import (
    MemoryFacet,
    MemoryKind,
    MemoryRevisionError,
    PersistentMemory,
    PersistentMemoryStore,
    extract_explicit_memory,
    normalize_for_retrieval,
)

_JST = timezone(timedelta(hours=9))
_SESSION_LIMIT = 32
_CHOICE_SECS = 10 * 60
_CHOICE_TURNS = 4
_EPISODE_RETENTION = timedelta(days=365)
_CLAUSES = re.compile(r"[。！!\n]+")
_SELF = r"(?:私|わたし|僕|ぼく|自分|俺)(?:は|の)?"
_VALUE = r"[^。！？!?、，,：:\n「」『』]{1,72}?"
_END = r"(?:です|なんです|だよ|なんだ|だね|だ|ね|よ)?"
_HYPOTHETICAL = re.compile(
    r"[?？`]|もし|仮に|例えば|たとえば|だったら|ならば|としたら|かもしれ|かもな?|"
    r"と(?:思う|思った|聞いた)|って(?:言っ|聞い)|と言っ|とのこと|らしい|そういう例|という例|不明|たぶん|冗談|"
    r"小説の|架空の登場人物|友達(?:は|が)|彼女(?:は|が)|彼(?:は|が)",
)
_TRANSIENT = re.compile(
    r"今日だけ|今回は|今回だけ|今だけ|今(?:の気分|のところ)|一時的|その場だけ|"
    r"今日は|今週だけ|今週は|明日だけ|さっきだけ|この場(?:では|だけ)",
)
_OTHER_SUBJECT = re.compile(r"(?:さん|ちゃん|君|先生|同僚|家族|友人|母|父|弟|妹|姉|兄|私達)(?:が|は)|^[^、,\s]{1,40}は")
_DO_NOT_LEARN = re.compile(r"(?:覚え|記憶し|保存し|残さ)(?:ないで|なくていい|ないように)|内緒")
_VAGUE = re.compile(r"^(?:これ|それ|あれ|この(?:話|件)|その(?:話|件)|同じ|どれ|どっち|.+(?:か何か|くらい))$")
_SHIFT = re.compile(r"^(?:別の話|別件|ところで|話題を変え|やめよう|やっぱり決めない)")
_SLOTS = r"好きな(?:色|飲み物|食べ物|季節|花)|よく飲む(?:もの|飲み物)|学習分野|学んでいる分野|現在の目標|制作中の作品"
_SLOT = re.compile(rf"^(?:{_SELF})?(?:今(?:は|の)|最近(?:は|の))?(?P<slot>{_SLOTS})は(?P<value>{_VALUE}){_END}$")
_CORRECTION = re.compile(
    rf"^(?:(?:訂正|違うよ?|間違い(?:だった)?)[、，,:：\s]+)?(?:{_SELF})?"
    rf"(?:(?P<slot>{_SLOTS})は)?(?P<old>{_VALUE})(?:ではなく(?:て)?|じゃなく(?:て)?)[、，,\s]*"
    rf"(?P<new>{_VALUE})(?:です|だよ|だった(?:よ)?|が好き(?:だよ|です)?|に訂正して)$",
)
_QUOTED_CORRECTION = re.compile(r"^「(?P<old>[^「」]{2,130})」(?:は|ではなく|じゃなくて)[、，,\s]*"
                                r"「(?P<new>[^「」]{2,130})」(?:に訂正して|に直して|だった(?:よ)?)$")
_FORGET = re.compile(r"^(?:(?:長期)?記憶から[、，,\s]*)?(?P<old>[^。！？!?\n]{1,140}?)"
                     r"(?:の記憶を(?:消して|削除して)|(?:は|を)(?:忘れて(?:ね)?|記憶から(?:消して|削除して)))$")
_CHANGE = re.compile(
    rf"^(?:(?:今は|最近は|今後は)[、，,\s]*)?(?:{_SELF})?(?P<slot>{_SLOTS})"
    rf"(?:が|は)(?:(?P<old>{_VALUE})から)?(?P<new>{_VALUE})に(?:変わった|変えた|変えました)(?:よ|んだ)?$",
)
_DATED_CONTRAST = re.compile(
    rf"^(?:{_SELF})?(?P<slot>{_SLOTS})(?:は|[、，,])?(?:前|以前|昔)は(?P<old>{_VALUE})"
    rf"(?:だった(?:けど|が)|です(?:が|けど))[、，,\s]*今(?:では|は)(?P<new>{_VALUE}){_END}$",
)
_LIKE = re.compile(
    rf"^(?:(?:昔から|普段から|ずっと|いつも)[、，,\s]*)?(?:{_SELF})?"
    rf"(?P<value>{_VALUE})(?:が|を)(?:好き(?:です|だよ|なんだ|なの)?|好みます|好んでいます)$",
)
_HABIT = re.compile(
    rf"^(?:(?:{_SELF})[、，,\s]*)?(?:いつも|普段(?:から|は)|毎日|毎週)[、，,\s]*(?P<value>{_VALUE})"
    r"(?:を飲む|を飲みます|で練習します|で練習している|を読んでいます|を読んでいる)$",
)
_PROJECT = re.compile(
    rf"^(?:{_SELF})?(?:(?:今(?:は|も)|現在(?:は|も)|最近(?:は|も)?)[、，,\s]*)?(?P<value>{_VALUE})"
    r"(?:を(?P<activity>勉強|学習|開発|制作)(?:しています|してます|している|してる|中です|中だよ)"
    r"|が(?P<goal>目標)(?:です|だよ|なんだ)|を(?P<aim>目指)(?:しています|している|してる))$",
)
_EPISODE = re.compile(
    rf"^(?:(?P<day>一昨日|おととい|昨日|今日|\d{{4}}年\d{{1,2}}月\d{{1,2}}日|"
    rf"\d{{4}}-\d{{2}}-\d{{2}})[、，,\s]*)?(?:{_SELF})?(?P<value>{_VALUE})"
    r"(?:で(?:初めて)?発表(?:した|しました)|に参加(?:した|しました)|を完成(?:させた|させました)|"
    r"に(?:初めて)?行った)(?:よ|んだ)?$",
)
_CHOICE_HEAD = re.compile(r"^(?:じゃあ|では|それなら|じゃ|やっぱり|やはり)[、，,\s]*")
_SHARED_SUBJECT = re.compile(r"^(?:一緒に(?:考えた|見た))?(?P<topic>.{2,44}?)(?:について[、，,]\s*|は)")
_TENTATIVE = re.compile(rf"^(?P<choice>{_VALUE})(?:がいい(?:な|ね|と思う)?|が良い(?:な|ね)?|がよさそう)$")
_COMMIT = re.compile(
    rf"^(?P<choice>{_VALUE})(?:に(?:する|します|した|しました|しよう|しておこう|決めた|決めます|"
    r"決めました)|を(?:選ぶ|選んだ|選びました|採用する|採用した))(?:よ|ね|んだ)?$",
)
_REASON = re.compile(
    rf"^(?:(?:理由は|だって)[、，,\s]*)?(?P<reason>{_VALUE})(?:から(?:です|だよ|なんだ)?|ので|ためです)$",
)
_REASON_PREFIX = re.compile(rf"^(?:理由は|だって)[、，,\s]*(?P<reason>{_VALUE}){_END}$")
_PAST_DECISION = re.compile(r"昨日|おととい|一昨日|この前|前回|前には|昔は|当時|以前|先週|昨年")
_AWAIT_MARKER = re.compile(r"じゃあ|それなら|これ|それ|やっぱり")
_UNDONE_DECISION = re.compile(r"案として|まだ|保留|か(?:ね|な)?$|(?:して|し)もいい|にしない|を選ばない")
_DECISION_EDIT = re.compile(
    rf"^(?:(?:訂正|違うよ)[、，,\s]*)?(?P<topic>{_VALUE})は(?P<old>{_VALUE})(?:じゃなくて|ではなく)"
    rf"[、，,\s]*(?P<choice>{_VALUE})(?:だった(?:よ)?|にした(?:んだ|よ)?)$",
)
_STORED_DECISION = re.compile(r"^一緒に決めたこと：([^。]+)。 選んだもの：([^。]+)(?:。 .+)?$")
_REASON_FIELD = re.compile(r"理由|決め手|判断材料")
_REASON_REPAIR = re.compile(r"訂正|間違(?:い|えた)|取り違え|勘違い|思い違い|じゃなく(?:て)?|ではなく(?:て)?")
_REASON_REWRITE = re.compile(
    r"(?:本当(?:の理由|の決め手)?は|実際(?:の理由|の決め手)?は|正しくは)[、，,\s]*(?P<reason>[^。！？!?]+)$"
)
_REASON_DIRECT = re.compile(r"^(?:だけ)?(?:を)?訂正(?:して|する|します|したい)?[：:、，,\s]+(?P<reason>.+)$")
_REASON_DATE = re.compile(r"一昨日|おととい|昨日|今日|\d{4}年\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2}")
_UNCERTAIN_DATE = re.compile(r"(?:今|先|前)週|(?:今|先|前)月|おととし|去年|[0-9０-９]+月[0-9０-９]+日")
_REASON_UNSAFE = re.compile(
    r"[?？`]|もし|仮に|例えば|たとえば|冗談|かもしれ|たぶん|後づけ|条件次第|"
    r"(?:友達|友人|先生|同僚|他人|しずく|彼女?)(?:は|が|の理由)"
)
_REASON_SUFFIX = re.compile(
    r"(?:から(?:だった|だよ|なんだ|です|だ)?|ため(?:だった|だよ|です|だ)?|だった(?:よ|んだ)?|です)$"
)
_REASON_FIELD_LABEL = "本人が確認した理由："
_REASON_TOPIC_PREFIX = re.compile(
    r"^(?:(?:前回|この前|以前|先日|前)(?:に|の)?)?(?:(?:一緒に)?(?:決めた|選んだ|採用した))?"
)
_REASON_TOPIC_SUFFIX = re.compile(r"(?:を(?:一緒に)?(?:決めた|選んだ|採用した)(?:とき)?の?|についての|のときの|の)$")
_FOCUS_OPTION = re.compile(
    rf"(?P<region>左|中央|右)(?:側)?(?:の候補)?(?:は|が)\s*(?P<label>{_VALUE})(?:だよ|です|なんだ|だね)?(?=$|[、，,])"
)
_FOCUS_REGION = {"左": "left", "中央": "center", "右": "right"}
_DEICTIC_CHOICE = frozenset({"これ", "それ", "こっち", "そっち", "こちら", "選んでいる方", "この方"})
_DEICTIC_SIDE = re.compile(r"(?P<region>左|中央|右)(?:側)?(?:(?:の|にある)(?:方|ほう|やつ|もの|候補))?")
_FOCUS_UNNAMED = re.compile(
    r"(?:これ|それ|あれ|こっち|そっち|あっち|こちら|そちら|あちら|"
    r"(?:左|右|中央)(?:側|の方|のもの)?|(?:この|その|あの)(?:方|もの|案|札|資料|画像))"
)
_AMBIGUOUS_EDIT = "訂正する記憶を一つに絞れませんでした。記憶の文面を指定してください。"
_AMBIGUOUS_DELETE = "どの記憶を消すか、記憶の文面か話題をもう少し具体的に教えてください。"


@dataclass(frozen=True, slots=True)
class EverydayMemoryResult:
    saved: PersistentMemory | None = None
    action: Literal["created", "updated", "deleted", "ended", "skipped"] = "skipped"
    notice: str | None = None
    target_id: str | None = None
    withhold_learning: bool = False
    previous: PersistentMemory | None = None


@dataclass(frozen=True, slots=True)
class _Fact:
    content: str
    topic: str
    attribute: str
    kind: MemoryKind
    facet: MemoryFacet
    value: str
    occurred_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class _Choice:
    target: str | None
    topic: str
    choice: str
    picked: OwnerMemorySignal
    reason: str | None = None
    rationale: OwnerMemorySignal | None = None
    committed: OwnerMemorySignal | None = None
    age: int = 0


@dataclass(frozen=True, slots=True)
class _FocusChoice:
    region: str
    authored: _Choice


def _key(value: str) -> str:
    return normalize_for_retrieval(value.strip())


def _acceptable_value(value: str) -> bool:
    blocked = contains_sensitive_memory_text(value) or _HYPOTHETICAL.search(value) or _VAGUE.fullmatch(value)
    return bool(_key(value) and len(value) <= 150 and not blocked)


def _quote(value: str, request_id: str, now: datetime) -> OwnerMemorySignal:
    return OwnerMemorySignal(quote=value, request_id=request_id, recorded_at=now)


def _fact(line: str, now: datetime) -> _Fact | None:
    if _TRANSIENT.search(line) or re.search(r"[「」『』]", line):
        return None
    if (slot := _SLOT.fullmatch(line)) is not None:
        name, value = (item.strip() for item in slot.group("slot", "value"))
        facet: MemoryFacet = "goal" if name == "現在の目標" else (
            "project" if name in {"学習分野", "学んでいる分野", "制作中の作品"} else "preference"
        )
        return _Fact(f"本人の{name}は{value}", name, "現在値", "semantic", facet, value)
    if (habit := _HABIT.fullmatch(line)) is not None:
        value = habit.group("value").strip()
        return _Fact(line, value, "習慣", "semantic", "preference", value)
    if (like := _LIKE.fullmatch(line)) is not None:
        value = like.group("value").strip()
        if not value.endswith(("こと", "やつ", "の")):
            return _Fact(f"本人は{value}が好き", value, "好み", "semantic", "preference", value)
    if (project := _PROJECT.fullmatch(line)) is not None:
        value = project.group("value").strip()
        activity = project.group("activity") or "目標"
        content = f"本人は{value}を{activity}している" if activity != "目標" else f"本人の目標は{value}"
        return _Fact(content, value, activity, "semantic", "goal" if activity == "目標" else "project", value)
    if (episode := _EPISODE.fullmatch(line)) is not None:
        value, day = episode.group("value", "day")
        occurred_at = _episode_day(day, now)
        if day and occurred_at is None:
            return None
        content = line
        if occurred_at is not None:
            entered = occurred_at.astimezone(_JST).date()
            content = f"{entered.isoformat()}：{line[len(day):].lstrip('、，, ')}"
        return _Fact(content, value, "出来事", "episodic", "detail", value, occurred_at)
    return None


def _episode_day(label: str | None, now: datetime) -> datetime | None:
    local = now.astimezone(_JST).date()
    if label is None:
        return None
    days_ago = {"今日": 0, "昨日": 1, "一昨日": 2, "おととい": 2}
    try:
        if label in days_ago:
            day = local - timedelta(days=days_ago[label])
        elif "年" in label:
            day = date(*(int(part) for part in re.findall(r"\d+", label)))
        else:
            day = date.fromisoformat(label)
        return datetime.combine(day, time.min, _JST).astimezone(UTC) if day <= local else None
    except (ValueError, OverflowError):
        return None


def _topic_from_choice(text: str, pending: _Choice | None, visual_id: str | None) -> tuple[str, str]:
    if (found := _SHARED_SUBJECT.match(text)) is not None and not _REASON.fullmatch(text):
        name = found.group("topic").removeprefix("この").strip()
        if _acceptable_value(name) and name not in {"私は", "本人", "自分", "わたし", "ぼく", "理由"}:
            return name, text[found.end():]
    return (pending.topic if pending is not None else "共有資料の選択" if visual_id else ""), text


class EverydayMemory:
    """No assistant or image descriptions. A local UI position may bind exact authored labels."""

    def __init__(self, store: PersistentMemoryStore) -> None:
        self._store = store
        self._choices: OrderedDict[str, _Choice] = OrderedDict()
        self._focus_choices: OrderedDict[str, _FocusChoice] = OrderedDict()

    def reset(self, session_id: str) -> None:
        self._choices.pop(session_id, None)
        self._focus_choices.pop(session_id, None)

    def reset_scope(self, session_id: str, target: str) -> None:
        pending = self._choices.get(session_id)
        focused = self._focus_choices.get(session_id)
        if pending is not None and pending.target == target:
            self._choices.pop(session_id, None)
        if focused is not None and focused.authored.target == target:
            self._focus_choices.pop(session_id, None)

    def reset_all(self) -> None:
        self._choices.clear()
        self._focus_choices.clear()

    def apply_committed(
        self, session_id: str, message: str, request_id: str, *, enabled: bool, visual_target_id: str | None = None,
        allow_new_decision: bool = True, visual_focus: Literal["left", "center", "right"] | None = None,
        semantic_authority: bool = False,
        visual_semantic_authority: bool = False,
    ) -> EverydayMemoryResult:
        if not enabled or extract_explicit_memory(message) is not None:
            self.reset(session_id)
            return EverydayMemoryResult()
        if _DO_NOT_LEARN.search(message):
            self.reset(session_id)
            return EverydayMemoryResult(withhold_learning=True)
        now = self._store.clock_now()
        lines = [clause.strip() for clause in _CLAUSES.split(message) if clause.strip()]
        if not lines or len(lines) > 5 or any(len(line) > 180 for line in lines):
            self.reset(session_id)
            return EverydayMemoryResult()

        try:
            if semantic_authority or visual_semantic_authority:
                self._choices.pop(session_id, None)
                # An exact owner deletion command is immediate control, not a
                # competing local judgement about what the owner meant to retain.
                if len(lines) == 1 and _FORGET.fullmatch(lines[0]) and not _HYPOTHETICAL.search(lines[0]):
                    self.reset(session_id)
                    return self._edit(lines[0], request_id, now, has_visual=visual_target_id is not None) or (
                        EverydayMemoryResult(withhold_learning=True)
                    )
                if visual_semantic_authority:
                    self._focus_choices.pop(session_id, None)
                    return EverydayMemoryResult()
                # A UI-selected position can bind a name the owner already
                # supplied in this generation. The owner-text-only external
                # worker never sees that position. Keep this narrow local
                # proof path; its accepted commit withholds the external lane.
                if visual_target_id is not None and not contains_sensitive_memory_text(message):
                    return self._choose_focused(session_id, lines, request_id, now, visual_target_id, visual_focus) or (
                        EverydayMemoryResult()
                    )
                self._focus_choices.pop(session_id, None)
                return EverydayMemoryResult()
            # Destructive and corrective instructions are deliberately resolved before new facts.
            sensitive = contains_sensitive_memory_text(message)
            if not sensitive and visual_target_id is None and (
                edit := self._edit_choice_reason(lines, request_id, now)
            ) is not None:
                self.reset(session_id)
                return edit
            if len(lines) == 1 and not _HYPOTHETICAL.search(lines[0]) and (
                not sensitive or _FORGET.fullmatch(lines[0])
            ):
                if (edit := self._edit(lines[0], request_id, now, has_visual=visual_target_id is not None)) is not None:
                    self.reset(session_id)
                    return edit
            if sensitive:
                self.reset(session_id)
                return EverydayMemoryResult()
            if len(lines) == 2 and not _HYPOTHETICAL.search(message):
                if (edit := self._edit_choice(lines, request_id, now)) is not None:
                    self.reset(session_id)
                    return edit
            if _SHIFT.match(lines[0]) or _HYPOTHETICAL.search(message):
                self.reset(session_id)
                return EverydayMemoryResult()
            if (focused := self._choose_focused(session_id, lines, request_id, now, visual_target_id,
                                               visual_focus)) is not None:
                return focused
            if not allow_new_decision:
                self._choices.pop(session_id, None)
            elif (choice := self._choose(session_id, lines, request_id, now, visual_target_id)) is not None:
                return choice
            known = [(line, fact) for line in lines
                     if (fact := _fact(line, now)) and _acceptable_value(fact.value)
                     and not _OTHER_SUBJECT.search(fact.value)]
            if len(known) != 1:
                return EverydayMemoryResult()
            line, fact = known[0]
            horizon: MemoryHorizon = "episode" if fact.kind == "episodic" else (
                "ongoing" if fact.facet in {"project", "goal"} else "stable"
            )
            timeline = MemoryTimeline(
                topic=fact.topic, attribute=fact.attribute, horizon=horizon,
                occurred_at=fact.occurred_at,
                expires_at=now + _EPISODE_RETENTION if fact.kind == "episodic" else None,
                valid_from=now if fact.kind == "semantic" else None,
            )
            if fact.attribute == "現在値":
                priors = [row for row in self._store.active(limit=500)
                          if _key(row.timeline.topic or "") == _key(fact.topic)
                          or row.content.startswith(f"本人の{fact.topic}は")]
                if any(_key(prior.content) != _key(fact.content) for prior in priors):
                    return EverydayMemoryResult(notice="以前の記憶と異なるため、訂正か変化か分かるまで上書きしません。")
            evidence = AutomaticMemoryEvidence(
                origin="owner_statement", signals=(_quote(line, request_id, now),),
                date_precision="day" if fact.occurred_at else None,
            )
            saved, created = self._store.save_automatic(
                fact.content, evidence, kind=fact.kind, facet=fact.facet, timeline=timeline,
                singleton=fact.attribute == "現在値",
            )
            if created:
                return EverydayMemoryResult(saved, "created", "会話から長く使える内容を記憶しました。")
            return EverydayMemoryResult()
        except ValueError as error:
            return EverydayMemoryResult(notice=str(error))

    def _match(self, query: str, *, allow_inactive: bool = False) -> PersistentMemory | None:
        wanted = _key(query.strip("「」『』"))
        if not wanted or _VAGUE.fullmatch(query):
            return None
        current = self._store.list(limit=500) if allow_inactive else self._store.active(limit=500)
        exact = [row for row in current if _key(row.content) == wanted]
        scoped = exact or [row for row in current if row.timeline.topic and _key(row.timeline.topic) == wanted]
        return scoped[0] if len(scoped) == 1 else None

    def _edit(self, line: str, request_id: str, now: datetime, *, has_visual: bool) -> EverydayMemoryResult | None:
        if (forget := _FORGET.fullmatch(line)) is not None:
            row = self._match(forget.group("old"), allow_inactive=True)
            if row is None or row.adaptation is not None:
                return EverydayMemoryResult(notice=_AMBIGUOUS_DELETE)
            if self._store.delete(row.id, expected_revision=row.revision):
                return EverydayMemoryResult(action="deleted", notice="指定された記憶を削除しました。", target_id=row.id,
                                            withhold_learning=True, previous=row)
            return EverydayMemoryResult(notice="指定された記憶はすでに削除されています。")
        edited = (_QUOTED_CORRECTION.fullmatch(line) or _CORRECTION.fullmatch(line)
                  or _CHANGE.fullmatch(line) or _DATED_CONTRAST.fullmatch(line))
        if edited is None:
            return None
        changed = edited.re in {_CHANGE, _DATED_CONTRAST}
        quoted = edited.re is _QUOTED_CORRECTION
        slot, old, new = edited.groupdict().get("slot"), edited.group("old"), edited.group("new").strip()
        if has_visual and not slot and not quoted and not re.match(r"^(?:訂正|違う)", line):
            return None  # Could be correcting a current image's color/position, not an older personal fact.
        if not _acceptable_value(new) or _TRANSIENT.search(line):
            return EverydayMemoryResult()
        row = self._match(slot or old or "")
        if row is None or row.adaptation is not None or row.lineage:
            return EverydayMemoryResult(notice=_AMBIGUOUS_EDIT)
        if quoted and _key(row.content) != _key(old):
            return EverydayMemoryResult(notice="引用された文面と同じ記憶が見つからず、変更しませんでした。")
        if slot and old:
            expected = _SLOT.fullmatch(row.content.removeprefix("本人の"))
            if expected is None or _key(expected.group("value")) != _key(old):
                return EverydayMemoryResult(notice="指定された前の値と実際の記憶が違うため、上書きしませんでした。")
        if not slot and not quoted:
            if old is None or row.timeline.attribute != "好み" or _key(row.timeline.topic or "") != _key(old):
                return EverydayMemoryResult(notice=_AMBIGUOUS_EDIT)
        content = new if quoted else f"本人の{slot}は{new}" if slot else f"本人は{new}が好き"
        timeline = row.timeline
        if not slot and not quoted:
            timeline = MemoryTimeline.model_validate({**timeline.model_dump(), "topic": new})
        if changed:
            timeline = MemoryTimeline.model_validate({**timeline.model_dump(), "valid_from": now, "valid_until": None})
        evidence = AutomaticMemoryEvidence(
            origin="owner_state_change" if changed else "owner_correction", signals=(_quote(line, request_id, now),),
        )
        saved, _ = self._store.save_automatic(
            content, evidence, kind=row.kind, facet=row.facet, timeline=timeline,
            predecessor=row, transition="change" if changed else "correct",
        )
        notice = "以前の状態と区別して、今の記憶を更新しました。" if changed else "指定された記憶を訂正しました。"
        return EverydayMemoryResult(saved, "updated", notice, target_id=row.id, previous=row)

    def _edit_choice(self, lines: list[str], request_id: str, now: datetime) -> EverydayMemoryResult | None:
        choice = _DECISION_EDIT.fullmatch(lines[0])
        reason = _REASON.fullmatch(lines[1]) or _REASON_PREFIX.fullmatch(lines[1])
        if choice is None or reason is None or _TRANSIENT.search(lines[0]):
            return None
        topic, old, new = (value.strip() for value in choice.group("topic", "old", "choice"))
        why = reason.group("reason").strip()
        if not all(_acceptable_value(extra) for extra in (topic, new, why)):
            return EverydayMemoryResult()
        row = self._match(topic)
        recorded = _STORED_DECISION.fullmatch(row.content) if row is not None else None
        if row is None or recorded is None or _key(recorded[2]) != _key(old) or (
            row.timeline.attribute != SHARED_DECISION_ATTRIBUTE
        ):
            return EverydayMemoryResult(notice=_AMBIGUOUS_EDIT)
        fields = row.content.split("。 ")[2:]
        if any(field.startswith("本人が確認した条件：") for field in fields):
            # The old conditions may apply to the old option only. Do not
            # silently transfer or discard them while correcting the choice.
            return EverydayMemoryResult(
                notice="以前の選択には条件もあります。記憶の一覧から、条件も含めて訂正できます。",
                withhold_learning=True,
            )
        options = next((tuple(field.removeprefix("比較した候補：").split("／")) for field in fields
                        if field.startswith("比較した候補：")), ())
        content = shared_decision_content(row.timeline.topic or topic, new, why, options=options)
        evidence = AutomaticMemoryEvidence(
            origin="owner_correction", signals=tuple(_quote(line, request_id, now) for line in lines),
            date_precision=row.automatic_evidence.date_precision if row.automatic_evidence else None,
            decision_provenance=row.automatic_evidence.decision_provenance if row.automatic_evidence else None,
        )
        saved, _ = self._store.save_automatic(
            content, evidence, kind=row.kind, facet=row.facet, timeline=row.timeline,
            predecessor=row, transition="correct",
        )
        return EverydayMemoryResult(
            saved, "updated", "一緒に決めたことの記憶を訂正しました。", target_id=row.id, previous=row,
        )

    def _edit_choice_reason(
        self, lines: list[str], request_id: str, now: datetime,
    ) -> EverydayMemoryResult | None:
        """An explicit owner-only reason repair; never sends the selected row to a model."""
        first = lines[0]
        field = _REASON_FIELD.search(first)
        if field is None or not _REASON_REPAIR.search(first):
            return None
        if _REASON_UNSAFE.search("。".join(lines)) or _TRANSIENT.search(first):
            return None
        # The named episode must be in the introductory clause, not a
        # secondary example in the replacement reason.
        reference = first[:field.start()]
        if not reference or any(char in reference for char in "「」『』"):
            return None
        dates = tuple(_REASON_DATE.finditer(reference))
        if len(dates) > 1 or not dates and _UNCERTAIN_DATE.search(reference):
            return EverydayMemoryResult(notice=_AMBIGUOUS_EDIT, withhold_learning=True)
        date = _episode_day(dates[0].group(), now) if dates else None
        if dates and (date is None or date.astimezone(_JST).date() > now.astimezone(_JST).date()):
            return EverydayMemoryResult(notice=_AMBIGUOUS_EDIT, withhold_learning=True)
        tail = first[field.end():]
        contrast = re.search(r"(?:じゃなく(?:て)?|ではなく(?:て)?)", tail)
        replacement_match = _REASON_REWRITE.search(lines[1]) if len(lines) == 2 else None
        direct = _REASON_DIRECT.fullmatch(tail) if len(lines) == 1 else None
        raw_replacement = replacement_match.group("reason") if replacement_match else (
            direct.group("reason") if direct else tail[contrast.end():] if contrast and len(lines) == 1 else ""
        )
        replacement = _REASON_SUFFIX.sub("", raw_replacement.strip("、，, \t")).strip("「」『』").strip()
        if not _acceptable_value(replacement) or len(replacement) < 2 or len(lines) > 2:
            return None
        raw_old = tail[:contrast.start()].strip("はが、，, \t「」『』") if contrast else ""
        if dates:
            reference = reference[:dates[0].start()] + reference[dates[0].end():]
        source_topic = normalize_for_retrieval(reference)
        if date is not None:
            source_topic = source_topic.removeprefix("の").removeprefix("に")
        source_topic = _REASON_TOPIC_PREFIX.sub("", source_topic, count=1)
        source_topic = _REASON_TOPIC_SUFFIX.sub("", source_topic, count=1)
        matches: list[tuple[PersistentMemory, list[str], int]] = []
        for row in self._store.active(limit=500):
            when = row.timeline.occurred_at
            topic = normalize_for_retrieval(row.timeline.topic or "")
            if (
                not topic or topic != source_topic or row.kind != "episodic"
                or row.timeline.attribute != SHARED_DECISION_ATTRIBUTE or when is None or row.lineage
                or date is not None and date.astimezone(_JST).date() != when.astimezone(_JST).date()
            ):
                continue
            fields = row.content.split("。 ")
            roles = [i for i, text in enumerate(fields) if text.startswith(_REASON_FIELD_LABEL)]
            if len(roles) != 1 or _STORED_DECISION.fullmatch(row.content) is None or any(
                not text.startswith((_REASON_FIELD_LABEL, "比較した候補：", "本人が確認した条件："))
                for text in fields[2:]
            ):
                continue
            previous = fields[roles[0]].removeprefix(_REASON_FIELD_LABEL)
            if raw_old and _key(raw_old) != _key(previous) or not raw_old and date is None:
                continue
            matches.append((row, fields, roles[0]))
        if len(matches) != 1:
            return EverydayMemoryResult(notice=_AMBIGUOUS_EDIT, withhold_learning=True)
        row, fields, reason_index = matches[0]
        if fields[reason_index] == _REASON_FIELD_LABEL + replacement:
            return EverydayMemoryResult(notice="その理由で既に記憶しています。", withhold_learning=True)
        fields[reason_index] = _REASON_FIELD_LABEL + replacement
        evidence = AutomaticMemoryEvidence(
            origin="owner_correction", signals=tuple(_quote(line, request_id, now) for line in lines),
            date_precision=row.automatic_evidence.date_precision if row.automatic_evidence else None,
            decision_provenance=row.automatic_evidence.decision_provenance if row.automatic_evidence else None,
        )
        try:
            updated, _ = self._store.save_automatic(
                "。 ".join(fields), evidence, kind=row.kind, facet=row.facet, timeline=row.timeline,
                predecessor=row, transition="correct",
            )
        except MemoryRevisionError:
            return EverydayMemoryResult(
                notice="記憶が変わったため、今回の訂正は保存しませんでした。", withhold_learning=True,
            )
        return EverydayMemoryResult(
            updated, "updated", "選んだものと当時の日付は残して、理由だけ訂正しました。",
            target_id=row.id, withhold_learning=True, previous=row,
        )

    def _choose(
        self, session_id: str, lines: list[str], request_id: str, now: datetime, visual_id: str | None,
    ) -> EverydayMemoryResult | None:
        pending = self._choices.pop(session_id, None)
        if pending is not None and (
            pending.target != visual_id or pending.age >= _CHOICE_TURNS
            or not 0 <= (now - pending.picked.recorded_at).total_seconds() <= _CHOICE_SECS
        ):
            pending = None
        if pending is not None:
            pending = replace(pending, age=pending.age + 1)
        for raw in lines:
            if (_PAST_DECISION.search(raw) or _TRANSIENT.search(raw) or _SHIFT.match(raw)
                    or _UNDONE_DECISION.search(raw)):
                pending = None
                continue
            if re.search(r"[「」『』]", raw):
                continue
            line = _CHOICE_HEAD.sub("", raw)
            # A comma may join an explicit decision with a reason, or carry a
            # named topic. Do not run both through broad punctuation stripping.
            topic, line = _topic_from_choice(line, pending, visual_id)
            pieces = [part.strip() for part in re.split(r"[、，,]", line, maxsplit=2) if part.strip()]
            if len(pieces) == 3 and pieces[1] in {"理由は", "だって"}:
                pieces[1:] = [pieces[1] + pieces[2]]
            for part in pieces:
                signal = _quote(raw, request_id, now)
                if (reason := _REASON.fullmatch(part) or _REASON_PREFIX.fullmatch(part)) is not None:
                    explanation = reason.group("reason")
                    if pending and _acceptable_value(explanation):
                        pending = replace(pending, reason=explanation, rationale=signal)
                    elif len(pieces) > 1 and _acceptable_value(explanation):
                        indexed = next((candidate for candidate in pieces[1:] if _COMMIT.fullmatch(candidate)), None)
                        if indexed and topic:
                            decision = _COMMIT.fullmatch(indexed)
                            assert decision is not None
                            choice = decision.group("choice")
                            if _acceptable_value(choice):
                                pending = _Choice(visual_id, topic, choice, signal, explanation, signal, signal)
                    continue
                committed = _COMMIT.fullmatch(part)
                choice = committed or _TENTATIVE.fullmatch(part)
                if choice is None:
                    if pending and re.fullmatch(r"やっぱり(?:右|左|中央)(?:のほう)?", raw):
                        pending = _Choice(visual_id, pending.topic, raw.removeprefix("やっぱり"), signal)
                    # Keep only a bounded number of subsequent owner turns;
                    # explicit subject changes do not carry this proposal along.
                    continue
                value = choice.group("choice")
                if value in {"これ", "それ", "こっち", "そっち"}:
                    if committed and pending and _AWAIT_MARKER.search(raw):
                        pending = replace(pending, committed=signal)
                    continue
                if not topic or (visual_id is None and pending is None and not raw.startswith("一緒に")):
                    continue
                if not _acceptable_value(value):
                    continue
                if pending and _key(value) == _key(pending.choice) and topic == pending.topic:
                    pending = replace(pending, committed=signal if committed else pending.committed)
                else:
                    pending = _Choice(visual_id, topic, value, signal, committed=signal if committed else None)
        if pending is None:
            return None
        if pending.committed is None or pending.reason is None or pending.rationale is None:
            self._choices[session_id] = pending
            if len(self._choices) > _SESSION_LIMIT:
                self._choices.popitem(last=False)
            return None
        return self._save_choice(pending, now)

    def _choose_focused(
        self, session_id: str, lines: list[str], request_id: str, now: datetime,
        target: str | None, region: Literal["left", "center", "right"] | None,
    ) -> EverydayMemoryResult | None:
        prior = self._focus_choices.pop(session_id, None)
        if target is None or region is None:
            return None
        pending = prior.authored if prior is not None and prior.region == region else None
        if pending is not None:
            pending = replace(pending, age=pending.age + 1) if (
                pending.target == target and pending.age < _CHOICE_TURNS
                and 0 <= (now - pending.picked.recorded_at).total_seconds() <= _CHOICE_SECS
            ) else None
        for raw in lines:
            if _SHIFT.match(raw) or _PAST_DECISION.search(raw) or _UNDONE_DECISION.search(raw):
                pending = None
                continue
            options = tuple(_FOCUS_OPTION.finditer(raw))
            if options:
                # Multiple owner-named positions establish what the pointer
                # can refer to. A bare right/left or a repeated position is
                # not evidence of an object identity.
                topic = raw[:options[0].start()].strip("、，, \t").removesuffix("は")
                names = {option["region"]: option["label"].strip() for option in options}
                choice = next((label for place, label in names.items() if _FOCUS_REGION[place] == region), None)
                if (
                    len(options) < 2 or len(options) != len(names)
                    or len({_key(value) for value in names.values()}) != len(names)
                    or not _acceptable_value(topic) or choice is None or not _acceptable_value(choice)
                    or any(_VAGUE.fullmatch(value) or _FOCUS_UNNAMED.fullmatch(value) or _DEICTIC_SIDE.fullmatch(value)
                           for value in (topic, *names.values()))
                    or any(char in raw for char in "「」『』") or _TRANSIENT.search(raw)
                ):
                    pending = None
                else:
                    pending = _Choice(target, topic, choice, _quote(raw, request_id, now))
                continue
            if pending is None:
                continue
            signal = _quote(raw, request_id, now)
            clause = _CHOICE_HEAD.sub("", raw)
            first, *rest = re.split(r"[、，,]", clause, maxsplit=1)
            closed = _COMMIT.fullmatch(first.strip())
            if closed is not None:
                pointer = closed["choice"]
                side = _DEICTIC_SIDE.fullmatch(pointer)
                if pointer not in _DEICTIC_CHOICE and (side is None or _FOCUS_REGION[side["region"]] != region):
                    pending = None  # A named choice has its own normal path.
                    continue
                pending = replace(pending, committed=signal)
                clause = rest[0].strip() if rest else ""
            if pending.committed is not None and (
                reason := _REASON.fullmatch(clause) or _REASON_PREFIX.fullmatch(clause)
            ) is not None and _acceptable_value(reason["reason"]):
                pending = replace(pending, reason=reason["reason"], rationale=signal)
        if pending is None:
            return None
        if pending.committed is not None and pending.reason is not None and pending.rationale is not None:
            return replace(self._save_choice(pending, now), withhold_learning=True)
        self._focus_choices[session_id] = _FocusChoice(region, pending)
        if len(self._focus_choices) > _SESSION_LIMIT:
            self._focus_choices.popitem(last=False)
        return None

    def _save_choice(self, pending: _Choice, now: datetime) -> EverydayMemoryResult:
        assert pending.committed is not None and pending.reason is not None and pending.rationale is not None
        evidence = AutomaticMemoryEvidence(
            origin="owner_decision",
            signals=tuple({(item.request_id, item.quote): item
                           for item in (pending.picked, pending.rationale, pending.committed)}.values()),
            date_precision="turn",
            decision_provenance="consented_shared_owner_text" if pending.target is not None else None,
        )
        content = shared_decision_content(pending.topic, pending.choice, pending.reason)
        saved, created = self._store.save_automatic(
            content, evidence, kind="episodic", facet="detail",
            timeline=MemoryTimeline(
                horizon="episode", topic=pending.topic, attribute=SHARED_DECISION_ATTRIBUTE,
                occurred_at=pending.committed.recorded_at, expires_at=now + _EPISODE_RETENTION,
            ),
        )
        if created:
            return EverydayMemoryResult(saved, "created", "一緒に決めたことと、その理由を記憶しました。")
        return EverydayMemoryResult()
