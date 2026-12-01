"""Turn pacing for character dialogue, independent from retrieval decisions."""
from __future__ import annotations

import re
import unicodedata


_CLOSING = re.compile(
    r"(?:これで終わり(?:ます|です)?|(?:会話|お話)を(?:終了|終わりに)(?:します|したいです)?|"
    r"(?:^|[。!、,]\s*)終了(?:します|したいです)|終わりに(?:します|したいです)|もう結構(?:です)?|ではまた|さようなら)$"
)
_DECLINE = re.compile(
    r"(?:答えたくない|答えません|答えは控えます)(?:です|ので|[。!！、,]|$)"
)
_POLITE_BOUNDARY = re.compile(r"(?:答え|話し)たく(?:は)?ありません(?:[、。！!]|$)|(?:その(?:こと|話|質問)は)?(?:お答え|回答)を控え(?:たいです|させてください|ます)")
_LEAVING = re.compile(r"(?:^|[。!、,]\s*)(?:そろそろ|では|もう)(?:帰ります|失礼します)(?:[。!]\s*(?:もう大丈夫です|ありがとう(?:ございました)?))?[。!]*$")
_UNCERTAIN = re.compile(
    r"(?:分かりません|わかりません|覚えていません|覚えてない|思い出せません|"
    r"答えられません|答えできません|答えません|お答えは控えます)(?:[、。!！\s]|です|$)"
)
_QUESTION_END = re.compile(r"[?？]\s*$|(?:です|ます|でしょう|ある|いる|できる|行ける)か[。!！]?\s*$")
_ASK_FOR_DETAIL = re.compile(r"(?:教えて|聞かせて|お話し)(?:ください|もらえますか|いただけますか)[。!！]?$")
_CORRECTION = re.compile(
    r"言い直|訂正(?:します|です|したい)|(?:さっき|先ほど)の[^。]{0,35}(?:違いま|間違)|"
    r"(?:ではなく|ではなかった)[、,]"
)
_DISTRESS = re.compile(r"怖かった|つらかった|本当に困|ものすごく困|腹が立|我慢でき")
_GREETING = re.compile(r"こんにちは|こんばんは|おはよう(?:ございます)?")
_FAREWELL = re.compile(r"(?:今日は)?(?:これで|そろそろ)(?:失礼します|終わります|終了します)|ではまた|さようなら")
_EXPLICIT_DECLINE = re.compile(r"(?:そこについては|それについては|その質問には|"
                               r"(?:どこで|いつ|何を|どの場所で)[^。、,!?\nは]{0,24}かは)?"
                               r"(?:話したくありません|答えたくありません|答えたくないです|回答は控えます)")
_THANKS = re.compile(r"ありがとう(?:ございました|ございます)?")


def stop_signal(text, *, expanded=False, include_closing=True):
    """Recognize explicit boundaries without treating a facility's closing time as one."""
    value = unicodedata.normalize("NFKC", text.strip())
    if _QUESTION_END.search(value) or re.search(r"教えて|案内して|知りたい", value):
        return None
    if include_closing and (_CLOSING.search(value.rstrip("。! ")) or expanded and _LEAVING.search(value)):
        return "close"
    if _DECLINE.search(value) or _UNCERTAIN.search(value) or expanded and _POLITE_BOUNDARY.search(value):
        return "accept_boundary"
    return None


def is_correction(text):
    return bool(_CORRECTION.search(unicodedata.normalize("NFKC", text)))


def fixed_social_turn(text, *, conversational=False):
    """Only shortcut an entire, unambiguous greeting or ending."""
    value = unicodedata.normalize("NFKC", text.strip())
    parts = [part.strip() for part in re.split(r"[。!\n]+", value) if part.strip()]
    if len(parts) == 1 and _GREETING.fullmatch(parts[0]):
        if conversational:
            greeting = "おはようございます" if parts[0].startswith("おはよう") else parts[0]
            return "greeting", f"{greeting}。ゆっくりお話ししましょうね。"
        return "greeting", "お話しできてうれしいです。よろしくお願いします。"
    if parts and _FAREWELL.fullmatch(parts[-1]) and all(
        _THANKS.fullmatch(part) or _EXPLICIT_DECLINE.fullmatch(part) for part in parts[:-1]
    ):
        if any(_EXPLICIT_DECLINE.fullmatch(part) for part in parts[:-1]):
            return "decline_and_close", ("話せることだけで大丈夫ですよ。お気をつけて。" if conversational
                                         else "無理にお答えいただかなくて大丈夫です。どうぞお気をつけて。")
        return "closing", ("またお話ししましょうね。お気をつけて。" if conversational
                           else "お話しできてよかったです。どうぞお気をつけて。")
    return None


def turn_context(messages, *, guidance, intentions=(), conversational=False, intent_closing_only=False):
    if guidance:
        return {"action": "guide", "visitor_followup": False, "delivery": "direct"}
    last = next((message["text"] for message in reversed(messages) if message["role"] == "user"), "")
    value = unicodedata.normalize("NFKC", last)
    signal = stop_signal(value, include_closing=not intent_closing_only) or next((action for intent, action in (
        ("closing", "close"), ("boundary", "accept_boundary"),
    ) if intent in intentions), None)
    if signal:
        return {"action": signal, "visitor_followup": False, "delivery": "gentle"}
    if is_correction(value) or "correction" in intentions:
        return {"action": "accept_correction", "visitor_followup": False, "delivery": "calm"}
    if _DISTRESS.search(value):
        return {"action": "listen", "visitor_followup": False, "delivery": "calm"}
    if _QUESTION_END.search(value) or "question" in intentions or "smalltalk" in intentions:
        return {"action": "answer_visitor", "visitor_followup": False, "delivery": "natural"}
    # Skip the initial greeting when considering whether to ask again.
    previous = next((m for m in reversed(messages[1:]) if m["role"] == "assistant"), {})
    words = previous.get("text", "")
    asked = previous.get("interaction") == "clarify" or bool(_QUESTION_END.search(words))
    if conversational and not asked:
        sentences = re.findall(r"[^。!?！？\n]+[。!?！？]*", words)
        asked = any(_QUESTION_END.search(part) or _ASK_FOR_DETAIL.search(part) for part in sentences)
    return {"action": "listen", "visitor_followup": not asked, "delivery": "natural"}
