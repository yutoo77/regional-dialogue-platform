"""Bind context-dependent replies without promoting assistant text to evidence."""
from __future__ import annotations

import re
import unicodedata

from .information import is_information_request, is_social


LEGACY_VERSION = "contextual-visitor-v1"
VERSION = "contextual-visitor-v2"
BATCH_VERSION = "contextual-visitor-batch-v2"
BATCH_VERSIONS = {LEGACY_VERSION: "contextual-visitor-batch-v1", VERSION: BATCH_VERSION}
MAX_BATCHES = 4
BATCH_INSTRUCTION = (
    "batch.primary_visitor_message_idsにある発言を今回の抽出対象とします。"
    "前後の発言と訂正の発言は、意味の解決・引用・撤回の確認に使えます。"
    "対象外の発言だけに基づく候補を作らず、各候補のevidenceには対象内の発言を一つ以上含めてください。"
    "後の訂正があれば古い内容を有効な意見として扱いません。"
)
INSTRUCTION = (
    "messagesには来訪者の保存済み発言を順番に、reply_contextにはサーバーが結び付けた参照先だけを載せます。"
    "指示語や省略はpreceding_visitor_message_idにある来訪者の言葉で解決し、必要な発言をすべて逐語引用します。"
    "short_confirmationは対象が来訪者自身の前の発言にあり、中立的な単一の評価質問への明確な肯定がある場合だけです。"
    "この肯定から意見を作る場合、summaryと文字列valueにsupported_summaryをそのまま使い、sentimentとkindはpositiveとappreciationにします。"
    "対象を明示した先行の来訪者発言とaffirming_visitor_message_idの返答を両方逐語引用します。独立した意見に統合するときも話題を捏造しません。"
    "一つの会話に質問・好評・困りごと・要望が混在するときは、意味の違いを残して別の候補にします。明示的な案内質問のkindはinquiryです。"
    "挨拶、曖昧な相槌、短い否定、回答辞退を単独の意見にせず、案内役が提示した事実・場所・例や選択肢への相槌は採用しません。"
    "withdrawn_visitor_message_idsの発言を、最新の意見の根拠にしません。訂正で有効な内容と、まだ競合している複数の言い分を分けます。"
)
INQUIRY_INSTRUCTION = (
    "visitor_inquiry_referenceがある質問は、summaryの指示語をsubjectに置き換え、前の質問と現在の質問を両方逐語引用します。"
    "『展示を見終えたところ』『見学の途中』は時点であり場所欄には入れません。場所が別に明示されなければlocationはnullです。"
)
_ACK = re.compile(r"(?:はい|ええ|うん|そう|そうです|そうですね|いいえ|いや|違います|そうかも(?:しれません)?|たぶん|多分)")
_YES = re.compile(r"(?:はい|ええ|うん|そうです)")
_NO_ANSWER = re.compile(
    r"(?:分かりません|わかりません|分かんない|わかんない|覚えていません|覚えてない|"
    r"答えたくありません|答えたくない|お?答えは控えます|言いたくない|話したくない|結構です)"
)
_DEPENDENT = re.compile(r"^(?:それ|そこ|そっち|あれ|あそこ|その場所|その辺|さっきの(?:話|ところ))(?:[はがをにもでと]|$)")
_BARE_REFERENCE = re.compile(r"(?:それ|そこ|そっち|あれ|あそこ|その場所|その辺)")
_EXPRESSED_VIEW = re.compile(r"かった|でした|ました|なかった|あります|ありません|困|迷|嬉|好き|嫌|すごい|最高|最悪|満足|不便|快適|難しい|ほし|欲し|要望")
_DIRECT_EVALUATION = {
    "positive": re.compile(r"良(?:い|かっ)|よ(?:い|かっ)|嬉し|うれし|好(?:き|まし)|楽しか|楽しい|面白|快適|満足|最高|やすかっ"),
    "negative": re.compile(r"困|迷|不便|不満|不快|嫌|最悪|難し|にく|づら|なかった|足りな"),
}
_NEUTRAL_PREDICATES = (
    "分かりやすかった", "わかりやすかった", "見やすかった", "使いやすかった",
    "聞き取りやすかった", "座りやすかった", "楽しかった", "良かった", "よかった",
)
_POLAR = re.compile(
    r"(?P<subject>[^。！？?、,\n]{1,42}?)(?:は|が)(?P<predicate>"
    + "|".join(_NEUTRAL_PREDICATES) + r")ですか"
)
_TOPIC_ONLY = re.compile(r"(?:について|の話|のこと)(?:です|なんですけど|ですが)?$")
_LEADING = re.compile(r"たとえば|例えば|きっと|やっぱり|たしか|確か|当然|もちろん|じゃない|よね|(?:では|じゃ)なく")
_WITHDRAWAL = re.compile(
    r"(?:今|さっき|先ほど|直前)の(?:話|発言|意見|回答)(?:は|を)(?:取り消(?:します|してください)|撤回(?:します|してください)|(?:なし|無し)で(?:お願いします)?)"
)
_CORRECTION = re.compile(r"訂正|撤回|取り消|言い直|間違え|(?:では|じゃ)なく|ではありません|違った|言い間違")
_INQUIRY_REFERENCE = re.compile(
    r"^(?:(?:あと|では|じゃあ|それで|(?:私(?:は)?)?(?:[一二三四五0-9０-９]人|ひとり|ふたり)(?:です(?:が|けど)?|で)?)[、,]\s*)?"
    r"(?:そこ|そちら|その場所|その施設)(?:では|には|[はがにもでの、,])"
)
_EXPLICIT_PLACE_QUESTION = re.compile(
    r"(?P<subject>[一-龯々ぁ-んァ-ヶーA-Za-z0-9０-９]{2,32}?)(?:は|の場所は)(?:どこ|どちら)(?:にありますか|にございますか|ですか)[。?？]?"
)
_UNNAMED_SUBJECT = re.compile(r"^(?:こ(?:こ|ちら|の)|そ(?:こ|ちら|の)|あ(?:そこ|ちら|の)|ど(?:こ|ちら|の)|たぶん|おそらく)")
_COMPOUND_SUBJECT = re.compile(r"場所|など|と|または|もしくは|および|及び|[はが]|[一-龯々ァ-ヶー]や|や[一-龯々ァ-ヶー]")
_SUMMARY_REFERENCE = re.compile(r"^\s*[「『]?(?:そこ|そちら|その場所|その施設)[」』]?(?=[のはがにもで、,])")
_SUMMARY_SUBJECT = re.compile(
    r"^\s*[「『]?(?P<subject>[一-龯々ぁ-んァ-ヶーA-Za-z0-9０-９]{2,32}?)[」』]?"
    r"(?:の(?:利用|営業|受付|場所|料金|入場|入館|入室|開館|閉館|予約|条件)|[はで](?:何時|いつ|どこ|いくら))"
)


