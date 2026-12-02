from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.adaptive_contract import AdaptivePolicy, Scene
from app.performance import PerformancePlan

StageIntent = Literal[
    "neutral", "greeting", "celebrate", "surprise", "reflection", "empathy",
    "serious", "agreement", "explanation", "curiosity", "humor",
]
StageDelivery = Literal["steady", "warm", "subdued", "animated"]
StageFocus = Literal["partner", "shared", "reflective"]


class SemanticDirection(BaseModel):
    """Presentation choices, not claims about the user's internal state."""

    model_config = ConfigDict(extra="forbid")

    scene: Scene
    intent: StageIntent
    delivery: StageDelivery
    focus: StageFocus
    topic_changed: bool

_SEMANTIC_CUES: tuple[tuple[StageIntent, re.Pattern[str]], ...] = (
    ("greeting", re.compile(r"^(?:おはよう|こんにちは|こんばんは|はじめまして|ただいま|ひさしぶり|久しぶり)")),
    ("celebrate", re.compile(
        r"合格(?:した|でき)|(?:ようやく|ついに).{0,12}できた|やった[！!、。]|嬉し[いか]|うれし[いか]",
    )),
    ("surprise", re.compile(r"びっくり|驚いた|まさか.{1,28}(?:なんて|とは)")),
    ("humor", re.compile(r"冗談|笑っちゃ|おかしくて笑|笑い話")),
    ("reflection", re.compile(r"どうしよう|一緒に考え|整理して考え|うーん|迷って")),
    ("agreement", re.compile(r"^(?:そうだね|うん[、。 ]|その通り|たしかに|確かに)")),
    ("curiosity", re.compile(r"見てみ|これは何|どんなもの|気になる")),
)


class StageDirection(BaseModel):
    scene: Scene
    intent: StageIntent
    intensity: float = Field(ge=0, le=0.72)
    policy: AdaptivePolicy | None = None
    delivery: StageDelivery | None = None
    focus: StageFocus | None = None
    source: Literal["model", "rules"] = "rules"


_EXPLICIT_SERIOUS = re.compile(r"^(?:真剣な相談|相談)[：:]")


def semantic_scene(message: str, direction: SemanticDirection | None, fallback: Scene) -> Scene:
    if _EXPLICIT_SERIOUS.match(message):
        return "consultation"
    return direction.scene if direction is not None else fallback


def direct_stage(
    message: str,
    scene: Scene,
    performance: PerformancePlan,
    policy: AdaptivePolicy | None = None,
    *,
    has_shared_image: bool = False,
    semantic: SemanticDirection | None = None,
) -> StageDirection:
    if semantic is not None:
        focus = "partner" if semantic.focus == "shared" and not has_shared_image else semantic.focus
        serious = scene == "consultation" or semantic.intent == "serious"
        return StageDirection(
            scene=scene,
            intent="serious" if serious else semantic.intent,
            intensity=min(0.35 if serious else 0.72, performance.intensity),
            policy=policy,
            delivery="subdued" if serious else semantic.delivery,
            focus=focus,
            source="model",
        )
    if scene == "consultation":
        # The settled context beats a playful word or a generated emotion.
        return StageDirection(scene=scene, intent="serious", intensity=min(0.35, performance.intensity), policy=policy)
    intent = next((cue for cue, pattern in _SEMANTIC_CUES if pattern.search(message)), None)
    if intent is None:
        if scene in ("learning", "development"):
            intent = "explanation"
        elif has_shared_image:
            intent = "curiosity"
        else:
            intent = _intent_from_performance(performance)
    return StageDirection(scene=scene, intent=intent, intensity=min(0.72, performance.intensity), policy=policy)


def _intent_from_performance(plan: PerformancePlan) -> StageIntent:
    if plan.emotion == "gentle":
        return "empathy"
    if plan.emotion == "happy":
        return "celebrate"
    if plan.emotion in ("curious", "confused"):
        return "curiosity"
    if plan.emotion == "cautious":
        return "serious"
    return "neutral"
