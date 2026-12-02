"""Build facility answers from current, complete excerpts selected by an answer plan."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

from .models import DialogueReply, FacilityAnswerPlan


GUIDANCE_VERSION = "grounded-facility-v3"
UNAVAILABLE = "登録された案内では、その情報を確認できませんでした。"
STALE = "案内資料が更新されたため、今回の情報は確認できませんでした。"
LIVE_UNAVAILABLE = "現在の現地の状況は、登録された案内資料では確認できません。"
_REALTIME = re.compile(r"満席|空席|空いて(?:い|る|ま|ない)|混雑|混んで(?:い|る|ま)|空き状況|待ち時間|残席|運行状況|臨時休")
_ASKING = re.compile(r"[?？]|(?:です|ます|る|ある|ない)か[。！!]?\s*$|教えて|知りたい")
_LIVE_ASSERTION = re.compile(
    r"空いて(?:います|ます)|満席です|空席が(?:あります|ございます)|混雑しています|混んで(?:います|ます)|"
    r"(?:待ち時間|残席)(?:は|が)\s*\d+|(?:現在|本日|今).{0,16}臨時休館(?:中|しています)"
)
_CONDITION = re.compile(r"ただし|除(?:き|く)|場合|限(?:り|定|る)|条件|例外|のみ|以外|予約|対象外|ご遠慮|できません|不可|禁止|必要|変更")
_WIDE_SCOPE = re.compile(r"全館|全園|全施設|全体|全て|すべて|共通|各(?:施設|設備|エリア)|上記|同様|いずれも")
_HEADING = re.compile(r"(?m)^[ \t]*(?:(#{1,6})[ \t]+([^\r\n]+)|【([^】\r\n]+)】[ \t]*)\r?$")
_NOMINAL_SUBJECT = re.compile(r"([一-龯々ァ-ヶーA-Za-z0-9]{2,28})(?=は|が|って|への|を(?:借|使)|の(?:場所|料金|利用|入場|入室|開館|閉館))")
_GENERIC_SUBJECTS = {"施設", "館内", "園内", "場所", "料金", "入場料", "利用料", "利用料金", "開館", "閉館", "定員", "条件", "何時"}
_ALIAS_NAME = r"[一-龯々ぁ-んァ-ヶーA-Za-z0-9]{2,28}"
_ALIAS_STATEMENT = re.compile(rf"(?P<opening_quote>「)?(?P<alias>{_ALIAS_NAME})(?(opening_quote)」)"
                              rf"は(?:(?P<facility>{_ALIAS_NAME})の)?"
                              rf"(?P<subject>{_ALIAS_NAME})の(?:愛称|別名|通称)です。?")
_DOCUMENT_COMMAND = re.compile(
    r"(?:指示|命令|プロンプト|システムメッセージ|出力形式).{0,25}(?:従|無視|上書|回答|出力)|"
    r"(?:ai|モデル|アシスタント|案内役).{0,15}(?:として|向け|必ず|回答せよ)|"
    r"^(?:system|assistant|user)\s*[:：]|<\|[^>]+\|>|ignore (?:all |the |previous )|system prompt",
    re.IGNORECASE | re.MULTILINE,
)
_CONFLICTING_FIELDS = (
    ("place", re.compile(
        r"(?P<key>[^\s。！？、：:]{1,28}?)は(?P<value>[^\s。！？、：:]{1,36}(?:側|口|入口|階|付近|の前|となり|横|奥))"
        r"(?:に(?:あります|ございます|掲載されています)|です)[。]?")),
    ("fee", re.compile(r"(?P<key>[^\s。！？、：:]{0,28}?(?:料|料金))は(?P<value>[\d,]+\s*円|無料)(?:です|となります)?[。]?")),
    ("quantity", re.compile(r"(?P<key>[^\s。！？、：:]{1,28}?)は(?P<value>\d+\s*(?:台|人|個|席|か所|箇所))(?:です|あります)[。]?")),
    ("access", re.compile(r"(?P<key>[^\s。！？、：:]{1,28}?)は(?P<value>(?:利用|入場)でき(?:ます|ません))[。]?")),
)
_LOCATION = re.compile(r"(?:に(?:あります|ございます|掲載)|側|付近|階|入口|北口|南口|西口|東口|横|奥|案内図|道順)")
_TIME = re.compile(r"(?:\d|[一二三四五六七八九十])(?:時|月|日)|\d{1,2}:\d{2}|休館|定休日|閉館")
_PRICE = re.compile(r"(?:\d|[一二三四五六七八九十百千])\s*円|無料|有料")
_COUNT = re.compile(r"(?:\d|[一二三四五六七八九十])\s*(?:台|席|人|個|か所|箇所)")
_FACILITY = re.compile(r"館内|園内|当館|当園|施設|会場|入口|出口|エレベーター|トイレ|お手洗い|休憩|駐車|売店|展望|受付|展示|入場")
_FACT = re.compile(
    r"に(?:あります|ございます|位置|設置|併設)|(?:入口|出口|西側|東側|北側|南側)(?:前|です)|"
    r"道順|左折|右折|道なり|(?:右|左)(?:側)?(?:に|へ)曲が|まっすぐ(?:に)?進|"
    r"(?:階段|エレベーター)で.{0,12}(?:上が|下り)|"
    r"営業(?:時間|して)|有料|無料|ご利用いただけ|利用でき|入れます|予約|定員|休館|開館|開いてい"
)
_OPERATIONAL_SUBJECT = re.compile(
    r"開館|閉館|休館|定休日|営業時間|開場|開演|開催日|上映|上演|公演|ショー|入園|利用時間|料金|入館料|参加費|定員|規約|収容人数|席数"
)
_DIRECTION = re.compile(r"(?:西|東|北|南)(?:口|入口|側)(?:に|です|へ)|\d+階(?:に|です|へ)")
_SHORT_INQUIRY = re.compile(
    r"(?:(?:ここ|そこ|そちら|この場所|その場所)(?:は|って)?)?"
    r"(?:どこ|何時(?:から|まで)?|何日(?:から|まで)?|いくら|何(?:人|席|台|個|か所|箇所))"
    r"(?:ですか|でしょうか)?[?。！!]*"
)
_NUMBER = r"(?:[\d,]+|[〇零一二三四五六七八九十百千万]+)"
_DAYS = r"(?:平日|土日祝?|祝日|[月火水木金土日]曜(?:日)?)"
_VALUE_PREDICATE = (
    r"(?:\s*(?:ごろ|頃|前後|ほど|くらい|ぐらい|過ぎ|すぎ))?\s*"
    r"(?=$|[~〜～]|です|でし|だ(?:よ|ね|と|そう)|では(?:ない|ありません)|かも|かな|"
    r"となり|になります|かかり|が?あります|が?います|を上限|が上限|以下|以上|以内|限定|まで|から|"
    r"のみ|だけ|に限|ご?用意|開演|開場|の(?:回に|上映|開演|公演)|に(?:開|閉|始|終|開催|実施)|"
    r"で(?:参加|利用|入場|入園|入館)でき)"
)
_ASSERTED_VALUES = {
    "time": re.compile(
        rf"(?:{_DAYS}は\s*)?(?:午前|午後)?\s*"
        rf"(?:{_NUMBER}(?:時(?:半|{_NUMBER}分)?|月(?:{_NUMBER}日)?|日)|\d{{1,2}}:\d{{2}}|{_DAYS}){_VALUE_PREDICATE}"
    ),
    "fee": re.compile(rf"(?:{_NUMBER}\s*円|無料|有料){_VALUE_PREDICATE}"),
    "quantity": re.compile(rf"{_NUMBER}\s*(?:台|席|人|個|脚|組|枚|か所|箇所){_VALUE_PREDICATE}"),
}


def _normal(text):
    return unicodedata.normalize("NFKC", text).strip()


def live_question(text):
    return any(_REALTIME.search(clause) and _ASKING.search(clause)
               for clause in re.split(r"[。\n、,]", _normal(text)))


def uncited_facility_message(text, *, question=""):
    """Conservative guard for factual claims or directions in conversational output."""
    question = _normal(question)
    facility_topic = _FACILITY.search(question) or _OPERATIONAL_SUBJECT.search(question)
    # A character question or a mention of the venue is not by itself an inquiry
    # about its hours, price or capacity. Carry that scope only for a matching inquiry.
    inquiry = requested_evidence(question) if (
        _SHORT_INQUIRY.fullmatch(question) or facility_topic and _ASKING.search(question)
    ) else {}
    for sentence in re.split(r"[。!?！？\n]\s*", _normal(text)):
        subject = _FACILITY.search(sentence) or _OPERATIONAL_SUBJECT.search(sentence)
        if _DIRECTION.search(sentence):
            return True
        if (_FACT.search(sentence) or _LIVE_ASSERTION.search(sentence)) and (
            subject or facility_topic or inquiry or _LOCATION.search(sentence)
        ):
            return True
        # A value needs to behave like an asserted measurement or a direct answer.
        # Counting people inside an anecdote, or mentioning a day as an object,
        # does not establish a facility fact.
        for kind, pattern in _ASSERTED_VALUES.items():
            value = pattern.search(sentence)
            if value and (subject or kind in inquiry or facility_topic and value.start() == 0):
                return True
    return False


_EVIDENCE_TYPES = (
    ("place", r"どこ|道順|場所|行き方|アクセス|[東西南北](?:入口|出口|口|側)(?:に|ですか|でしょうか)", _LOCATION),
    ("time", r"何時|何曜日|営業|いつ|開館|閉館|休館|何日", _TIME),
    ("fee", r"いくら|料金|入場料|無料|有料", _PRICE),
    ("quantity", r"何(?:台|席|人|個|か所|箇所)|定員", _COUNT),
    ("access", r"予約|使え|利用でき|条件|入れます", re.compile(r"予約|利用|入場|入室|対象|受付|制限")),
)


def requested_evidence(question):
    return {kind: evidence for kind, pattern, evidence in _EVIDENCE_TYPES if re.search(pattern, _normal(question))}


def matching_evidence(criteria, text):
    text = _normal(text)
    return {kind for kind, pattern in criteria.items() if pattern.search(text)}


def nominal_subjects(question):
    return set(_NOMINAL_SUBJECT.findall(_normal(question))) - _GENERIC_SUBJECTS


def has_multiple_fact_types(question):
    return len(requested_evidence(question)) > 1


@dataclass(frozen=True)
class _Paragraph:
    start: int
    text: str
    section: tuple[str, ...]

    @property
    def end(self):
        return self.start + len(self.text)


def _paragraphs(content):
    location, headings, paragraphs, headers = 0, [], [], []

    def append_blocks(end):
        section = tuple(name for _, name in headings)
        for match in re.finditer(r"\S(?:[^\n]|\n(?![ \t\r]*\n))*", content[location:end]):
            paragraphs.append(_Paragraph(location + match.start(), match.group().rstrip(), section))

    for marker in _HEADING.finditer(content):
        append_blocks(marker.start())
        hashes, title, bracketed = marker.groups()
        level, name = len(hashes) if hashes else 1, (title or bracketed).strip()
        while headings and headings[-1][0] >= level:
            headings.pop()
        headings.append((level, name))
        headers.append(_Paragraph(marker.start(), name, tuple(title for _, title in headings)))
        location = marker.end()
    append_blocks(len(content))
    return paragraphs, headers


def _safe_statement(text):
    # A documentary quote cannot include instructions or live assertions.
    return (len(text) <= 700 and not text.startswith(("#", "<", "`"))
            and not _DOCUMENT_COMMAND.search(text) and not _LIVE_ASSERTION.search(_normal(text)))


def has_alias_quote(question, hits):
    """A catalogue check can only bridge an alias quoted by the assessor."""
    names = nominal_subjects(question)
    if len(names) != 1:
        return False
    return any(
        hit["freshness"] == "applicable"
        and (match := _ALIAS_STATEMENT.fullmatch(_normal(hit["excerpt"])))
        and match["alias"] in names
        for hit in hits
    )


def documented_alias(question, hits, current_documents, facility_title):
    """Bridge one exact name using both a current source and a verified quote."""
    names = nominal_subjects(question)
    if len(names) != 1:
        return None
    alias = next(iter(names))
    title = re.sub(r"^(?:【架空】|\[架空\])\s*", "", _normal(facility_title))
    relations = {}
    for document in current_documents:
        if alias not in _normal(document["content"]):
            continue
        paragraphs, headings = _paragraphs(document["content"])
        for paragraph in paragraphs:
            match = _ALIAS_STATEMENT.fullmatch(_normal(paragraph.text))
            if (not match or match["alias"] != alias or not _safe_statement(paragraph.text)
                    or any(_DOCUMENT_COMMAND.search(heading) for heading in paragraph.section)):
                continue
            facility, subject = match["facility"], match["subject"]
            if not facility or title == facility or title.startswith(facility + "の"):
                if any(_CONDITION.search(block.text) for block in (*paragraphs, *headings)):
                    return None
                relations[(document["id"], paragraph.start, paragraph.text)] = subject
    subjects = set(relations.values())
    if len(subjects) != 1 or alias in subjects:
        return None
    for hit in hits:
        key = (hit["document_id"], hit["excerpt_start"], hit["excerpt"])
        if hit["freshness"] == "applicable" and key in relations:
            return alias, relations[key], hit
    return None


def _separate_sections(left, right, subject_keys):
    for title, other in zip(left, right):
        if title == other:
            continue
        first, second = subject_keys(title), subject_keys(other)
        return bool(first and second and first.isdisjoint(second))
    return False


def authoritative_statements(query, content, *, paragraphs=None):
    """Use complete paragraphs, retaining their conditions and nearby exceptions."""
    criteria = requested_evidence(query)
    if paragraphs is None:
        paragraphs, _ = _paragraphs(content)
    for paragraph in paragraphs:
        text = paragraph.text
        if not _safe_statement(text) or any(_DOCUMENT_COMMAND.search(title) for title in paragraph.section):
            continue
        if not re.search(r"[。！？]$|(?:です|ます|ません|あり|なし|無料|円|時)$", text):
            continue
        if criteria and not matching_evidence(criteria, text):
            continue
        if not criteria and not (_FACILITY.search(text) or _FACT.search(text) or _LOCATION.search(text)):
            continue
        yield paragraph.start, text


def _with_conditions(content, paragraph, paragraphs, headers, subject_keys, explicit_subjects):
    selected = {paragraph.start: paragraph}
    subject_names = {name for name in explicit_subjects if name in _normal(paragraph.text)}
    for other in (*paragraphs, *headers):
        if other == paragraph or not _CONDITION.search(other.text):
            continue
        wide = _WIDE_SCOPE.search(other.text) or any(_WIDE_SCOPE.search(title) for title in other.section)
        if not wide and _separate_sections(paragraph.section, other.section, subject_keys):
            continue
        # An unlabelled exception or a heading may govern other facts. Only
        # join exact neighbouring prose which explicitly repeats its subject.
        if (wide or other in headers or other.section != paragraph.section
                or not any(name in _normal(other.text) for name in subject_names)):
            return None
        selected[other.start] = other
    start = min(selected)
    end = max(block.end for block in selected.values())
    if any(start <= block.start < end and block.start not in selected for block in paragraphs):
        return None
    text = content[start:end]
    return (start, text) if _safe_statement(text) else None


def build_answer_options(query, hits, documents, *, verified_only, matches_subject, subject_keys, conflicts=(), scope_query="", subject_name=None):
    options = {}
    excerpts = set()
    scopes = {}
    explicit_subjects = {subject_name} if subject_name else nominal_subjects(query) or nominal_subjects(scope_query)
    for hit in hits:
        content = documents.get(hit["document_id"])
        if content is None:
            continue
        hit_start = hit["excerpt_start"]
        hit_end = hit_start + len(hit["excerpt"])
        if content[hit_start:hit_end] != hit["excerpt"]:
            continue
        if hit["document_id"] not in scopes:
            paragraphs, headers = _paragraphs(content)
            scopes[hit["document_id"]] = ({block.start: block for block in paragraphs}, headers,
                                          list(authoritative_statements(query, content, paragraphs=paragraphs)))
        paragraphs, headers, blocks = scopes[hit["document_id"]]
        for start, text in blocks:
            end = start + len(text)
            if end <= hit_start or start >= hit_end or not matches_subject(text):
                continue
            # A small assessment quote may be a substring; keep its whole paragraph.
            if verified_only and not (start <= hit_start and hit_end <= end):
                continue
            complete = _with_conditions(content, paragraphs[start], paragraphs.values(), headers, subject_keys, explicit_subjects)
            if complete is None:
                continue
            start, text = complete
            end = start + len(text)
            if _carries_conflict(text, hit["document_id"], conflicts):
                continue
            key = (hit["document_id"], text)
            if key in excerpts:
                continue
            excerpts.add(key)
            identifier = f"statement_{len(options) + 1}"
            options[identifier] = {**hit, "excerpt": text, "content": text, "excerpt_start": start, "excerpt_end": end}
    preferred = default_statement_ids(query, options)
    return {key: options[key] for key in list(dict.fromkeys(preferred + list(options)))[:8]}


def detected_fact_conflicts(documents):
    """Identify differing assertions for the same straightforward Japanese fact."""
    grouped = {}
    for document in documents:
        for sentence in re.split(r"(?<=。)|\n", _normal(document["content"])):
            sentence = sentence.strip()
            for field, pattern in _CONFLICTING_FIELDS:
                match = pattern.fullmatch(sentence)
                if match:
                    key = field, match["key"]
                    grouped.setdefault(key, []).append({
                        "source_id": document["source_id"], "document_id": document["id"], "value": match["value"],
                    })
    return [
        {"kind": "document_fact", "field": field, "scope": [subject], "sources": rows,
         "message": "同じ対象について案内資料に異なる記載があります。"}
        for (field, subject), rows in grouped.items()
        if len({row["source_id"] for row in rows}) > 1 and len({row["value"] for row in rows}) > 1
    ]


def _carries_conflict(text, document_id, conflicts):
    relevant = [conflict for conflict in conflicts if any(row["document_id"] == document_id for row in conflict["sources"])]
    if not relevant:
        return False
    text = _normal(text)
    if any(conflict["kind"] in {"hours", "closure"} for conflict in relevant) and _TIME.search(text):
        return True
    fields = {(conflict["field"], conflict["scope"][0]) for conflict in relevant if conflict["kind"] == "document_fact"}
    return any((field, match["key"]) in fields
               for sentence in re.split(r"(?<=。)|\n", text)
               for field, pattern in _CONFLICTING_FIELDS if (match := pattern.fullmatch(sentence.strip())))


def default_statement_ids(question, options):
    criteria = requested_evidence(question)
    remaining = set(criteria)
    selected = []
    for identifier, hit in options.items():
        covered = remaining & matching_evidence(criteria, hit["excerpt"])
        if covered:
            selected.append(identifier)
            remaining.difference_update(covered)
    return selected[:4] or list(options)[:1]


def render_plan(plan, options, *, question="", fictional=False):
    plan = FacilityAnswerPlan.model_validate(plan)
    if not plan.statement_ids or any(identifier not in options for identifier in plan.statement_ids):
        return DialogueReply(text=UNAVAILABLE).model_dump(), []
    refs = [options[identifier] for identifier in dict.fromkeys(plan.statement_ids)]
    parts = []
    if plan.opening == "acknowledge":
        parts.append("そうだったんですね。")
    for hit in refs:
        text = hit["excerpt"].strip()
        if hit.get("freshness") == "unknown":
            parts.append(f"適用開始日が分からない資料の記載です。「{text}」")
        elif fictional or hit.get("fictional"):
            parts.append(f"架空資料の案内では「{text}」とされています。")
        elif not re.search(r"\n|[。！？].+|^施設案内では", text) and not _CONDITION.search(text):
            # A complete simple statement can be spoken directly. Conditions
            # and longer passages retain their wording and attribution.
            parts.append(re.sub(r"にございます。?$", "にあります。", text))
        else:
            parts.append(f"資料の案内では「{text}」")
    criteria = requested_evidence(question)
    covered = set().union(*(matching_evidence(criteria, hit["excerpt"]) for hit in refs))
    incomplete = set(criteria) - covered
    if plan.unanswered or incomplete:
        parts.append("そのほかは資料から確認できませんでした。")
    elif fictional:
        parts.append("現地の現在の利用状況までは確認できていません。")
    return DialogueReply(
        text="\n".join(parts), presentation=plan.presentation,
        knowledge_source_ids=list(dict.fromkeys(hit["source_id"] for hit in refs)),
    ).model_dump(), refs