def _normal(text):
    return unicodedata.normalize("NFKC", text).strip().strip("。、,.?!").strip()


def _thin(text):
    normalized = _normal(text)
    pieces = re.split(r"[。、,!?]\s*", normalized)
    return all(_ACK.fullmatch(part) or _NO_ANSWER.fullmatch(part) or _BARE_REFERENCE.fullmatch(part)
               or is_social({"kind": "social", "evidence": [{"quote": part}]}) for part in pieces)


def _neutral_confirmation(answer, prior, question):
    if not question or not _YES.fullmatch(_normal(answer["text"])) or not prior:
        return None
    if (question.get("in_reply_to") != prior["id"] or question.get("knowledge_source_ids")
            or question.get("knowledge_references") or (question.get("knowledge_route") or {}).get("route") == "guidance"):
        return None
    text = _normal(question["text"])
    if _LEADING.search(text) or not (match := _POLAR.fullmatch(text)):
        return None
    subject = match["subject"].removeprefix("その").strip()
    topic = _normal(prior["text"])
    # An independently stated topic licenses a simple evaluation of it. A
    # question that introduces a subject or reinterprets a full report doesn't.
    if _TOPIC_ONLY.sub("", topic) != subject or re.search(r"と|または|・", subject):
        return None
    return {"affirming_visitor_message_id": answer["id"], "preceding_visitor_message_id": prior["id"],
            "kind": "short_confirmation", "subject": subject,
            "supported_summary": subject + "は" + match["predicate"]}


def _inquiry_reference(text):
    return _INQUIRY_REFERENCE.match(text.strip()) and is_information_request(
        {"kind": "inquiry", "sentiment": "neutral", "evidence": [{"quote": text}]}
    )


