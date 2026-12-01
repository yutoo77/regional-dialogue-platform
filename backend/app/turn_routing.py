"""Identify the part of a turn that needs facility guidance without altering the turn."""
import re
import unicodedata

from .dialogue_policy import is_correction, stop_signal
from .grounded_guidance import live_question
from .knowledge import SUBJECTS, _concepts, _explicit_question, query_terms, route_knowledge


_CLAUSE = re.compile(r"[^。!?！？\n]+[。!?！？]*")
_EXPERIENCE = re.compile(r"良かった|よかった|楽しかった|面白かった|きれい|迷いま|迷った|分かりにく|わかりにく|困っ|見つからな")
_CONTRAST = re.compile(r"けれど|けど|ですが|一方")
_TOPIC_BOUNDARY = re.compile(r"[、,\n]|けれど|けど|ですが|一方")
_REFERENCE = re.compile(r"そこ|そちら|あそこ|その(?:場所|設備)|^(?:次は|じゃあ|では|ほか|他に|例の)")
_UNSPECIFIED = re.compile(r"^(?:どこ|どちら|どこから|何時まで|いくら)(?:ですか)?[?？。]*$")
_DIRECT_PLACE = re.compile(r"(?:休憩所|休憩スペース|トイレ|お手洗い|駐車場|展望台|エレベーター)"
                           r"(?:は|の場所は)(?:どこ|どちら)ですか[?。]?")


def direct_place_turn(text):
    """Recognize one explicit location question about an existing search subject."""
    question = unicodedata.normalize("NFKC", text.strip())
    if not _DIRECT_PLACE.fullmatch(question):
        return None
    plan = route_knowledge(text)
    if plan["route"] != "guidance":
        return None
    return {**plan, "question": text, "intentions": ["question"], "method": "direct_place"}


def _single_topic(text):
    if len(_concepts(text) & SUBJECTS) != 1:
        return None
    return next((part.strip() for part in reversed(_TOPIC_BOUNDARY.split(text)) if _concepts(part) & SUBJECTS), None)


def prior_facility_topic(messages):
    """Carry a subject, never an earlier reply's factual claims or citations."""
    for row in reversed(messages[-7:-1]):
        if row["role"] == "assistant" and row.get("knowledge_references"):
            query = row.get("knowledge_route", {}).get("query", "")
            if query and len(_concepts(query) & SUBJECTS) <= 1:
                return query
        if row["role"] == "user" and (topic := _single_topic(row["text"])):
            return topic
    return None


def rule_turn_plan(messages):
    text = messages[-1]["text"]
    parts = [match.group().strip() for match in _CLAUSE.finditer(text) if match.group().strip()]
    signal = stop_signal(text, expanded=True)
    intents = []
    if any(_EXPERIENCE.search(_CONTRAST.split(part, 1)[0]) and (
        not _explicit_question(part) or _CONTRAST.search(part)
    ) for part in parts):
        intents.append("experience")
    if is_correction(text):
        intents.append("correction")
    boundary = signal == "accept_boundary" or any(stop_signal(part, expanded=True) == "accept_boundary" for part in parts[:-1])
    if boundary:
        intents.append("boundary")
    if signal == "close":
        intents.append("closing")
    if signal:
        reason = "会話を終える意思を受け止めます" if signal == "close" else "不明・回答辞退の申告を受け止めます"
        return {"route": "hearing", "query": text, "keywords": [], "reason": reason, "intentions": intents}

    prior = prior_facility_topic(messages)
    facility_requests = []
    for index, part in enumerate(parts):
        referential = bool(_UNSPECIFIED.fullmatch(part) or _REFERENCE.search(part) and not (_concepts(part) & SUBJECTS))
        topic = None
        if referential:
            topic = next((hint for earlier in reversed(parts[:index]) if (hint := _single_topic(earlier))), prior)
        decision = route_knowledge(part, topic)
        if live_question(part):
            decision = {"route": "guidance", "query": part, "keywords": [], "reason": "現時点の施設状況の確認です"}
        elif referential and decision["route"] == "guidance":
            if not topic:
                decision = {"route": "clarify", "query": part, "keywords": [], "reason": "案内先の対象が特定できません"}
            elif not decision.get("context_used"):
                query = f"{topic[-499:]}\n{part[:1500]}"
                decision = {**decision, "query": query, "keywords": query_terms(query), "context_used": True}
        if decision["route"] != "hearing":
            facility_requests.append((index, part, decision))
    if facility_requests or any(_explicit_question(part) for part in parts):
        intents.append("question")
    if not facility_requests:
        # A question in a different sentence does not turn a statement about a
        # past experience into a request for facility directions.
        return {"route": "hearing", "query": text, "keywords": query_terms(text),
                "reason": "施設案内が必要な依頼はありません", "intentions": intents}
    if len(facility_requests) == 1:
        _, question, decision = facility_requests[0]
        return {**decision, "question": question, "intentions": intents}
    first, _, decision = facility_requests[0]
    last = facility_requests[-1][0]
    query = "\n".join(item["query"] for _, _, item in facility_requests)[:1500]
    # If only one of several requests can be resolved, do not silently discard
    # the remainder. Give grounded guidance with partial coverage where possible.
    route = "guidance" if any(item["route"] == "guidance" for _, _, item in facility_requests) else "clarify"
    return {**decision, "route": route, "query": query, "keywords": query_terms(query),
            "question": "".join(parts[first:last + 1]), "intentions": intents}
