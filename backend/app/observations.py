"""Mechanical eligibility is distinct from human review and factual verification."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import re
import unicodedata

from .validation import validate_candidate
from .information import information_type, is_information_request, is_social
from .extraction_context import BATCH_VERSIONS, VERSION as CONTEXTUAL_EXTRACTION_VERSION, contextual_evidence_issue, specific_inquiry


def _normal(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).casefold()


def supported_evidence(evidence, messages):
    users = {m["id"]: m.get("text", "") for m in messages if m.get("role") == "user"}
    return [e for e in evidence if e.get("quote", "").strip() and e["quote"] in users.get(e.get("message_id"), "")]


def _supported(evidence, messages):
    return bool(evidence) and len(supported_evidence(evidence, messages)) == len(evidence)


_KANJI_DIGITS = dict(zip("〇一二三四五六七八九", range(10)))
_KANJI_DIGITS["零"] = 0
_KANJI_NUMBER = re.compile(r"(?:([一二三四五六七八九]?)千)?(?:([一二三四五六七八九]?)百)?"
                           r"(?:([一二三四五六七八九]?)十)?([〇零一二三四五六七八九])?")
_APPROXIMATE = re.compile(r"くらい|ぐらい|ほど|約|頃|ごろ|前後|およそ|だいたい")
_BOUNDED = re.compile(r"以上|以下|未満|少なくとも|最大|最低|から[^。]+まで|[〜～]")
_RETRACTION_TEXT = r"(?:では|じゃ)(?:な(?:く|い|かっ)|ありません)|とは違"
_RETRACTED = re.compile(_RETRACTION_TEXT)
_MEASURE = re.compile(
    r"(?P<number>(?<![0-9.,+-])[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?|[〇零一二三四五六七八九十百千]+)"
    r"\s*(?P<unit>本|個|台|枚|人|件|回|点|歳|基|袋|冊|箱|組|匹|つ|メートル)(?!目)"
)
_CALENDAR_DATE = re.compile(
    r"(?:(?P<year>\d{4})年)?(?P<month>\d{1,2})月(?P<day>\d{1,2})日"
    r"|(?P<iso_year>\d{4})[-/](?P<iso_month>\d{1,2})[-/](?P<iso_day>\d{1,2})(?!\d)"
)
_NAMED_PLACE = re.compile(r"(?:地下)?[0-9一二三四五六七八九十]+階|(?:正面|中央|北東|北西|南東|南西|北|南|東|西)(?:玄関|入口|出口|口)")
_TIME_AS_PLACE = re.compile(
    r"(?:た(?:あと|後|直前|直後|ばかり)|(?:終え|終わっ|始め|始まっ)たところ)$"
    r"|^(?:見学|観覧|観賞|鑑賞|体験|利用|入館|来館|来場|滞在|展示|移動|待機)(?:の)?(?:途中|前|後|前後|直前|直後|最中|終わり際)$"
    r"|^(?:正午|朝|午前|午後|昼|夕方|夜|開館前|閉館後|(?:\d{1,2}|[一二三四五六七八九十]+)時(?:\d{1,2}分)?(?:ごろ|頃)?)$"
)


def describes_time(value):
    """Recognize clear timing, preserving ambiguous phrases such as 曲がったところ."""
    return bool(_TIME_AS_PLACE.search(_normal(value)))


def _numbers_in(raw, unit):
    """Read literal Arabic numbers and common Japanese counts, never estimate vague quantities."""
    text = unicodedata.normalize("NFKC", raw)
    unit = unicodedata.normalize("NFKC", unit or "").strip()
    # A floor or clock number is not a quantity when the proposed unit is 本.
    explicit_unit = rf"(?=\s*{re.escape(unit)})" if unit else ""
    tokens = re.findall(
        r"(?<![0-9.,+-])[-+]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?" + explicit_unit, text,
    )
    values = [Decimal(token.replace(",", "")) for token in tokens]
    count_chars = "〇零一二三四五六七八九十百千万億"
    counter = explicit_unit or r"(?=$|[本個台枚人件回分時階つ度])"
    for token in re.findall(rf"(?<![{count_chars}])[{count_chars}]+" + counter, text):
        if count := _KANJI_NUMBER.fullmatch(token):
            thousands, hundreds, tens, units = count.groups()
            grouped = sum((_KANJI_DIGITS[digit] if digit else 1) * scale
                          for digit, scale in zip((thousands, hundreds, tens), (1000, 100, 10))
                          if digit is not None)
            values.append(grouped + _KANJI_DIGITS.get(units, 0))
    return values


def staff_edited_field(record, key):
    if key in (record.get("staff_evidence_fields") or []):
        return True
    # Historical rows have the before/after revision but no per-field marker.
    for edit in reversed(record.get("history") or []):
        before, after = edit.get("before"), edit.get("after")
        if isinstance(before, dict) and isinstance(after, dict) and before.get(key) != after.get(key):
            return after.get(key) == record.get(key)
    return False


def _source_contexts(evidence, messages):
    cited_ids = {entry["message_id"] for entry in evidence}
    return [message["text"] for message in messages if message["role"] == "user" and message["id"] in cited_ids]


def _source_retractions(evidence, messages):
    cited_ids = {entry["message_id"] for entry in evidence}
    first = next((index for index, message in enumerate(messages) if message["id"] in cited_ids), len(messages))
    return [message["text"] for message in messages[first:] if message["role"] == "user"
            and re.search(_RETRACTION_TEXT, message["text"])]


def _place_mentions(literal, text):
    if _NAMED_PLACE.fullmatch(literal):
        return (match for match in _NAMED_PLACE.finditer(text) if match.group() == literal)
    return re.finditer(re.escape(literal), text)


def _explicitly_mentioned(value, quotes, contexts, *, retractions=()):
    literal = _normal(value)
    if not literal or not any(any(_place_mentions(literal, _normal(quote))) for quote in quotes):
        return False
    if _NAMED_PLACE.fullmatch(literal) and not any(any(_place_mentions(literal, _normal(context))) for context in contexts):
        return False
    for context in (*contexts, *retractions):
        for clause in re.split(r"[。、！？!?\n]", _normal(context)):
            for match in _place_mentions(literal, clause):
                if _RETRACTED.match(clause[match.end():]) or re.search(r"たぶん|多分|おそらく|かもしれ", clause):
                    return False
    return True


def _measure_mentions(quotes):
    exact, imprecise, retracted = set(), set(), set()
    for quote in quotes:
        for clause in re.split(r"[。、！？!?\n]", unicodedata.normalize("NFKC", quote)):
            for match in _MEASURE.finditer(clause):
                tail = clause[match.end():].lstrip()
                destination = exact
                if _RETRACTED.match(tail):
                    destination = retracted
                elif _APPROXIMATE.search(clause) or _BOUNDED.search(clause):
                    destination = imprecise
                destination.update((number, match["unit"]) for number in _numbers_in(match["number"], None))
    return exact, imprecise, retracted


def _exact_measures(quotes, contexts=()):
    exact, imprecise, retracted = _measure_mentions(quotes)
    _, context_imprecise, context_retracted = _measure_mentions(contexts)
    return exact - imprecise - retracted - context_imprecise - context_retracted


def _approximate_measures(texts):
    clauses = [clause for text in texts
               for clause in re.split(r"[。、！？!?\n]", unicodedata.normalize("NFKC", text))
               if _APPROXIMATE.search(clause) and not _BOUNDED.search(clause)]
    _, imprecise, retracted = _measure_mentions(clauses)
    return imprecise - retracted


def _dates(texts, *, retracted=False):
    dates = set()
    for text in texts:
        normalized = unicodedata.normalize("NFKC", text)
        for match in _CALENDAR_DATE.finditer(normalized):
            if bool(_RETRACTED.match(normalized[match.end():].lstrip())) != retracted:
                continue
            year, month, day = match.groups()[:3] if match["month"] else match.groups()[3:]
            dates.add((int(year) if year else None, int(month), int(day)))
    return dates


def _checked_fields(candidate, messages):
    evidence = supported_evidence(candidate.get("evidence", []), messages)
    quotes = [entry["quote"] for entry in evidence]
    contexts = _source_contexts(evidence, messages)
    changes, checked, held = {}, {}, {}
    for key in ("location", "value"):
        value = candidate.get(key)
        if value is None:
            continue
        if staff_edited_field(candidate, key):
            checked[key] = "staff_edit"
            continue
        if key == "location":
            supporting = evidence + [entry for attribute in candidate.get("attributes", [])
                if attribute.get("name") in ("location", "place")
                and _normal(attribute.get("value")) == _normal(value)
                for entry in supported_evidence(attribute.get("evidence", []), messages)]
            temporal = describes_time(value)
            supported = isinstance(value, str) and not temporal and _explicitly_mentioned(
                value, [entry["quote"] for entry in supporting], _source_contexts(supporting, messages),
                retractions=_source_retractions(supporting, messages),
            )
            reason = ("場所欄に時点が記載されているため、場所は不明として扱います。" if temporal
                      else "場所を引用から確認できないか、場所の訂正を含みます。")
        elif type(value) in (int, float):
            measures = _exact_measures(quotes, contexts + _source_retractions(evidence, messages))
            standalone = {number for quote in contexts
                if re.fullmatch(r"\s*[+-]?\d+(?:\.\d+)?\s*[。.]?\s*", unicodedata.normalize("NFKC", quote))
                for number in _numbers_in(quote, None)}
            quantities = {number for number, _ in measures} | standalone
            supported = len(measures) <= 1 and quantities == {Decimal(str(value))}
            reason = "数値、単位、概数または訂正を引用から一意に確認できません。"
        elif type(value) is bool:
            literals = {_normal(quote).strip("。!?！") for quote in quotes}
            expected, opposite = ({"はい", "ある", "あります", "yes"}, {"いいえ", "ない", "ありません", "no"})
            if not value:
                expected, opposite = opposite, expected
            supported = bool(literals & expected) and not literals & opposite
            reason = "肯定・否定を引用から一意に確認できません。"
        else:
            continue
        if supported:
            checked[key] = "quoted"
        else:
            changes[key] = None
            held[key] = reason
    if held:
        changes["field_evidence_issues"] = held
    if checked:
        changes["checked_field_sources"] = checked
    return changes


def _body_evidence_issues(proposal, messages):
    if staff_edited_field(proposal, "summary"):
        return []
    evidence = supported_evidence(proposal.get("evidence", []), messages)
    if proposal.get("extraction_context_version") in BATCH_VERSIONS:
        if issue := contextual_evidence_issue(proposal, messages, evidence):
            return [issue]
    quotes = [entry["quote"] for entry in evidence]
    cited_contexts = _source_contexts(evidence, messages)
    later_retractions = _source_retractions(evidence, messages)
    contexts = cited_contexts + later_retractions
    summary = [proposal.get("summary", "")]
    source_counts = _exact_measures(quotes, contexts)
    if _exact_measures(summary) - source_counts:
        return ["意見の要約に引用で確認できない数量・単位、または確定していない数量があります"]
    _, _, retracted = _measure_mentions(contexts)
    supported_approximations = (_approximate_measures(quotes) | source_counts) - retracted
    if _approximate_measures(summary) - supported_approximations:
        return ["意見の要約に引用で確認できない概数・単位があります"]
    if _dates(summary) - (_dates(quotes) - _dates(contexts, retracted=True)):
        return ["意見の要約に引用から確認できない日付があります"]
    body = _normal(summary[0])
    places = {_normal(proposal.get("location")), _normal((proposal.get("ai_proposal") or {}).get("location"))}
    places.update(match.group() for match in _NAMED_PLACE.finditer(body))
    staff_place = _normal(proposal.get("location")) if staff_edited_field(proposal, "location") else ""
    for place in sorted(place for place in places if place and place != staff_place and not describes_time(place)):
        asserted = any(not _RETRACTED.match(body[match.end():]) for match in _place_mentions(place, body))
        if asserted and not _explicitly_mentioned(place, quotes, cited_contexts, retractions=later_retractions):
            return ["意見の要約に引用から確認できない場所があります"]
    if not staff_edited_field(proposal, "kind") and not staff_edited_field(proposal, "sentiment"):
        question_only = is_information_request({"kind": "inquiry", "sentiment": "neutral", "evidence": evidence})
        # Check plain information questions. Polite rhetorical questions and
        # contextual opinions require human interpretation.
        if question_only and all(re.search(r"どこ|何時|何階|いつ|いくら|何円|ありますか", text) for text in quotes):
            if proposal.get("kind") in ("appreciation", "problem") or proposal.get("sentiment") in ("positive", "negative"):
                return ["案内を求める質問だけが引用され、好評や困りごとの内容を確認できません"]
    return []


def classify_observation(proposal, schema, messages, legacy=False):
    """Return derived fields without changing the immutable model proposal.

    Substring and type checks establish traceability, not semantic truth. A
    contradictory or serious report can remain a report while being highlighted.
    Invalid attributes are isolated instead of blocking supported observations.
    """
    changes, inquiry_issue = {}, None
    if (proposal.get("extraction_context_version") == CONTEXTUAL_EXTRACTION_VERSION
            and proposal.get("human_review") not in ("verified", "legacy_recorded")
            and not any(staff_edited_field(proposal, key) for key in ("summary", "value", "kind", "sentiment"))
            and _supported(proposal.get("evidence", []), messages)):
        changes, inquiry_issue = specific_inquiry(proposal, messages, proposal["evidence"])
        if "value" in changes and not any(field["id"] == proposal["item_id"] and field["type"] == "string" for field in schema["fields"]):
            changes.pop("value")
        proposal = {**proposal, **changes}
    base = {**proposal, "confirmation_points": []}
    problems = validate_candidate(base, schema, messages) + _body_evidence_issues(base, messages)
    if inquiry_issue:
        problems.append(inquiry_issue)
    reasons = []
    points = []
    invalid_points = deepcopy(proposal.get("quarantined_confirmation_points") or [])
    for point in proposal.get("confirmation_points", []):
        if not _supported(point.get("evidence", []), messages):
            invalid_points.append(deepcopy(point))
            continue
        points.append(deepcopy(point))
        if point.get("kind") == "contradiction" and point.get("resolution", "open") == "open":
            reasons.append({"code": "contradiction", "message": "未解決の言い分・解釈の分岐があります。申告として扱い、必要なら原文を確認してください。"})

    attributes = []
    quarantined = deepcopy(proposal.get("quarantined_attributes") or [])
    for attribute in proposal.get("attributes", []):
        issues = []
        submitted = attribute.get("evidence", [])
        verified = supported_evidence(submitted, messages)
        if not submitted or len(verified) != len(submitted):
            issues.append("属性の引用が同じ会話の利用者発言に一致しません")
        raw = str(attribute.get("raw_text", ""))
        if not raw.strip() or not any(raw in str(e.get("quote", "")) for e in attribute.get("evidence", [])):
            issues.append("属性の元表現が引用内にありません")
        value = attribute.get("value")
        if isinstance(value, str) and _normal(value) not in _normal(raw):
            # Keep attribute normalization conservative. An explicit 9時 may
            # support 09:00, but cannot support an invented calendar date.
            clock = re.fullmatch(r"(\d{1,2}):(\d{2})", value)
            source_clock = re.search(r"(\d{1,2})時(?:(\d{1,2})分)?", unicodedata.normalize("NFKC", raw))
            same_clock = (clock and source_clock and int(clock[1]) == int(source_clock[1])
                          and int(clock[2]) == int(source_clock[2] or 0))
            if not same_clock:
                issues.append("属性の文字列値に元表現で支持できない補完・正規化があります")
        if isinstance(value, str) and attribute.get("name") in ("location", "place", "target", "object", "subject"):
            if not _explicitly_mentioned(value, [e["quote"] for e in verified], _source_contexts(verified, messages),
                                         retractions=_source_retractions(verified, messages)):
                issues.append("場所・対象を特定できないか、元の発言に言い直しがあります")
            if attribute.get("name") in ("location", "place") and describes_time(value):
                issues.append("場所の属性に時点が記載されています")
        if type(value) in (int, float):
            number = Decimal(str(value))
            unit = unicodedata.normalize("NFKC", attribute.get("unit") or "").strip()
            _, uncertain, retracted = _measure_mentions(_source_contexts(verified, messages) + _source_retractions(verified, messages))
            if Decimal(str(value)) not in _numbers_in(raw, attribute.get("unit")):
                issues.append("属性の数値・単位が元表現と一致しません")
            if _BOUNDED.search(raw):
                issues.append("数量の範囲や上限・下限は一つの数値として扱いません")
            if any(mention == number and (not unit or counter == unit) for mention, counter in retracted):
                issues.append("元の発言に数量の撤回・言い直しがあります")
            if (not attribute.get("approximate") and
                    any(mention == number and (not unit or counter == unit) for mention, counter in uncertain)):
                issues.append("引用の前後にある数量の不確かさが保持されていません")
        if _APPROXIMATE.search(raw) and not attribute.get("approximate"):
            issues.append("元表現の概数・時刻の不確かさが保持されていません")
        if issues:
            quarantined.append({**deepcopy(attribute), "validation_issues": issues})
        else:
            attributes.append(deepcopy(attribute))

    # Highlight the content of the submitted report, never infer the visitor's
    # personality or assert that an accident has been verified on site.
    quotes = " ".join(e.get("quote", "") for e in proposal.get("evidence", []))
    serious = re.search(r"事故|けが|怪我|転落|転倒|火災|救急|死亡|倒壊|暴力|ハラスメント|危険", quotes)
    if serious and not re.search(r"危険(?:では|は)?(?:な|無)い|事故(?:は|が)?(?:な|無)かった", quotes):
        reasons.append({"code": "critical_report", "message": "安全・重大性に関係する可能性がある申告です。現地の事実確認済みとは扱いません。"})
    if problems:
        reasons.insert(0, {"code": "unsupported_claim", "message": "形式または引用の検査を通過していないため、この声は通常集計から保留しています。"})
    if quarantined or invalid_points:
        reasons.append({"code": "quarantined_detail", "message": "根拠の検査を通らない属性・確認事項を分離しました。支持された声だけを表示しています。"})

    status = proposal.get("status", "pending")
    aggregation = "excluded" if status == "rejected" else "held" if problems or status == "on_hold" else "partial" if quarantined or invalid_points else "included"
    human = proposal.get("human_review")
    if not human:
        human = "excluded" if status == "rejected" else "legacy_recorded" if legacy and status in ("confirmed", "on_hold") else "unreviewed"
    kind = proposal.get("kind") or ("appreciation" if proposal.get("sentiment") == "positive" else "request" if re.search(r"希望|ほしい|欲しい|要望", proposal.get("summary", "")) else "problem" if proposal.get("sentiment") == "negative" else "context")
    if is_social({**proposal, "kind": kind}) and not problems:
        aggregation = "excluded"
    return {
        **changes,
        "processing_status": "organized", "aggregation_status": aggregation, "human_review": human,
        "review_reasons": list({reason["code"]: reason for reason in reasons}.values()),
        "needs_confirmation": bool(reasons), "validation_issues": problems,
        "attributes": attributes, "quarantined_attributes": quarantined, "confirmation_points": points,
        "quarantined_confirmation_points": invalid_points, "kind": kind,
        "information_type": information_type({**proposal, "kind": kind}),
        "information_type_basis": "抽出された情報種別と、送信済みの逐語根拠に対する保守的な区別。現地の事実認定ではありません。",
        "aggregation_exclusion_reason": "social_only" if is_social({**proposal, "kind": kind}) else None,
        "source_message_ids": list(dict.fromkeys(e.get("message_id") for e in proposal.get("evidence", []) if e.get("message_id"))),
        "uncertainty": deepcopy(proposal.get("uncertainty", [])),
        "eligibility_basis": "型・項目・引用の機械検査。解釈の正しさや現地の事実を保証せず、職員承認を意味しない。",
    }


def eligible(candidate):
    """Legacy confirmed remains usable without inventing who reviewed it."""
    if candidate.get("status") in ("on_hold", "rejected") or is_social(candidate):
        return False
    state = candidate.get("aggregation_status")
    return state in ("included", "partial") if state is not None else candidate.get("status") == "confirmed" and not candidate.get("validation_issues")


def deduplicate_observations(proposals, *, keep_originals=False):
    """Collapse exact normalized repetitions within one extraction only.

    No fuzzy semantic merging or merging of different visitors is performed.
    Evidence, attributes and uncertainty of exact repeated records are retained.
    """
    result, by_key = [], {}
    for proposal in proposals:
        key = (information_type(proposal),
               *(_normal(proposal.get(k)) for k in ("item_id", "category", "summary", "location", "sentiment")))
        if keep_originals:
            value = proposal.get("value")
            key += (type(value), _normal(value))
        if key not in by_key:
            item = deepcopy(proposal)
            if keep_originals:
                item["original_proposals"] = [deepcopy(proposal)]
            by_key[key] = item
            result.append(item)
            continue
        item = by_key[key]
        if keep_originals:
            item["original_proposals"].append(deepcopy(proposal))
        for field in ("evidence", "attributes", "confirmation_points", "uncertainty"):
            for entry in proposal.get(field, []):
                if entry not in item.setdefault(field, []):
                    item[field].append(deepcopy(entry))
    return result


def observation_view(candidate, schema=None, messages=None):
    """A compatibility view; never rewrites a legacy review/history document."""
    view = deepcopy(candidate)
    if schema is not None and messages is not None and schema.get("categories") and all("type" in field for field in schema.get("fields", [])):
        if candidate.get("aggregation_status") is None:
            view.update(classify_observation(candidate, schema, messages, legacy=True))
        if candidate.get("ai_proposal") is not None or candidate.get("origin") == "llm":
            checks = classify_observation(view, schema, messages)
            details_changed = checks["attributes"] != (view.get("attributes") or [])
            if details_changed:
                view["attributes"] = checks["attributes"]
                view["quarantined_attributes"] = checks["quarantined_attributes"]
                if view["aggregation_status"] == "included":
                    view["aggregation_status"] = "partial"
                previous_reasons = view.get("review_reasons", [])
                known_codes = {reason["code"] for reason in previous_reasons}
                view["review_reasons"] = [*previous_reasons,
                    *(reason for reason in checks["review_reasons"] if reason["code"] not in known_codes)]
            field_changes = _checked_fields(view, messages)
            issues = checks["validation_issues"]
            if issues:
                view["validation_issues"] = list(dict.fromkeys([*view.get("validation_issues", []), *issues]))
                if view["aggregation_status"] in ("included", "partial"):
                    view["aggregation_status"] = "held"
                    view["review_reasons"] = [{"code": "unsupported_claim", "message": issues[0]},
                                               *view.get("review_reasons", [])]
            view.update(field_changes)
            if field_changes.get("field_evidence_issues"):
                if view["aggregation_status"] == "included":
                    view["aggregation_status"] = "partial"
                view["review_reasons"] = [*view.get("review_reasons", []),
                    {"code": "field_evidence_missing", "message": "引用で確認できない場所・値を分離しました。"}]
            if issues or details_changed or field_changes.get("field_evidence_issues"):
                view["needs_confirmation"] = True
        return view
    if candidate.get("aggregation_status") is not None:
        return view
    return {**view, "aggregation_status": "included" if eligible(candidate) else "held" if candidate.get("status") != "rejected" else "excluded",
            "human_review": "legacy_recorded" if candidate.get("status") == "confirmed" else "unreviewed", "review_reasons": [], "attributes": []}
