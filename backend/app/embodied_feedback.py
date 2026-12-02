from __future__ import annotations

import re
import unicodedata
from typing import Literal

WavePreference = Literal["restrained", "expressive"]

_SELF = r"(?:(?:私は|わたしは|僕は|ぼくは|自分は)(?:、)?\s*)?"
_WAVE = r"手(?:を)?振"
_AMOUNT = r"(?:(?:もう少し|少し|ちょっと)\s*)?"
_EXPRESSIVE = rf"{_AMOUNT}(?:大きく|大きめ(?:に)?)"
_RESTRAINED = rf"{_AMOUNT}(?:小さく|小さめ(?:に)?|控えめ(?:に)?)"
_LIKES = r"(?:方|ほう|とき|時)?(?:が)?(?:好き|好み)(?:です|だよ|だな)?"
_AFTER_WAVE = r"(?:に)?(?:して|振って)(?:ほしい|欲しい|もらえると嬉しい|くれると助かる)(?:です)?"


def _wave_feedback_pattern(strength: str) -> re.Pattern[str]:
    return re.compile(
        rf"{_SELF}(?:"
        rf"{strength}\s*{_WAVE}って(?:くれる|もらう)?{_LIKES}"
        rf"|{_WAVE}る(?:とき|時)(?:は|に)\s*{strength}(?:{_AFTER_WAVE}|(?:な)?{_LIKES})"
        rf"|{_WAVE}り(?:は|が)\s*{strength}(?:の)?{_LIKES}"
        rf")"
    )


_WAVE_FEEDBACK: tuple[tuple[WavePreference, re.Pattern[str]], ...] = (
    ("restrained", _wave_feedback_pattern(_RESTRAINED)),
    ("expressive", _wave_feedback_pattern(_EXPRESSIVE)),
)
_SHARED_EPISODE = re.compile(
    r"しずく(?:さん)?と(?:一緒に)?[^。！？!?\r\n「」:：]{2,70}"
    r"(?:を見た|を見ました|を作った|を作りました|を解いた|を解きました|で遊んだ|で遊びました)"
    r"(?:のが(?:楽しかった|嬉しかった|うれしかった)(?:です)?)?"
)


def _clean_sentence(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().rstrip("。!").strip()


def classify_wave_feedback(value: str) -> WavePreference | None:
    """Recognize a small family of explicit, durable wave preferences."""
    content = _clean_sentence(value)
    for strength, pattern in _WAVE_FEEDBACK:
        if pattern.fullmatch(content):
            return strength
    return None


def is_shared_episode(value: str) -> bool:
    """Only a first-person report about a named shared event, never a camera inference."""
    return _SHARED_EPISODE.fullmatch(_clean_sentence(value)) is not None