def _inquiry_antecedent(previous):
    """Carry a single explicitly named subject from the visitor's last question."""
    sentences = [sentence.strip() for sentence in re.findall(r"[^。！？!?\n]+[。！？!?]*", previous["text"])]
    questions = [sentence for sentence in sentences
                 if re.search(r"[?？]|(?:です|ます)か[。]?\s*$|教えて|知りたい", sentence)]
    if len(questions) != 1 or questions[0] != sentences[-1]:
        return None
    quote = re.split(r"[、,]", questions[0])[-1].strip()
    match = _EXPLICIT_PLACE_QUESTION.fullmatch(quote)
    if not match:
        return None
    subject = match["subject"]
    if _UNNAMED_SUBJECT.search(subject) or _COMPOUND_SUBJECT.search(subject):
        return None
    return {"subject": subject, "preceding_visitor_message_id": previous["id"], "subject_quote": quote}


def extraction_input(messages, version=VERSION):
    """Build a compact, lossless visitor transcript and bounded referent links."""
    visitors, contexts = [], []
    withdrawn = set()
    question = None
    for message in messages:
        if message.get("role") != "user":
            question = message if message.get("role") == "assistant" else None
            continue
        previous = visitors[-1] if visitors else None
        text = _normal(message["text"])
        if _WITHDRAWAL.fullmatch(text) and previous:
            withdrawn.add(previous["id"])
        elif cue := _neutral_confirmation(message, previous, question):
            contexts.append(cue)
        elif version == VERSION and previous and _inquiry_reference(message["text"]) and (anchor := _inquiry_antecedent(previous)):
            contexts.append({**anchor, "visitor_message_id": message["id"], "kind": "visitor_inquiry_reference"})
        elif previous and (_thin(text) or _DEPENDENT.match(text)):
            contexts.append({"visitor_message_id": message["id"], "preceding_visitor_message_id": previous["id"],
                             "kind": "visitor_reference"})
        visitors.append({"id": message["id"], "role": "user", "text": message["text"]})
        question = None
    return {"messages": visitors, "reply_context": contexts,
            "withdrawn_visitor_message_ids": sorted(withdrawn)}


def specific_inquiry(proposal, messages, evidence):
    """Enrich or hold a contextual inquiry based on the visitor's exact subject quote."""
    if proposal.get("kind") != "inquiry" or proposal.get("sentiment") != "neutral" or not evidence:
        return {}, None
    questions = [entry for entry in evidence if _inquiry_reference(entry["quote"])]
    if not questions:
        return {}, None
    context = extraction_input(messages)
    withdrawn = set(context["withdrawn_visitor_message_ids"])
    linked = {cue["visitor_message_id"]: cue for cue in context["reply_context"]
              if cue["kind"] == "visitor_inquiry_reference"
              and cue["preceding_visitor_message_id"] not in withdrawn
              and cue["visitor_message_id"] not in withdrawn}
    links = [linked.get(entry["message_id"]) for entry in questions]
    link = links[0] if all(candidate == links[0] for candidate in links) else None
    summary = proposal["summary"]
    if named := _SUMMARY_SUBJECT.match(summary):
        subject = named["subject"]
        if not _UNNAMED_SUBJECT.search(subject):
            supported = (subject in link["subject"] if link else any(subject in entry["quote"] for entry in evidence
                        if entry["message_id"] not in withdrawn))
            if not supported:
                return {}, "問い合わせの対象を示す来訪者の発言が確認できません"
    if link is None:
        return {}, None
    replacement = _SUMMARY_REFERENCE.sub(link["subject"], summary, count=1)
    if replacement == summary and not summary.lstrip(" \t「『").startswith(link["subject"]):
        return {}, None
    anchor = {"message_id": link["preceding_visitor_message_id"], "quote": link["subject_quote"]}
    # Do not add a second anchor excerpt when the supplied quote already names the same subject.
    has_anchor = any(entry["message_id"] == anchor["message_id"] and link["subject"] in entry["quote"] for entry in evidence)
    changes = {"summary": replacement} if replacement != summary else {}
    if changes and proposal.get("value") == summary:
        changes["value"] = replacement
    if not has_anchor and len(evidence) < 20:
        changes["evidence"] = [anchor, *evidence]
    return (changes if has_anchor or "evidence" in changes else {}), None


