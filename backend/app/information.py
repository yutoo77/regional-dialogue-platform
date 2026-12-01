"""Information type is separate from eligibility, human review and site facts."""
from __future__ import annotations

import re


def is_information_request(candidate):
    """Conservative compatibility classification from submitted evidence only."""
    if candidate.get("kind") not in ("context", "request", "inquiry") or candidate.get("sentiment") != "neutral":
        return False
    evidence = candidate.get("evidence", [])
    if not evidence:
        return False
    experience_or_wish = (
        r"困|迷(?:っ|い|う)|見つから|見つけられ|分かりにく|わかりにく|不便|足り|少な|多すぎ|"
        r"壊れ|汚れ|危険|うるさ|使えな|利用できな|休めな|なかった|でした|だった|ありました|"
        r"ほし(?:い|く)|欲し|希望|要望|改善|助か|うれし|嬉し|増や|設置して|置いて|"
        r"してもら|していただ|あれば|あったら|あると"
    )
    for item in evidence:
        quote = item.get("quote")
        if not isinstance(quote, str) or not quote.strip() or re.search(experience_or_wish, quote):
            return False
        clauses = re.findall(r"[^。!?！？\n]+(?:[。!?！？]+|$)", quote)
        if not clauses:
            return False
        for clause in clauses:
            clause = clause.strip(" \t\r\n「」『』\"'")
            if not (re.search(r"[?？][。!！?？]*$", clause)
                    or re.search(r"(?:です|ます|でしょう|ある|いる|できる|いい|よい|良い|よろしい|なの)か[。!！]*$", clause)):
                return False
    return True


def is_social(candidate):
    if candidate.get("kind") != "social":
        return False
    # Model labels cannot erase a report. Only a narrow social-only expression
    # is separated; mixed or unknown content remains available to staff.
    expressions = [e.get("quote", "").strip() for e in candidate.get("evidence", [])]
    return bool(expressions) and all(re.fullmatch(
        r"(?:こんにちは|こんばんは|おはようございます|ありがとう(?:ございます|ございました)?|さようなら|よろしく(?:お願いします)?|お疲れ(?:さま|様)です|いい天気ですね)[。!！\s]*", text) for text in expressions)


def information_type(candidate):
    if is_information_request(candidate):
        return "inquiry"
    if is_social(candidate):
        return "social"
    kind = candidate.get("kind")
    return {"appreciation": "appreciation", "problem": "problem", "request": "improvement_request",
            "correction": "correction"}.get(kind, "context" if kind in ("inquiry", "social", "context") else "experience")


def inquiry_subject(candidate):
    text = " ".join(e.get("quote", "") for e in candidate.get("evidence", []))
    for label, pattern in (("休憩場所", r"休憩|ベンチ|休め|座れ"), ("トイレ", r"トイレ|お手洗い"),
                           ("利用時間", r"何時|営業時間|開館|閉館"), ("休館日", r"休館|定休日|休み"),
                           ("利用料金", r"料金|入場料|いくら|有料|無料"), ("道順・アクセス", r"行き方|道順|どこから|入口|アクセス")):
        if re.search(pattern, text):
            return label
    # Unknown subjects are not semantically merged by the application.
    return text[:100] or candidate.get("summary", "案内の問い合わせ")[:100]
