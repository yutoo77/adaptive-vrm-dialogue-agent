"""One owner turn plus typed delivery facts. Models interpret; policies never execute model text."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from app.adaptive_contract import AdaptiveRule, InteractionGuidance, Scene
from app.adaptive_policy import former_feedback, infer_scene, transient_feedback
from app.automatic_preferences import ExplicitPreference
from app.behavior_learning import BehaviorStep
from app.behavior_observation import BehaviorFacet, FeedbackSignal
from app.experience_evidence import TurnId
from app.model_usage import ModelRun
from app.semantic_memory import safe_semantic_turn

MAX_PREFERENCE_CLAIMS = 6

# These markers are conservative cutoffs, not a classifier of sentiment, scope,
# action or preference mode. The quoted span and its surrounding clause both matter.
_BREAK = re.compile(
    r"[。！？!?；;\n]|(?<=[、，])(?:でも|一方で?|ただ(?:し)?|けれども?|それとは別に|とはいえ|逆に)[、，\s]*"
    r"|(?:けれども?|けど)[、，]\s*"
)
_QUESTION = re.compile(r"[？?]")
_OTHER = re.compile(
    r"仮に|もし|という仮定|と聞いた|と(?:言われ|言って)(?:た|いた|る|いる)|"
    r"(?:友人|友達|同僚|先輩|家族|先生|台本の|登場人物)(?:は|が|のセリフ)|`"
)
_QUOTATION = re.compile(r"[「」『』]")
_OWN_CORRECTION = re.compile(
    r"違(?:った|う|いました)|訂正|変更|撤回|取り消|やめ(?:て|たい|よう)|"
    r"(?:そういう|その)意味(?:じゃ|では)な(?:い|かった)|そう(?:言った|頼んだ)つもりはな"
)
_NEW_PREFERENCE = re.compile(r"これから|今後|代わり|じゃなく|ではなく|今(?:から)?は")
_DURATION = re.compile(
    r"これから|今後|今からは|普段|いつも|毎回|そのたび|日頃|これ以降|毎度|次(?:から|の回から|回以降|も)|"
    r"(?:たび|度)(?:に?[、，]|には|は)|(?:時|とき|場面|中|会話)に?は|(?:すると|になったら|するなら)|"
    r"(?:相談|勉強|学び|学習|授業|説明|開発|技術|設計|雑談|おしゃべり)[^。！？!?]{0,10}なら|"
    r"(?:習慣|定番|決まり|好み|癖|お決まり|毎日の)"
)
_TEMPORARY = re.compile(
    r"(?:今回|今日|きょう|今夜|今朝|この(?:(?:会話|話|返事|質問|場面|一回)))\s*(?:だけ|に限り)|"
    r"^(?:(?:でも|一方|そのあと)[、，\s]*)?(?:今回|今日|きょう|今夜|今朝|この回)(?:は|の|、|，)|"
    r"(?:今だけ|今日のところ|一回きり|試しに|とりあえず|さしあた(?:り|って)|しばらく|当面)|"
    r"(?:今週|今月|来週|来月|休み中|作業中|この案件|このプロジェクト)(?:だけ|の間|いっぱい|まで|中は)|"
    r"(?:[1-9一二三四五六七八九十]+(?:日|週|か月|ヶ月|年)間|までの間)"
)
_HEDGE = re.compile(r"かも(?:しれない|しれません)?|気(?:が|も)(?:した|する|します)|か(?:な|しら)\s*[。！!？?、，]?$")
_RESTORE = re.compile(r"(?:元|前|以前|いつもの)(?:の)?(?:に|へ)戻|戻して|取り消|撤回|前の(?:方|ほう)が(?:よ|良)")
_RETIRE = re.compile(
    r"取り消|撤回|もういらない|やめ(?:て|よう|たい)|不要|なしで|無効|忘れて|なくていい|固定しないで|"
    r"(?:元|前|普通|いつもの)(?:の)?(?:やり方|形|接し方|応答)?に戻(?:し|す|そ)"
)
_PAST = re.compile(
    r"さっき|先ほど|直前|(?:今|いま)(?:の|聞いた|聴いた|見た)|今回|"
    r"(?:その|前の)(?:説明|例|声|返事|話し方|読み上げ)|聞こえ|言葉が追"
)
_HEARING_HEDGE = re.compile(r"(?:私|自分|こっち|こちら)(?:が|の方が|のせいで).{0,40}(?:追|聞|聴).{0,30}(?:だけ)?かも")
_UNCERTAIN_ATTRIBUTION = re.compile(
    r"(?:自分でも|私にも|こちらでは).{0,12}(?:はっきりし(?:ない|てない)|断言できない|わからない)"
)
_OLDER = re.compile(r"昨日|先週|先月|以前の|昔の|前回")
_SCOPES: dict[Scene, re.Pattern[str]] = {
    "learning": re.compile(r"勉強|学習|授業|学び|教わ|習いごと"),
    "development": re.compile(r"技術|実装|開発|デバッ[グク]|コード|設計(?:の|し)"),
    "consultation": re.compile(r"(?<!技術)(?<!開発)相談|悩みごと|悩み事|悩んで"),
    "casual": re.compile(r"雑談|世間話|おしゃべり|たわいない話"),
}
_SCENE_LIMIT = re.compile(r"なら|(?:とき|時|場合|話|場面|中|間)(?:に?は|の)|のとき|では|中は|に限り|たび")
_NOUNS: dict[BehaviorFacet, re.Pattern[str]] = {
    "explanation": re.compile(
        r"具体例|たとえ|例え|例(?:から|を先)|前置き|説明|話の(?:入り|流れ)|原理|仕組み|"
        r"全体(?:像|の(?:構造|仕掛け|位置づけ))|大枠|定義|事例"
    ),
    "speech_rate": re.compile(
        r"話速|発話|(?:速|早|遅)(?:さ|かった|すぎ)|早口|追いつ|話す|声|読み上げ|テンポ|ペース|"
        r"(?:言葉|一語).{0,16}(?:聞き終|次が来|追[いえ]|聞き取)"
    ),
    "cadence": re.compile(r"間合い|文間|一拍|文と文|間隔|合間|一呼吸|(?:言葉|文|声)の間"),
    "motion": re.compile(r"動き|身振り|仕草|しぐさ|手振り|手ぶり|身ぶり|ジェスチャー|うなず|肩|姿勢"),
}


class DeliveredStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    facet: BehaviorFacet
    step: BehaviorStep


class DeliveredBehavior(BaseModel):
    """Confirmed execution only. It contains no assistant text or client media."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: TurnId
    scene: Scene
    steps: tuple[DeliveredStep, ...] = Field(max_length=4)
    rollback_facets: tuple[BehaviorFacet, ...] = Field(default=(), max_length=4)

    @model_validator(mode="after")
    def check_scope(self) -> DeliveredBehavior:
        known = {row.facet for row in self.steps}
        if len(known) != len(self.steps) or not set(self.rollback_facets) <= known:
            raise ValueError("Inconsistent delivery facts.")
        return self


class AdaptationWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_id: TurnId
    message: str = Field(min_length=2, max_length=1000)
    previous: DeliveredBehavior | None
    explicit: StrictBool
    experience: StrictBool

    @model_validator(mode="after")
    def check_scope(self) -> AdaptationWindow:
        if (
            not safe_semantic_turn(self.message) or not (self.explicit or self.experience)
            or (self.previous is not None and (not self.experience or self.previous.turn_id == self.turn_id))
        ):
            raise ValueError("Unsafe or inconsistent personalization input.")
        return self


class AdaptationDraft(BaseModel):
    """Flat wire contract so SDK JSON schema needs neither conditionals nor discriminators."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["set", "retire", "feedback", "rollback"]
    quote: str = Field(min_length=3, max_length=180)
    scope: Literal["ongoing", "immediate", "one_turn", "unclear"]
    rule: AdaptiveRule | None
    guidance: InteractionGuidance | None
    previous_turn_id: TurnId | None
    facet: BehaviorFacet | None
    direction: Literal["less", "more", "keep"] | None
    strength: Literal["clear", "tentative"] | None
    observed_step: BehaviorStep | None


class AdaptationInference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    drafts: tuple[AdaptationDraft, ...] = Field(max_length=MAX_PREFERENCE_CLAIMS)
    run: ModelRun | None = None


class AdaptationVerification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    accepted: tuple[StrictInt, ...] = Field(max_length=MAX_PREFERENCE_CLAIMS)
    tentative: tuple[StrictInt, ...] = Field(default=(), max_length=MAX_PREFERENCE_CLAIMS)
    run: ModelRun | None = None


@dataclass(frozen=True, slots=True)
class ValidatedAdaptation:
    preferences: tuple[ExplicitPreference, ...]
    feedback: tuple[FeedbackSignal, ...]
    rollback: tuple[BehaviorFacet, ...]


def _clause(message: str, start: int, end: int) -> str:
    left = max((part.end() for part in _BREAK.finditer(message, 0, start)), default=0)
    trailing = _BREAK.search(message, end - 1, end)
    boundary = None if trailing else _BREAK.search(message, end)
    right = end if trailing else len(message) if boundary is None else (
        boundary.end() if _QUESTION.fullmatch(boundary.group()) else boundary.start()
    )
    return message[left:right].strip()


def _ground_quote(message: str, quote: str) -> tuple[str, str, str] | None:
    start = message.find(quote)
    if start < 0 or message.find(quote, start + 1) >= 0 or not safe_semantic_turn(quote):
        return None
    end = start + len(quote)
    sentence = _clause(message, start, end)
    # Allow a cited clause after a wholly unrelated quotation, never a truncated
    # excerpt from inside a spoken or written quote.
    prefix = message[:start]
    if any(prefix.count(left) > prefix.count(right) for left, right in (("「", "」"), ("『", "』"))):
        return None
    if _OTHER.search(sentence):
        return None
    if _QUOTATION.search(sentence):
        # The old quoted policy can identify the target of the owner's edit,
        # never supply the new preference. A current instruction must be outside quotation.
        close = max(sentence.rfind("」"), sentence.rfind("』"))
        tail = sentence[close + 1:]
        if close < 0 or not _OWN_CORRECTION.search(tail) or not (
            _NEW_PREFERENCE.search(tail) or _RETIRE.search(tail)
        ) or not all(sentence.count(left) == sentence.count(right)
                     for left, right in (("「", "」"), ("『", "』"))):
            return None
    return quote, sentence, prefix


def _scene_supported(scene: Scene, clause: str, prefix: str) -> bool:
    # Distinct scene phrases constrain scope; do not generalize a scene-specific
    # preference when a model ignores that part of the owner's evidence.
    scopes = {key for key, pattern in _SCOPES.items() if pattern.search(clause)}
    if not scopes and _NEW_PREFERENCE.search(clause):
        # A current instruction may follow an immediately preceding,
        # explicitly scoped correction. Do not inherit scope from unrelated history.
        before = _BREAK.split(prefix.strip().rstrip("。！？!?；;\n"))[-1]
        if _OWN_CORRECTION.search(before) and _SCENE_LIMIT.search(before) and not _OTHER.search(before):
            scopes = {key for key, pattern in _SCOPES.items() if pattern.search(before)}
            if scopes:
                return scopes == {scene}
    if scene == "general":
        return not (scopes and _SCENE_LIMIT.search(clause))
    return scopes == {scene} if scopes else infer_scene(clause) == scene


def _ongoing_scope(scene: Scene, clause: str) -> bool:
    return bool(_DURATION.search(clause) or (
        scene != "general" and _SCOPES[scene].search(clause) and _SCENE_LIMIT.search(clause)
    ))


def _scope_contradicts(scene: Scene, quote: str, clause: str) -> bool:
    # The verifier judges semantically described contexts. An overtly
    # different or narrower named scene is still a veto, not general data.
    named = {key for key, pattern in _SCOPES.items() if pattern.search(clause)}
    if not named:
        return False
    if scene == "general":
        return _SCENE_LIMIT.search(clause) is not None
    if len(named) > 1:
        # A single sentence can change two scoped settings. Permit a cited
        # subclause only when it itself names exactly the approved context.
        cited = {key for key, pattern in _SCOPES.items() if pattern.search(quote)}
        return cited != {scene} or _SCENE_LIMIT.search(quote) is None
    return named != {scene}


def _matches_delivery(window: AdaptationWindow, draft: AdaptationDraft) -> bool:
    past = window.previous
    return bool(
        window.experience and past is not None and past.scene != "general" and draft.scope == "immediate"
        and draft.previous_turn_id == past.turn_id and draft.facet is not None and draft.observed_step is not None
        and draft.rule is None and draft.guidance is None
        and any(row.facet == draft.facet and row.step == draft.observed_step for row in past.steps)
    )


def _admissible_indices(indices: tuple[int, ...], size: int) -> bool:
    return len(set(indices)) == len(indices) and all(type(i) is int and 0 <= i < size for i in indices)


def reviewable_adaptation_drafts(
    window: AdaptationWindow, drafts: tuple[AdaptationDraft, ...], *, semantic_scope: bool = False,
) -> tuple[tuple[int, AdaptationDraft], ...]:
    """Restrict model review to exact owner evidence and valid receipts.

    The opted-in semantic path leaves speech act, time, attribution, and scene
    to the independent reviewer. The default preserves historical lexical
    adjudication for baseline evaluation and callers without that contract.
    """
    if len(drafts) > MAX_PREFERENCE_CLAIMS:
        return ()
    selected = []
    for index, draft in enumerate(drafts):
        if semantic_scope:
            if not _exact_owner_quote(window.message, draft.quote):
                continue
            if draft.action in {"set", "retire"}:
                eligible = (
                    window.explicit and draft.scope == "ongoing"
                    and ((draft.rule is None) != (draft.guidance is None))
                    and all(value is None for value in (
                        draft.previous_turn_id, draft.facet, draft.direction, draft.strength, draft.observed_step,
                    ))
                )
            elif draft.action == "feedback":
                eligible = (
                    _matches_delivery(window, draft) and draft.direction is not None and draft.strength is not None
                )
            else:
                past = window.previous
                eligible = (
                    _matches_delivery(window, draft) and past is not None and draft.facet in past.rollback_facets
                    and draft.strength == "clear" and draft.direction is None
                )
            if eligible:
                selected.append((index, draft))
            continue
        grounded = _ground_quote(window.message, draft.quote)
        if grounded is None:
            continue
        quote, clause, _ = grounded
        # Don't turn a question into a standing setting or a feedback vote.
        # An already-observed automatic adjustment can still be the target of
        # a polite interrogative request; verification judges that speech act.
        if draft.action != "rollback" and _QUESTION.search(clause):
            continue
        if draft.action in {"set", "retire"}:
            item = draft.rule or draft.guidance
            eligible = (
                window.explicit and draft.scope == "ongoing" and item is not None
                and not (draft.rule is not None and draft.guidance is not None)
                and not any(value is not None for value in (
                    draft.previous_turn_id, draft.facet, draft.direction, draft.strength, draft.observed_step,
                ))
                and not (
                    _HEDGE.search(clause) or _TEMPORARY.search(clause) or _scope_contradicts(item.scene, quote, clause)
                )
                and not transient_feedback(clause) and not former_feedback(clause)
            )
        elif draft.action == "feedback":
            # Contrast or correction can mention an earlier event in the
            # lead-in; it must not overwrite the actual preceding receipt.
            # An old-only or standing claim never gains B authority.
            eligible = (
                _matches_delivery(window, draft)
                and draft.direction is not None and draft.strength is not None
                and not (_DURATION.search(quote) or _OLDER.search(quote))
                and not (
                    (_DURATION.search(clause) or _OLDER.search(clause) or former_feedback(clause))
                    and not (_PAST.search(quote) and not _OLDER.search(quote))
                )
            )
        else:
            past = window.previous
            eligible = (
                _matches_delivery(window, draft) and past is not None and draft.facet in past.rollback_facets
                and draft.strength == "clear" and draft.direction is None
                and not (_HEDGE.search(clause) or _TEMPORARY.search(clause))
            )
        if eligible:
            selected.append((index, draft))
    return tuple(selected)


def _exact_owner_quote(message: str, quote: str) -> bool:
    first = message.find(quote)
    return first >= 0 and message.find(quote, first + 1) < 0 and safe_semantic_turn(quote)


def adaptation_verification_needed(
    window: AdaptationWindow, drafts: tuple[AdaptationDraft, ...], *, semantic_scope: bool = False,
) -> bool:
    return bool(reviewable_adaptation_drafts(window, drafts, semantic_scope=semantic_scope))


def validate_adaptation(
    window: AdaptationWindow, drafts: tuple[AdaptationDraft, ...], *, verified: tuple[int, ...] = (),
    tentative: tuple[int, ...] = (), require_verified_feedback: bool = False, semantic_scope: bool = False,
) -> ValidatedAdaptation:
    """Separate persistence authority (A), behavior evidence (B), and rollback."""
    preferences: list[ExplicitPreference] = []
    feedback: dict[BehaviorFacet, FeedbackSignal] = {}
    conflicts: set[BehaviorFacet] = set()
    rollback: list[BehaviorFacet] = []
    past = window.previous
    accepted = set(verified)
    weaker = set(tentative)
    if (
        not _admissible_indices(verified, len(drafts)) or not _admissible_indices(tentative, len(drafts))
        or not weaker <= accepted or any(drafts[i].action != "feedback" for i in tentative)
    ):
        accepted = set()
        weaker = set()
    if len(drafts) > MAX_PREFERENCE_CLAIMS or not safe_semantic_turn(window.message):
        return ValidatedAdaptation((), (), ())
    if semantic_scope:
        require_verified_feedback = True
    eligible = dict(reviewable_adaptation_drafts(window, drafts, semantic_scope=semantic_scope))
    for index, draft in enumerate(drafts):
        if index not in eligible:
            continue
        if semantic_scope:
            quote, clause, prefix = draft.quote, "", ""
        else:
            grounded = _ground_quote(window.message, draft.quote)
            if grounded is None:
                continue
            quote, clause, prefix = grounded
        if draft.action in {"set", "retire"}:
            item = draft.rule or draft.guidance
            if index not in accepted or item is None:
                continue
            # A verifier's accepted index is authority for meaning/period.
            # Keep the old lexical criteria for read-only baseline fixtures.
            if not require_verified_feedback:
                if (
                    not (_ongoing_scope(item.scene, clause) or (draft.action == "retire" and _RETIRE.search(clause)))
                    or not _scene_supported(item.scene, clause, prefix)
                    or (draft.action == "retire" and not _RETIRE.search(clause))
                ):
                    continue
            preferences.append(ExplicitPreference(item, quote, draft.action == "retire"))
            continue
        facet = draft.facet
        if past is None or facet is None or draft.observed_step is None:
            continue
        if draft.action == "rollback":
            if index in accepted and (
                require_verified_feedback or _RESTORE.search(clause) and _NOUNS[facet].search(clause)
            ):
                rollback.append(facet)
            continue
        if draft.direction is None or draft.strength is None:
            continue
        if require_verified_feedback:
            if index not in accepted:
                continue
        else:
            has_owner_anchor = _PAST.search(clause) or (
                _PAST.search(window.message)
                and not (_OTHER.search(window.message) or _QUOTATION.search(window.message))
            )
            if not has_owner_anchor or not _NOUNS[facet].search(clause):
                continue
        new = FeedbackSignal(
            facet, draft.direction, quote, draft.observed_step if facet == "explanation" else None,
            tentative=(index in weaker or draft.strength == "tentative" or (
                not semantic_scope and (
                    bool(_HEDGE.search(clause)) or bool(_UNCERTAIN_ATTRIBUTION.search(clause))
                    or (facet == "speech_rate" and bool(_HEARING_HEDGE.search(
                        window.message[window.message.index(quote) + len(quote):][:140]
                    )))
                )
            )),
        )
        prior = feedback.setdefault(facet, new)
        if prior.direction != new.direction:
            conflicts.add(facet)
        elif new.tentative:
            feedback[facet] = new
    return ValidatedAdaptation(
        tuple(preferences), tuple(signal for facet, signal in feedback.items() if facet not in conflicts
                                  and facet not in rollback), tuple(dict.fromkeys(rollback)),
    )
