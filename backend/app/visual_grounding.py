"""Resolve references within one authorized still, independently of the reply model."""
from __future__ import annotations

import re
from dataclasses import dataclass
from unicodedata import normalize

from app.shared_decision_recall import compares_prior_decision, prior_decision_request
from app.turn_brief import unquoted_text
from app.vision import TurnVisualContext, VisualReference

_REGION_START = (
    r"^(?:(?:じゃあ|じゃ|では|それなら|だったら|次は)[、,\s]*)?"
    r"(?:(?:(?:この|その|いまの|今の)?(?:画像|写真|画面|図)の)\s*)?"
    r"(?P<region>左(?:側|端)?|右(?:側|端)?|中央|真ん中)\s*"
)
_ELLIPTIC_END = r"(?:の(?:ほう|方)?)?\s*(?:は|も|って|だけ)?\s*[?。!]*$"
_ELLIPTIC_REGION = re.compile(_REGION_START + _ELLIPTIC_END)
_REGION = re.compile(
    _REGION_START + r"(?:の|にある|[をも](?:見|教)|" + _ELLIPTIC_END
    + r"|(?:は|も|って|だけ)?\s*(?:何色|何(?:が|だ|です|で|な|を|の|\?|$)|色|形|大きさ|明るさ|ど(?:っち|ちら|う|んな)))"
)
_DEICTIC = re.compile(r"(?:これ|それ|あれ)(?:の|は|って|何)|どっち|どれ|何色|どの色")
_COMPARISON = re.compile(
    r"(?:前|以前|先ほど|さっき)(?:の(?:画像|画面|図|状態)|より.{0,10}(?:増|減|変))"
)
_CURRENT_IMAGE_REGION = re.compile(r"(?:この|いまの|今の)(?:画像|写真|画面|図)の")
_LOCATIONS = {"left": "左", "center": "中央", "right": "右", "unknown": "位置不明"}
_DETAIL_LABELS = {"layout": "配置", "text": "読取候補", "relationship": "見える関係"}


@dataclass(frozen=True, slots=True)
class GroundedVisual:
    context: TurnVisualContext
    reference: VisualReference
    description: str


def ground_visual_reference(message: str, shared: TurnVisualContext) -> GroundedVisual:
    view = shared.observation
    if view.visibility != "visible":
        return GroundedVisual(
            shared.model_copy(update={"focus_index": None, "question_focus": None}),
            "unclear",
            "画像ははっきり確認できませんでした。",
        )
    text = unquoted_text(normalize("NFKC", message)).strip()
    explicit = _REGION.match(text)
    if explicit is None and prior_decision_request(text):
        current_mentions = tuple(_CURRENT_IMAGE_REGION.finditer(text))
        # If the old and the new choices are mentioned together, only a reference
        # explicitly qualified as the current image can change the image's focus.
        if len(current_mentions) == 1:
            explicit = _REGION.match(text[current_mentions[0].start():])
    focused = shared.focus_index if shared.focused() is not None else None
    reference: VisualReference = "overview"
    if explicit:
        raw = explicit.group("region")
        direction = "left" if raw.startswith("左") else "right" if raw.startswith("右") else "center"
        choices = [index for index, item in enumerate(view.objects) if item.position == direction]
        # A user's click can disambiguate multiple observations within the requested region.
        if focused not in choices:
            focused = choices[0] if len(choices) == 1 else None
        if focused is None:
            reference = "ambiguous" if choices else "region_unavailable"
    elif focused is None and (_DEICTIC.search(text) or compares_prior_decision(text)):
        if len(view.objects) == 1:
            focused = 0
        elif len(view.objects) > 1:
            reference = "ambiguous"
    if focused is not None:
        reference = "focused"
    if _COMPARISON.search(text):
        # Approved recollection is not a measured prior observation.
        reference = "comparison_unavailable"
    # No prior utterance/observation is imported for a new target. Only the bounded
    # attribute is retained for a short continuation that does not specify a new one.
    question_focus = shared.question_focus if (
        reference == "focused" and shared.target_id and shared.follow_up and _ELLIPTIC_REGION.fullmatch(text)
    ) else None
    shared = shared.model_copy(update={"focus_index": focused, "question_focus": question_focus})

    description = view.description
    items = [
        f"候補{index + 1}: {item.label}（{_LOCATIONS[item.position]}、{item.color or '色不明'}）"
        for index, item in enumerate(view.objects)
    ]
    if items:
        description += "。現在の画像の観測候補: " + "；".join(items)
    if focused is not None:
        description += "。今回話している対象: " + items[focused]
    if question_focus == "color":
        description += "。前の質問に続いて、今回選んだ対象の色について尋ねられています"
    if view.details:
        description += "。資料の手掛かり（観測候補）: " + "；".join(
            f"{_LOCATIONS[item.region]}・{_DETAIL_LABELS[item.kind]}: {item.detail}" for item in view.details
        )
    return GroundedVisual(shared, reference, description)