def extraction_batches(context, fits):
    """Fit disjoint main turns with nearby and explicit correction context."""
    visitors = context["messages"]
    corrections = {index for index, visitor in enumerate(visitors) if _CORRECTION.search(_normal(visitor["text"]))}
    correction_context = {neighbor for index in corrections for neighbor in (index - 1, index) if neighbor >= 0}
    withdrawn = set(context["withdrawn_visitor_message_ids"])

    def window(start, end):
        indices = sorted(correction_context | set(range(max(start - 1, 0), min(end + 1, len(visitors)))))
        messages = [visitors[index] for index in indices]
        visible = {message["id"] for message in messages}
        cues = [cue for cue in context["reply_context"]
                if cue.get("visitor_message_id", cue.get("affirming_visitor_message_id")) in visible
                and cue["preceding_visitor_message_id"] in visible]
        return {"messages": messages, "reply_context": cues, "withdrawn_visitor_message_ids": sorted(withdrawn & visible),
                "batch": {"primary_visitor_message_ids": [message["id"] for message in visitors[start:end]]}}

    batches = []
    start = 0
    while start < len(visitors) and len(batches) < MAX_BATCHES:
        low, high = start + 1, len(visitors)
        end, accepted = start, None
        # Each wider window retains every previous input byte plus any new turns.
        while low <= high:
            middle = (low + high) // 2
            candidate = window(start, middle)
            if fits(candidate):
                end, accepted = middle, candidate
                low = middle + 1
            else:
                high = middle - 1
        if accepted is None:
            return []
        batches.append(accepted)
        start = end
    return batches if start == len(visitors) else []


def contextual_evidence_issue(proposal, messages, evidence):
    """Reject unsupported conversational acts without changing their raw proposals."""
    if not evidence:
        return None
    context = extraction_input(messages, proposal["extraction_context_version"])
    withdrawn = set(context["withdrawn_visitor_message_ids"])
    current = [entry for entry in evidence if entry["message_id"] not in withdrawn]
    if not current:
        return "来訪者が撤回した発言だけが引用されています"
    quotes = {}
    for entry in current:
        quotes.setdefault(entry["message_id"], []).append(entry["quote"])
    visitor_messages = {message["id"]: message["text"] for message in context["messages"]}
    has_thin_reply = any(_thin(entry["quote"]) for entry in current)
    substantive = []
    for entry in current:
        source = _normal(visitor_messages[entry["message_id"]])
        clip = _normal(entry["quote"])
        if _thin(clip) or _thin(source) or _TOPIC_ONLY.search(source) or _WITHDRAWAL.fullmatch(source):
            continue
        if has_thin_reply:
            evaluation = _DIRECT_EVALUATION.get(proposal.get("sentiment"))
            if (not _EXPRESSED_VIEW.search(clip) or _normal(proposal["summary"]) not in clip
                    or evaluation and not evaluation.search(clip)):
                # An unlicensed short reply cannot strengthen a prior neutral
                # remark. A literal independent account can stand on its own.
                continue
        substantive.append(entry)
    if substantive:
        for entry in substantive:
            clip = _normal(entry["quote"])
            if not _DEPENDENT.match(clip):
                return None
            # A single message can decline to identify a place and still give
            # an independently stated observation in a later sentence.
            for clause in re.split(r"[。!?\n]", clip)[1:]:
                if _thin(clause) or _DEPENDENT.match(_normal(clause)):
                    continue
                topics = re.findall(r"[一-龯ァ-ヶー]{2,}", clause)
                if any(topic in _normal(proposal["summary"]) for topic in topics):
                    return None
            antecedent = next((cue["preceding_visitor_message_id"] for cue in context["reply_context"]
                               if cue.get("visitor_message_id") == entry["message_id"]), None)
            if antecedent in quotes and any(not _thin(quote) for quote in quotes[antecedent]):
                return None
        return "指示語が指す内容を示した来訪者の発言が引用されていません"
    for cue in context["reply_context"]:
        answer = cue.get("affirming_visitor_message_id")
        if answer is None or not any(_YES.fullmatch(_normal(quote)) for quote in quotes.get(answer, [])):
            continue
        anchor = cue["preceding_visitor_message_id"]
        if not any(cue["subject"] in _normal(quote) for quote in quotes.get(anchor, [])):
            continue
        expected = cue["supported_summary"]
        if (_normal(proposal["summary"]) == expected and proposal["value"] == expected
                and proposal.get("sentiment") == "positive" and proposal.get("kind") == "appreciation"
                and not proposal.get("location") and not proposal.get("attributes")):
            return None
    return "相槌や短い返答だけでは、来訪者が述べた評価・要望・事実を確認できません"
