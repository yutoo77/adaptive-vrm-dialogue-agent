from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.adaptive_policy import infer_scene
from app.conversation import DialoguePurpose, TurnIntent
from app.interaction import ResponseStyle

_CLAUSE = re.compile(r"[。！？!?;；\n、，]+|(?:けど|けれど(?:も)?|だけど|なので)[、，\s]*")
_PAIRS = {"「": "」", "『": "』", "“": "”", '"': '"', "`": "`"}
_STYLE_KEYS: dict[str, ResponseStyle] = {
    "短く": "concise", "簡潔に": "concise", "一言で": "concise", "手短に": "concise",
    "結論だけ": "concise", "要点だけ": "concise", "一文だけ": "concise", "一文で": "concise", "詳しく": "detailed",
    "理由まで": "detailed", "手順まで": "detailed", "具体例も": "detailed",
    "初心者向けに": "beginner", "やさしく": "beginner",
}
_STYLE_REQUEST = re.compile(
    rf"({'|'.join(map(re.escape, _STYLE_KEYS))})(?:で|を)?\s*"
    r"(?:答えて|教えて|説明して|整理して|お願い|知りたい|聞きたい)?"
    r"(?:ほしい|欲しい|ね|もら(?:える|えますか)|くれる|ください|したい|で大丈夫|でいい)?\s*$"
)
_PHATIC = re.compile(
    r"(?:おはよう(?:ございます)?|こんにちは|こんばんは|おやすみ|ありがと(?:う)?|またね|了解|うん|はい)[。！？!?\s]*"
)
_RECALL = re.compile(
    r"(?:前回の|この前の|以前の|当時の|前に話|話した|覚えて(?:る|いる|いた)|さっきの|思い出|"
    r"あの(?:時|話|件|とき)|(?:予定|話|件)の続き|(?:案|話|論点)(?:に|へ)戻|最初に話|記憶)|"
    r"(?:昨日|先週|先月)の(?:話|件|計画|予定)|"
    r"(?:昨日|先週|先月|当時).{0,30}(?:決めた|どうなった|だった[？?]|覚えて|話した)"
)
_SHIFT = re.compile(
    r"^(?:さて[、\s]*)?(?:話は変わる|別の話|別件|話題を変え|ところで|全然違う話)"
)
_LISTEN = re.compile(
    r"(?:ただ|少し|ちょっと)?(?:話を|話だけ|黙って)?聞いて(?:いて|て)?"
    r"(?:ほしい|欲しい|くれる|くれない|くれたら|くれれば|ください|もらえる|もらえたら|ほしいだけ)\s*$"
    r"|(?:助言|アドバイス|解決策)(?:は|も|を)?(?:要らない|いらない|不要|出さないで|なくていい|なしで)(?:から)?\s*$"
)
_CRITIQUE = re.compile(
    r"(?:反対意見|批判的な意見|反論|欠点|弱点|見落とし|懸念|リスク)(?:を|も|が)?"
    r"(?:率直に|遠慮なく|先に)?(?:教えて|指摘して|挙げて|見て|聞きたい|知りたい|出して|ある|あったら言って)"
    r"(?:ほしい|欲しい|ね|くれる|ください)?\s*$"
)
_COMPARE = re.compile(
    r"(?:比較して|比べて|比べたい|判断基準を整理して|一緒に考えて|一緒に考えたい)"
    r"(?:ほしい|欲しい|ね|くれる|ください)?\s*$"
)
_CLOSING = re.compile(
    r"(?:(?:じゃあ|では|それじゃ)\s*)?(?:(?:今日|今回)は(?:もう)?ここまで(?:にしよう|にするね|で大丈夫|で終わり|ね)?"
    r"|そろそろ(?:終わりにしよう|切り上げよう)(?:か|ね)?|また(?:明日|今度|ね)(?:ね)?|おやすみ(?:なさい)?)"
)
_REQUEST_BEFORE_CLOSING = re.compile(
    r"[？?]|(?:教えて|確認して|説明して|答えて|聞かせて|比較して|比べて|覚えておいて|知りたい)"
    r"(?:ほしい|欲しい|ください|くれる|ね)?\s*(?:[。！!;；\n、，]|$)"
)
_TIRED = re.compile(r"(?:^|(?:今日は|今は|いまは))\s*(?:ちょっと|少し)?疲れ(?:た|てる|ています)(?:よ|んだ|んです)?$")
_PLEASED = re.compile(r"(?:^|(?:今日は|今は|いまは))\s*(?:すごく|とても)?(?:嬉し|うれし)い(?:です|よ|んだ|んです)?$")


@dataclass(frozen=True, slots=True)
class TurnBrief:
    purpose: DialoguePurpose
    explicit_style: ResponseStyle | None = None
    intent: TurnIntent | None = None
    declared_state: Literal["tired", "pleased"] | None = None
    phatic: bool = False
    explicit_recall: bool = False
    topic_changed: bool = False
    single_sentence: bool = False

    @property
    def skip_personal_recall(self) -> bool:
        # A present request to listen is not permission to mine old experiences;
        # explicit temporal/recall wording can still ground what they want heard.
        return self.phatic or self.intent == "closing" or (self.intent == "listen" and not self.explicit_recall)


def unquoted_text(message: str) -> str:
    pending: list[str] = []
    output: list[str] = []
    for char in message:
        if pending and char == pending[-1]:
            pending.pop()
            output.append(" ")
        elif closer := _PAIRS.get(char):
            pending.append(closer)
            output.append(" ")
        else:
            output.append(" " if pending else char)
    return "".join(output)


def interpret_turn(message: str) -> TurnBrief:
    """Recognize narrow explicit requests. The main reply still interprets the full turn."""
    direct = unquoted_text(message).strip()
    if not direct:
        return TurnBrief("general")
    explicit_style = intent = declared_state = None
    single_sentence = False
    clauses = [part.strip() for part in _CLAUSE.split(direct) if part.strip()]
    for clause in clauses:
        if style := _STYLE_REQUEST.search(clause):
            explicit_style = _STYLE_KEYS[style[1]]
            single_sentence = style[1].startswith("一文")
        if _LISTEN.search(clause):
            intent = "listen"
        elif _CRITIQUE.search(clause):
            intent = "critique"
        elif _COMPARE.search(clause):
            intent = "compare"
        if _TIRED.search(clause):
            declared_state = "tired"
        elif _PLEASED.search(clause):
            declared_state = "pleased"
    if clauses and intent is None and _CLOSING.fullmatch(clauses[-1]) and not direct.endswith(("？", "?")):
        earlier = direct[:direct.rfind(clauses[-1])]
        if not _REQUEST_BEFORE_CLOSING.search(earlier):
            intent = "closing"
    phatic = bool(_PHATIC.fullmatch(message.strip()))
    purpose = "learning" if direct.startswith(("資料を調べて：", "資料を調べて:")) else infer_scene(direct)
    if intent == "listen":
        purpose = "consultation"
    elif intent == "closing":
        purpose = "casual"
    return TurnBrief(
        purpose, explicit_style, intent, declared_state, phatic,
        bool(_RECALL.search(direct)), bool(_SHIFT.match(direct)), single_sentence,
    )
