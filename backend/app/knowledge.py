"""Managed facility documents, explicit validity, and bounded local retrieval.

No URL is fetched, no model is invoked, and visitor observations are never
rewritten from a facility document. The FTS table is a rebuildable projection.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator

from .dialogue_policy import stop_signal
from .grounded_guidance import (authoritative_statements, build_answer_options, detected_fact_conflicts, documented_alias,
                                has_alias_quote, has_multiple_fact_types, matching_evidence, nominal_subjects,
                                requested_evidence)
from .models import StrictModel
from .retrieval import INDEX_VERSION as HYBRID_INDEX_VERSION, passages_for
from .service import ServiceError, identifier, now
from .telemetry import span

JST = timezone(timedelta(hours=9))
SourceType = Literal["manual", "official_document", "fictional"]
KnowledgeStatus = Literal["draft", "active", "retired"]
INDEX_VERSION = "managed-local-search-v2"
EXTERNAL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$"
SEARCH_CONCEPTS = (
    ("rest", r"休憩|休め|休む|ベンチ|座れ|座る|休息|長椅子|腰を(?:下ろ|おろ)", ["休憩", "ベンチ", "休め", "長椅子"]),
    ("hours", r"何時|営業時間|閉館|開館|開いて|入れます|利用時間|入室時間", ["営業時間", "閉館", "開館", "最終入場", "利用時間", "入室時間"]),
    ("closure", r"休館|休み|定休日", ["休館", "定休日"]),
    ("fees", r"料金|入場料|いくら|有料|無料", ["料金", "入場料", "無料", "有料"]),
    ("quantity", r"何(?:台|人|席|個|か所|箇所)|定員|収容人数", ["定員", "台", "席", "人数"]),
    ("conditions", r"予約|利用条件|対象年齢", ["予約", "条件", "対象"]),
    ("toilet", r"トイレ|お手洗い", ["トイレ", "お手洗い"]),
    ("parking", r"駐車|車を停|パーキング", ["駐車", "パーキング"]),
    ("event", r"イベント|開催|催し", ["イベント", "開催"]),
    ("viewpoint", r"展望台|展望エリア", ["展望台", "展望エリア"]),
    ("elevator", r"エレベーター|昇降機", ["エレベーター", "昇降機"]),
    ("directions", r"行き方|道順|アクセス|案内|入口", ["道順", "案内", "入口", "アクセス"]),
)
SUBJECTS = {"rest", "toilet", "parking", "event", "viewpoint", "elevator"}


def _day(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("適用日はYYYY-MM-DD形式で指定してください")
    return date.fromisoformat(value).isoformat()


def _timestamp(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("資料の更新日は文字列で指定してください")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value).isoformat()
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("更新日時には時差を含めてください")
    return parsed.isoformat()


def _source_url(value):
    if value is None or value == "":
        return None
    try:
        parsed = urlsplit(value)
        parsed.port
    except (ValueError, TypeError):
        raise ValueError("出典URLの形式を確認してください") from None
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
            or any(ord(character) < 32 for character in value)):
        raise ValueError("出典URLは認証情報を含まないHTTP/HTTPSにしてください")
    return value


class KnowledgeCreate(StrictModel):
    facility_id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=20000)
    source_type: SourceType = "manual"
    source_url: str | None = Field(default=None, max_length=2000)
    source_updated_at: str | None = Field(default=None, max_length=50)
    effective_from: str | None = None
    effective_to: str | None = None
    status: KnowledgeStatus = "draft"
    fictional: bool = False
    external_id: str | None = Field(default=None, pattern=EXTERNAL_ID_PATTERN)

    _dates = field_validator("effective_from", "effective_to", mode="before")(_day)
    _updated = field_validator("source_updated_at", mode="before")(_timestamp)
    _url = field_validator("source_url", mode="before")(_source_url)

    @model_validator(mode="after")
    def checked(self):
        self.title, self.content = self.title.strip(), self.content.strip()
        if not self.title or not self.content:
            raise ValueError("資料名と本文を入力してください")
        if self.effective_from and self.effective_to and self.effective_from > self.effective_to:
            raise ValueError("適用開始日は終了日以前にしてください")
        if self.source_type == "fictional":
            self.fictional = True
        return self


class KnowledgeUpdate(StrictModel):
    expected_revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    content: str | None = Field(default=None, min_length=1, max_length=20000)
    source_type: SourceType | None = None
    source_url: str | None = Field(default=None, max_length=2000)
    source_updated_at: str | None = Field(default=None, max_length=50)
    effective_from: str | None = None
    effective_to: str | None = None
    status: KnowledgeStatus | None = None
    fictional: bool | None = None
    external_id: str | None = Field(default=None, pattern=EXTERNAL_ID_PATTERN)

    _dates = field_validator("effective_from", "effective_to", mode="before")(_day)
    _updated = field_validator("source_updated_at", mode="before")(_timestamp)
    _url = field_validator("source_url", mode="before")(_source_url)

    @model_validator(mode="after")
    def nonnull_fields(self):
        for key in ("title", "content", "source_type", "status", "fictional"):
            if key in self.model_fields_set and getattr(self, key) is None:
                raise ValueError("資料名・本文・状態をnullにはできません")
        return self


class KnowledgeImportItem(StrictModel):
    external_id: str = Field(pattern=EXTERNAL_ID_PATTERN)
    source_id: str | None = Field(default=None, min_length=1, max_length=120)
    expected_revision: int | None = Field(default=None, ge=1)
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=20000)
    source_type: SourceType = "manual"
    source_url: str | None = Field(default=None, max_length=2000)
    source_updated_at: str | None = Field(default=None, max_length=50)
    effective_from: str | None = None
    effective_to: str | None = None
    status: KnowledgeStatus = "draft"
    fictional: bool = False


class KnowledgeImportPreview(StrictModel):
    facility_id: str = Field(min_length=1, max_length=120)
    # Validate individual documents inside preview so one bad entry can be
    # identified without committing the other entries or hiding their actions.
    items: list[dict] = Field(min_length=1, max_length=30)


class KnowledgeImportApply(KnowledgeImportPreview):
    preview_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    client_request_id: str = Field(min_length=1, max_length=120)


def freshness(document, as_of=None):
    day = as_of or datetime.now(JST).date().isoformat()
    if document["status"] != "active":
        return document["status"]
    if document.get("effective_from") and document["effective_from"] > day:
        return "future"
    if document.get("effective_to") and document["effective_to"] < day:
        return "expired"
    return "applicable" if document.get("effective_from") else "unknown"


def _normal(value):
    return unicodedata.normalize("NFKC", value).casefold()


def query_terms(query):
    text = _normal(query)
    terms = [term for _, pattern, values in SEARCH_CONCEPTS if re.search(pattern, text) for term in values]
    terms = sorted(nominal_subjects(text), key=lambda term: (-len(term), term)) + terms
    if not terms:
        terms = re.findall(r"[a-z0-9_-]{2,50}|[一-龯ァ-ヶー]{2,30}", text)
    elif not (_concepts(text) & SUBJECTS):
        terms += re.findall(r"[一-龯ァ-ヶー]{3,30}", text)
    return list(dict.fromkeys(terms))[:16]


def _concepts(text):
    return {name for name, pattern, _ in SEARCH_CONCEPTS if re.search(pattern, _normal(text))}


def _subject_keys(text):
    subjects = _concepts(text) & SUBJECTS
    normalized = _normal(text).strip()
    if not subjects and re.fullmatch(r"[一-龯々ァ-ヶーa-z0-9]{2,28}(?:室|広場|展示|ホール)", normalized):
        subjects.add(normalized)
    return subjects


def _question_match(question, query):
    named = nominal_subjects(question) or nominal_subjects(query)
    known = (_concepts(question) & SUBJECTS) or (_concepts(query) & SUBJECTS)

    def matches(text):
        found = _concepts(text) & SUBJECTS
        if known and found and known.isdisjoint(found):
            return False
        return not (known or named) or bool(known & found) or any(name in _normal(text) for name in named)

    return matches


def _guidance_hits(hits, question, query, limit):
    if not question:
        return hits[:limit]
    criteria = requested_evidence(question)
    matches = _question_match(question, query)
    pool = []
    for hit in hits[:limit * 8]:
        excerpts = [text for _, text in authoritative_statements(question, hit["excerpt"]) if matches(text)]
        coverage = set().union(*(matching_evidence(criteria, text) for text in excerpts))
        pool.append((hit, bool(excerpts), coverage))
    selected, covered, sources = [], set(), set()
    while pool and len(selected) < limit:
        best = min(range(len(pool)), key=lambda index: (
            -(len(pool[index][2] - covered)), not pool[index][1], pool[index][0]["freshness"] != "applicable",
            pool[index][0]["source_id"] in sources, index,
        ))
        hit, _, coverage = pool.pop(best)
        selected.append(hit)
        covered.update(coverage)
        sources.add(hit["source_id"])
    return selected


def _relevance(query, document, *, semantic=False):
    requested = _concepts(query)
    found = _concepts(document["title"] + "\n" + document["content"])
    subjects = requested & SUBJECTS
    # A shared generic word such as "入口" must not pull an unrelated equipment
    # document into a toilet/rest/parking answer. Time/fee queries also need the
    # requested fact, rather than merely a mention of the same facility.
    if subjects and not subjects & found and (not semantic or found & SUBJECTS):
        return False
    intents = requested & {"hours", "closure", "fees"}
    # Dense matching can recover paraphrases outside these explicit terms.
    # The evidence check still needs a passage that answers the actual question.
    return semantic or intents <= found


def _potential_conflicts(query, documents):
    """Detect narrow documentary discrepancies, never establish on-site facts.

    This intentionally does not interpret different bench locations as a
    contradiction: a facility can legitimately have several rest areas.
    """
    requested = _concepts(query)
    groups = {}
    for document in documents:
        text = _normal(document["title"] + "\n" + document["content"])
        scope = tuple(sorted((_concepts(text) & SUBJECTS & requested) or (_concepts(text) & SUBJECTS))) or ("facility",)
        values = {}
        if "hours" in requested:
            intervals = set()
            for match in re.finditer(r"(\d{1,2})(?:時(?:(\d{1,2})分)?|:(\d{2}))\s*(?:から|〜|~|-)\s*(\d{1,2})(?:時(?:(\d{1,2})分)?|:(\d{2}))", text):
                start_h, start_m, start_colon_m, end_h, end_m, end_colon_m = match.groups()
                intervals.add(f"{int(start_h):02d}:{int(start_m or start_colon_m or 0):02d}〜{int(end_h):02d}:{int(end_m or end_colon_m or 0):02d}")
            if len(intervals) == 1:
                opening, closing = next(iter(intervals)).split("〜")
                values["opening_time"], values["closing_time"] = opening, closing
            elif not intervals:
                for field, label in (("opening_time", "開館|開園|開場"), ("closing_time", "閉館|閉園|閉場")):
                    times = set()
                    for period, hour, minute in re.findall(
                        rf"(?:{label})(?:時刻|時間)?(?:は|[:：])?\s*(午前|午後)?\s*(\d{{1,2}})時(?:(\d{{1,2}})分)?"
                        r"(?=\s*(?:です|となります|[。\n]|$))", text,
                    ):
                        hours, minutes = int(hour), int(minute or 0)
                        if minutes < 60 and (0 <= hours < 24 if not period else 1 <= hours <= 12):
                            hours = hours if not period else hours % 12 + (12 if period == "午後" else 0)
                            times.add(f"{hours:02d}:{minutes:02d}")
                    if len(times) == 1:
                        values[field] = next(iter(times))
                if "closing_time" not in values and re.search(r"営業時間|閉館|利用時間", text):
                    closing_times = {f"{int(h):02d}:{int(m or 0):02d}" for h, m in re.findall(r"(\d{1,2})時(?:(\d{1,2})分)?\s*まで", text)}
                    if len(closing_times) == 1:
                        values["closing_time"] = next(iter(closing_times))
        if "closure" in requested and re.search(r"休館日|定休日", text):
            days = sorted(set(re.findall(r"[月火水木金土日]曜日", text)))
            if days:
                values["closure"] = "・".join(days)
        for kind, value in values.items():
            groups.setdefault((scope, kind), []).append({"source_id": document["source_id"], "document_id": document["id"], "value": value})
    conflicts = []
    for (scope, kind), entries in groups.items():
        if len({entry["value"] for entry in entries}) > 1 and len({entry["source_id"] for entry in entries}) > 1:
            conflicts.append({"kind": "hours" if kind in ("opening_time", "closing_time") else kind, "field": kind, "scope": list(scope), "sources": entries,
                              "message": "複数資料の記載に違いがあります。同じ対象・条件の案内か確認するまで、一つを正しい情報として選びません。"})
    return conflicts


def _explicit_question(value):
    return bool(re.search(r"[?？]\s*$|(?:です|ます|でしょう|ある|いる|できる|行ける)か[。!！]?\s*$|教えて|案内して|知りたい", value))


def hearing_only_reason(text):
    signal = stop_signal(text)
    if signal == "close":
        return "辞退・終了の意思を尊重し、案内検索を追加しません"
    if signal == "accept_boundary":
        return "不明・回答辞退の申告を受け止めます"
    return None


def route_knowledge(text, previous_text=None):
    """Classify a turn using deterministic rules."""
    if reason := hearing_only_reason(text):
        return {"route": "hearing", "query": text, "keywords": [], "reason": reason}
    value = _normal(text.strip())
    explicit_question = _explicit_question(value)
    deictic = bool(re.search(r"そこ|そちら|それ|ほか|他に|その場所|あそこ", value))
    brief_followup = bool(re.fullmatch(r"(?:では|じゃあ)?(?:ほか|他)(?:に|には|にも)?[?？。\s]*", value))
    factual = bool(re.search(
        r"どこ|どちら|何時|何日|何曜日|いくら|休館日|定休日|営業時間|利用時間|料金|入場料|有料|無料|"
        r"何(?:台|人|席|個|か所|箇所)|定員|予約|利用条件|対象年齢|"
        r"行き方|道順|ありますか|あるの|あるんですか|ある[?？]|使えますか|利用方法", value,
    ))
    past_feedback = bool(re.search(r"困った|困りました|迷った|迷いました|見つからなかった|見つかりませんでした|分からなかった|わからなかった|きれいだった|良かった", value))
    if past_feedback and not explicit_question:
        return {"route": "hearing", "query": text, "keywords": query_terms(text), "reason": "体験・困りごとの申告を受け止め、公式資料で上書きしません"}
    if not (explicit_question and factual or brief_followup or deictic and factual) and not re.match(r"^(?:休館日|定休日|営業時間|料金|行き方|道順)(?:は|を)?[?？。\s]*$", value):
        return {"route": "hearing", "query": text, "keywords": query_terms(text), "reason": "通常の聞き取りです"}
    query = text[:1500]
    keywords = query_terms(query)
    context_used = bool(previous_text and (deictic or not keywords))
    if context_used:
        query = previous_text[-499:] + "\n" + text[:1500]
        keywords = query_terms(query)
    if not keywords or (brief_followup or deictic and not previous_text) and not (_concepts(query) & SUBJECTS):
        return {"route": "clarify", "query": text, "keywords": [], "reason": "案内したい設備・内容が特定できません"}
    return {"route": "guidance", "query": query, "keywords": keywords, "context_used": context_used,
            "reason": "直前の発言の対象を引き継いだ案内の問い合わせです" if context_used else "管理済み資料が役立つ施設案内の問い合わせです"}


class KnowledgeService:
    def __init__(self, store, retriever=None):
        self.store = store
        self.retriever = retriever

    def _facility(self, conn, facility_id):
        if self.store.get(conn, "survey", facility_id) or self.store.get(conn, "facility", facility_id):
            return
        if self.store.select(conn, "survey", facility_id=facility_id):
            return
        raise ServiceError(404, "対象の施設・調査が見つかりません")

    def _view(self, conn, source):
        document = self.store.get(conn, "knowledge_version", source["latest_document_id"])
        versions = self.store.select(conn, "knowledge_version", source_id=source["id"])
        return {**deepcopy(document), "document_id": document["id"], "freshness": freshness(document),
                "versions": [{key: value.get(key) for key in ("id", "version", "revision", "title", "status", "effective_from", "effective_to", "retrieved_at", "source_updated_at")}
                             for value in sorted(versions, key=lambda version: version["version"], reverse=True)]}

    def list_sources(self, facility_id, *, conn=None):
        if conn is None:
            with self.store.connection() as snapshot:
                return self.list_sources(facility_id, conn=snapshot)
        self._facility(conn, facility_id)
        return [self._view(conn, source) for source in self.store.select(conn, "knowledge_source", facility_id=facility_id)]

    def create(self, data):
        values = KnowledgeCreate.model_validate(data).model_dump()
        with self.store.transaction() as conn:
            document = self._create(conn, values)
        self._prime([document])
        return document

    def _prime(self, documents):
        if self.retriever is not None and documents:
            self.retriever.prime(documents[0]["facility_id"], {
                document["id"]: document for document in documents if freshness(document) in ("applicable", "unknown")
            })

    def _external_source(self, conn, facility_id, external_id):
        if not external_id:
            return None
        return self.store.knowledge_source_by_external(conn, facility_id, external_id)

    def _check_external(self, conn, values, source_id=None):
        existing = self._external_source(conn, values["facility_id"], values.get("external_id"))
        if existing and existing["id"] != source_id:
            raise ServiceError(409, "この施設の資料IDは既に登録されています。一括更新か既存資料の更新を使用してください")

    def _create(self, conn, values):
        self._facility(conn, values["facility_id"])
        self._check_external(conn, values)
        count = self.store.knowledge_source_count(conn, values["facility_id"])
        if count >= 200:
            raise ServiceError(422, "このローカル版は施設ごとに200資料までです。資料を整理してください")
        stamp, source_id, document_id = now(), identifier("source"), identifier("knowledge")
        document = {"id": document_id, "source_id": source_id, "version": 1, "revision": 1, **values,
                    "retrieved_at": stamp, "created_at": stamp, "indexed_at": stamp,
                    "reviewed_at": stamp if values["status"] == "active" else None,
                    "activation_actor": "local_operator_unverified" if values["status"] == "active" else None}
        source = {"id": source_id, "facility_id": values["facility_id"], "external_id": values.get("external_id"),
                  "latest_document_id": document_id, "revision": 1, "created_at": stamp, "updated_at": stamp}
        self.store.put(conn, "knowledge_version", document)
        self.store.put(conn, "knowledge_source", source)
        return self._view(conn, source)

    def update(self, source_id, data):
        update = KnowledgeUpdate.model_validate(data).model_dump(exclude_unset=True)
        with self.store.transaction() as conn:
            document = self._update(conn, source_id, update)
        self._prime([document])
        return document

    def _update(self, conn, source_id, update):
        update = deepcopy(update)
        source = self.store.get(conn, "knowledge_source", source_id)
        if source is None:
            raise ServiceError(404, "対象の資料が見つかりません")
        if source["revision"] != update.pop("expected_revision"):
            raise ServiceError(409, "この資料はほかの保存で更新されています。入力を残して最新の版を確認してください")
        current = self.store.get(conn, "knowledge_version", source["latest_document_id"])
        values = {key: current.get(key) for key in KnowledgeCreate.model_fields}
        values.update(update)
        if current.get("external_id") and values.get("external_id") != current["external_id"]:
            raise ServiceError(422, "保存した資料IDは変更できません。別の資料は新しく登録してください")
        self._check_external(conn, values, source_id)
        if current["fictional"] and not values["fictional"]:
            raise ServiceError(422, "架空資料を実施設の公式情報へ変更できません。別資料として登録してください")
        # Unreviewed replacement text is never silently published.
        if "status" not in update and any(key in update and update[key] != current.get(key) for key in ("content", "title", "source_url", "source_type", "source_updated_at", "fictional", "effective_from", "effective_to")):
            values["status"] = "draft"
        try:
            values = KnowledgeCreate.model_validate(values).model_dump()
        except ValidationError:
            raise ServiceError(422, "資料の入力と適用期間を確認してください。変更は保存していません。") from None
        stamp = now()
        document = {"id": identifier("knowledge"), "source_id": source_id, "version": current["version"] + 1,
                    "revision": source["revision"] + 1, **values, "retrieved_at": stamp, "created_at": stamp,
                    "indexed_at": stamp, "reviewed_at": stamp if values["status"] == "active" else None,
                    "activation_actor": "local_operator_unverified" if values["status"] == "active" else None}
        source.update(latest_document_id=document["id"], external_id=values.get("external_id"), revision=document["revision"], updated_at=stamp)
        self.store.put(conn, "knowledge_version", document)
        self.store.put(conn, "knowledge_source", source)
        return self._view(conn, source)

    def _import_input(self, data, apply=False):
        values = (KnowledgeImportApply if apply else KnowledgeImportPreview).model_validate(data).model_dump()
        if len(json.dumps(values, ensure_ascii=False).encode("utf-8")) > 500_000:
            raise ServiceError(422, "一括登録は500KB以下に分けてください")
        return values

    def _import_plan(self, conn, values):
        facility_id = values["facility_id"]
        self._facility(conn, facility_id)
        rows, planned = [], []
        external_counts, source_counts = {}, {}
        for item in values["items"]:
            for field, counts in (("external_id", external_counts), ("source_id", source_counts)):
                identity = item.get(field)
                if isinstance(identity, str):
                    counts[identity] = counts.get(identity, 0) + 1
        for index, raw in enumerate(values["items"]):
            safe_text = lambda key, maximum: raw[key][:maximum] if isinstance(raw.get(key), str) else None
            row = {"index": index, "external_id": safe_text("external_id", 120), "source_id": safe_text("source_id", 120),
                   "title": safe_text("title", 160), "action": "error", "current_revision": None,
                   "next_version": None, "errors": [], "warnings": []}
            try:
                item = KnowledgeImportItem.model_validate(raw).model_dump()
                normalized = KnowledgeCreate.model_validate({"facility_id": facility_id, **{k: v for k, v in item.items() if k not in ("source_id", "expected_revision")}}).model_dump()
                if external_counts.get(item["external_id"], 0) > 1 or item["source_id"] and source_counts.get(item["source_id"], 0) > 1:
                    raise ServiceError(422, "同じ資料IDを一括入力の中で重複させないでください")
                linked = self._external_source(conn, facility_id, item["external_id"])
                existing = self.store.get(conn, "knowledge_source", item["source_id"]) if item["source_id"] else linked
                if item["source_id"] and (not existing or existing["facility_id"] != facility_id):
                    raise ServiceError(422, "更新対象はこの施設の資料だけを指定してください")
                if linked and existing and linked["id"] != existing["id"]:
                    raise ServiceError(422, "資料IDと更新対象の組み合わせが一致しません")
                if existing:
                    current = self.store.get(conn, "knowledge_version", existing["latest_document_id"])
                    row.update(source_id=existing["id"], current_revision=existing["revision"], next_version=current["version"])
                    if current.get("external_id") not in (None, item["external_id"]):
                        raise ServiceError(422, "既存資料の安定した資料IDは変更できません")
                    if current["fictional"] and not normalized["fictional"]:
                        raise ServiceError(422, "架空資料を実施設の公式情報へ変更できません")
                    same = all(current.get(key) == value for key, value in normalized.items())
                    if item["expected_revision"] is not None and item["expected_revision"] != existing["revision"]:
                        raise ServiceError(409, "改訂番号が変わっています。最新の資料を確認してください")
                    if not same and item["expected_revision"] is None:
                        raise ServiceError(409, "既存資料の変更にはexpected_revisionが必要です")
                    row.update(action="unchanged" if same else "update", next_version=current["version"] + (not same))
                else:
                    if item["expected_revision"] is not None:
                        raise ServiceError(409, "未登録の資料に改訂番号は指定できません")
                    row.update(action="create", next_version=1)
                if normalized["status"] == "active" and not normalized["effective_from"]:
                    row["warnings"].append("適用開始日が不明です。現在有効な情報と断定しません")
                if normalized["fictional"]:
                    row["warnings"].append("架空資料として保存します")
                planned.append({"source_id": row["source_id"], "action": row["action"], "values": normalized,
                                "expected_revision": row["current_revision"]})
            except ValidationError as error:
                row["errors"] = ["/".join(map(str, entry["loc"])) + ": " + entry["msg"] for entry in error.errors(include_input=False, include_url=False)]
            except ServiceError as error:
                row["errors"] = [error.detail]
            if row["errors"]:
                row["action"] = "error"
            rows.append(row)
        counts = {action: sum(row["action"] == action for row in rows) for action in ("create", "update", "unchanged", "error")}
        current_sources = self.store.select(conn, "knowledge_source", facility_id=facility_id)
        if len(current_sources) + counts["create"] > 200:
            for row in rows:
                if row["action"] == "create":
                    row["action"] = "error"
                    row["errors"].append("施設ごとの200資料上限を超えます")
            counts = {action: sum(row["action"] == action for row in rows) for action in counts}
        fingerprint = hashlib.sha256(json.dumps({"version": "knowledge-import-v1", "facility_id": facility_id,
            "items": values["items"], "current": [(s["id"], s["revision"]) for s in current_sources]},
            ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return {"facility_id": facility_id, "fingerprint": fingerprint, "can_apply": not counts["error"], "counts": counts, "items": rows,
                "notices": ["保存は全件をまとめて行います。競合や不正な資料があれば一件も保存しません。", "資料の登録は現地の事実確認や来訪者の体験の承認ではありません。"]}, planned

    def preview_import(self, data):
        values = self._import_input(data)
        with self.store.snapshot() as conn:
            result, _ = self._import_plan(conn, values)
            return result

    def apply_import(self, data):
        values = self._import_input(data, apply=True)
        receipt_id = "knowledge_import_" + hashlib.sha256((values["facility_id"] + "\n" + values["client_request_id"]).encode()).hexdigest()[:32]
        request_fingerprint = hashlib.sha256(json.dumps({"facility_id": values["facility_id"], "items": values["items"], "preview_fingerprint": values["preview_fingerprint"]}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.store.transaction() as conn:
            saved = self.store.get(conn, "knowledge_import_receipt", receipt_id)
            if saved:
                if saved["request_fingerprint"] != request_fingerprint:
                    raise ServiceError(409, "同じ保存受付IDに異なる内容は送れません。入力を保持して再確認してください")
                return {**deepcopy(saved["result"]), "replayed": True}
            preview, planned = self._import_plan(conn, values)
            if preview["fingerprint"] != values["preview_fingerprint"] or not preview["can_apply"]:
                raise ServiceError(409, "資料または入力が変わっています。入力を保持してプレビューをやり直してください。一件も保存していません")
            sources = []
            for item in planned:
                if item["action"] == "create":
                    sources.append(self._create(conn, item["values"]))
                elif item["action"] == "update":
                    update = {k: v for k, v in item["values"].items() if k != "facility_id"}
                    sources.append(self._update(conn, item["source_id"], {**update, "expected_revision": item["expected_revision"]}))
                else:
                    sources.append(self._view(conn, self.store.get(conn, "knowledge_source", item["source_id"])))
            result = {"receipt_id": receipt_id, "facility_id": values["facility_id"], "state": "applied", "replayed": False,
                      "counts": preview["counts"], "sources": sources, "saved_at": now()}
            self.store.put(conn, "knowledge_import_receipt", {"id": receipt_id, "facility_id": values["facility_id"],
                           "request_fingerprint": request_fingerprint, "created_at": now(), "result": result})
        self._prime(sources)
        return result

    @staticmethod
    def _hit(document, start, end, status, score):
        excerpt = document["content"][start:end]
        return {"source_id": document["source_id"], "document_id": document["id"], "facility_id": document["facility_id"],
                "title": document["title"], "version": document["version"], "revision": document["revision"],
                "excerpt": excerpt, "content": excerpt, "excerpt_start": start, "source_url": document["source_url"],
                "effective_from": document["effective_from"], "effective_to": document["effective_to"],
                "retrieved_at": document["retrieved_at"], "source_updated_at": document["source_updated_at"],
                "status": document["status"], "freshness": status, "fictional": document["fictional"],
                "interpretation_type": "facility_document", "score": score}

    def references_current(self, facility_id, results, *, conn=None, source_snapshot=None):
        """Indexing or generation can overlap a staff revision of a source."""
        if conn is None:
            with self.store.connection() as connection:
                return self.references_current(facility_id, results, conn=connection, source_snapshot=source_snapshot)
        if source_snapshot is not None:
            sources = self.store.select(conn, "knowledge_source", facility_id=facility_id)
            if self._source_snapshot(sources) != source_snapshot:
                return False
        return all(
            (source := self.store.get(conn, "knowledge_source", hit["source_id"])) is not None
            and source["facility_id"] == facility_id and source["latest_document_id"] == hit["document_id"]
            and freshness(hit) in ("applicable", "unknown")
            for hit in results
        )

    @staticmethod
    def _source_snapshot(sources):
        return sorted((source["id"], source["latest_document_id"]) for source in sources)

    def answer_options(self, facility_id, context, question):
        hits = context["results"]
        agentic = context.get("retrieval_policy") == "agentic"
        scope_query = context.get("scope_query", context["query"])
        conflicts = context.get("statement_conflicts", context.get("conflicts", []))
        with self.store.connection() as conn:
            if not self.references_current(facility_id, hits, conn=conn, source_snapshot=context["source_snapshot"]):
                return None
            documents = {
                document_id: self.store.get(conn, "knowledge_version", document_id)["content"]
                for document_id in {hit["document_id"] for hit in hits}
            }
            options = build_answer_options(question, hits, documents, verified_only=agentic,
                                           matches_subject=_question_match(question, scope_query),
                                           subject_keys=_subject_keys, scope_query=scope_query, conflicts=conflicts)
            if not agentic or len(hits) < 2 or not has_alias_quote(question, hits):
                return options
            # The assessor's exact quotes can establish both a nickname and an
            # answer. Check the nickname for competing definitions in the live catalog.
            with span("rag.alias_catalog") as trace:
                current = [document for _, version in context["source_snapshot"]
                           if (document := self.store.get(conn, "knowledge_version", version))
                           and document["facility_id"] == facility_id and freshness(document) in {"applicable", "unknown"}]
                facility = self.store.get(conn, "facility", facility_id) or self.store.get(conn, "survey", facility_id) or {}
                trace.mark(candidates=len(current))
        bridge = documented_alias(question, hits, current, facility.get("title", ""))
        if bridge is None:
            return options
        alias, subject, reference = bridge
        scoped = [doc for doc in current if subject in nominal_subjects(doc["content"])]
        conflicts = conflicts + detected_fact_conflicts(scoped) + _potential_conflicts(f"{subject} 営業時間 休館日", scoped)
        aligned = [hit for hit in hits if hit != reference and hit["freshness"] == "applicable"
                   and hit.get("fictional") == reference.get("fictional")]
        bridged = build_answer_options(question, aligned, documents, verified_only=True,
                                       matches_subject=lambda value: subject in nominal_subjects(value),
                                       subject_keys=_subject_keys, conflicts=conflicts, subject_name=subject)
        if bridged:
            context["alias_reference"] = reference
            context["alias_intro"] = f"{alias}は{subject}のことです。"
            context["alias_names"] = (alias, subject)
            context["answer_context"] = {
                "resolved_question": _normal(question).replace(alias, subject),
                "alias_statement": {"title": reference["title"], "text": reference["excerpt"]},
            }
        return bridged or options

    def search(self, facility_id, query, as_of=None, limit=3, *, method="hybrid", required_query=None,
               include_source_snapshot=False, answer_question=""):
        with span("rag.search", method=method) as trace:
            result = self._search(facility_id, query, as_of, limit, method=method, required_query=required_query,
                                  include_source_snapshot=include_source_snapshot, answer_question=answer_question)
            trace.mark("held" if not result["results"] else "fallback" if result.get("embedding_status") in
                       {"warming", "unavailable", "query_failed"} else "ok", candidates=len(result["results"]),
                       search_method=result["search_method"], embedding_status=result.get("embedding_status"),
                       reason="no_candidates" if not result["results"] else None)
            return result

    def _search(self, facility_id, query, as_of=None, limit=3, *, method="hybrid", required_query=None,
               include_source_snapshot=False, answer_question=""):
        if not isinstance(query, str) or not query.strip() or len(query) > 2000 or type(limit) is not int or not 1 <= limit <= 5:
            raise ServiceError(422, "検索文は1〜2000文字、取得件数は1〜5件にしてください")
        today = datetime.now(JST).date().isoformat()
        try:
            day = _day(as_of) or today
        except ValueError:
            raise ServiceError(422, "参照日はYYYY-MM-DD形式で指定してください") from None
        scope_query = required_query or query
        terms = query_terms(query)
        notices = ["資料の記載と、現地の現在の利用状況・来訪者の体験は別です。"]
        with self.store.connection() as conn:
            self._facility(conn, facility_id)
            sources = self.store.select(conn, "knowledge_source", facility_id=facility_id)
            documents = []
            for source in sources:
                current = self.store.get(conn, "knowledge_version", source["latest_document_id"])
                if day < today:
                    versions = self.store.select(conn, "knowledge_version", source_id=source["id"], facility_id=facility_id)
                    applicable = [version for version in versions if freshness(version, day) == "applicable"]
                    current = max(applicable, key=lambda version: version["version"], default=None)
                if current and current["facility_id"] == facility_id and current["source_id"] == source["id"]:
                    documents.append(current)
            ids = [document["id"] for document in documents]
            matched = self.store.search_knowledge_ids(conn, facility_id, ids, query_terms(scope_query))
        statuses = {document["id"]: freshness(document, day) for document in documents}
        # In a multi-part request a document may support only one part. Keep it
        # eligible for the answer builder, which checks each selected statement.
        partial_allowed = has_multiple_fact_types(answer_question)
        relevant = {document["id"]: document for document in documents
                    if _relevance(scope_query, document, semantic=partial_allowed)}
        legacy_matches = {doc_id: document for doc_id, document in relevant.items() if doc_id in matched}
        conflict_documents = {doc_id: document for doc_id, document in legacy_matches.items()
                              if statuses[doc_id] in ("applicable", "unknown")}
        metadata = {"index_version": INDEX_VERSION, "search_method": self.store.knowledge_index_mode}
        if self.retriever is not None:
            eligible = {document["id"]: document for document in documents
                        if statuses[document["id"]] in ("applicable", "unknown") and _relevance(scope_query, document, semantic=True)}
            ranking, search_method, embedding_status = self.retriever.rank(facility_id, query, eligible, method)
            conflict_documents.update({passage.document_id: eligible[passage.document_id] for passage, _ in ranking})
            ordered = sorted(ranking, key=lambda row: statuses[row[0].document_id] != "applicable")
            selected = []
            for passage, score in ordered[:limit * (8 if answer_question else 1)]:
                hit = self._hit(eligible[passage.document_id], passage.start, passage.end, statuses[passage.document_id], score)
                selected.append({**hit, "chunk_id": passage.id, "excerpt_end": passage.end})
            selected = _guidance_hits(selected, answer_question, scope_query, limit)
            if day == today and selected and not self.references_current(facility_id, selected):
                selected = []
                conflict_documents = {}
                notices.append("案内資料が検索中に更新されました。")
            metadata = {"index_version": HYBRID_INDEX_VERSION, "search_method": search_method, "embedding_status": embedding_status}
        else:
            results = []
            for doc_id, document in conflict_documents.items():
                text = document["content"]
                if answer_question and len(text) > 1200:
                    windows = [(p.start, p.end) for p in passages_for(document["id"], document["title"], text)]
                else:
                    offsets = [text.find(term) for term in terms if term in text]
                    start = max(0, min(offsets) - 100) if offsets else 0
                    windows = [(start, start + 1200)]
                for start, end in windows:
                    ranked_text = _normal(document["title"] + "\n" + (text[start:end] if answer_question else text))
                    score = sum(term in ranked_text for term in terms)
                    results.append(self._hit(document, start, end, statuses[doc_id], score))
            ranked = sorted(results, key=lambda hit: (hit["freshness"] != "applicable", -hit["score"], hit["source_id"]))
            selected = _guidance_hits(ranked, answer_question, scope_query, limit)
        unavailable = [self._hit(document, 0, 0, statuses[doc_id], 0)
                       for doc_id, document in legacy_matches.items() if statuses[doc_id] not in ("applicable", "unknown")]
        excluded_counts = {state: sum(result["freshness"] == state for result in unavailable) for state in ("expired", "future", "draft", "retired")}
        conflicts = _potential_conflicts(scope_query, conflict_documents.values())
        detected = detected_fact_conflicts(conflict_documents.values())
        criteria = requested_evidence(answer_question)
        matches = _question_match(answer_question, scope_query)
        conflicts.extend(conflict for conflict in detected
                         if (not criteria or conflict["field"] in criteria)
                         and (not _subject_keys(conflict["scope"][0]) or matches(conflict["scope"][0])))
        # An exact quote may carry information that was not asked for. Keep
        # disallowed facts out of those quotes without holding other paragraphs.
        statement_conflicts = (detected + _potential_conflicts(scope_query + "\n営業時間 休館日", conflict_documents.values())
                               if include_source_snapshot and answer_question else conflicts)
        availability = "conflict" if conflicts else "unknown_only" if selected and all(result["freshness"] == "unknown" for result in selected) else "current" if selected else "expired_only" if unavailable and all(result["freshness"] == "expired" for result in unavailable) else "future_only" if unavailable and all(result["freshness"] == "future" for result in unavailable) else "unavailable"
        if any(result["freshness"] == "unknown" for result in selected):
            notices.append("適用開始日が不明の資料を含むため、現在有効な案内とは断定できません。")
        if conflicts:
            notices.append("関連資料の営業時間・休館日等に異なる記載があります。条件の違いを含めて確認が必要です。どれか一つを現在の案内として断定しません。")
        if excluded_counts["expired"]:
            notices.append("関連する期限切れの資料がありますが、現在の案内には使っていません。" if selected else "関連資料はありますが、期限切れの情報を現在の案内に使うことはできません。")
        if excluded_counts["future"]:
            notices.append("適用開始前の関連資料は現在の案内から外しています。")
        if day < today:
            notices.append("指定日の適用期間に基づく過去の資料参照です。現地の当日の状態を証明するものではありません。")
        if not selected:
            notices.append("この条件で案内に使える資料が見つかりません。推測で案内しません。")
        return {"facility_id": facility_id, "query": query, "as_of": day, "results": selected, "notices": notices,
                **({"source_snapshot": self._source_snapshot(sources), "scope_query": scope_query,
                   "statement_conflicts": statement_conflicts,
                    "searchable_documents": sum(state in ("applicable", "unknown") for state in statuses.values())}
                   if include_source_snapshot else {}),
                **metadata, "keywords": terms,
                "availability": availability, "excluded_counts": excluded_counts, "conflicts": conflicts,
                # Diagnostic metadata only: do not accidentally carry expired
                # prose into a dialogue model's current guidance context.
                "unavailable_sources": [{key: entry[key] for key in ("source_id", "document_id", "facility_id", "title", "version",
                    "source_url", "effective_from", "effective_to", "retrieved_at", "source_updated_at", "status", "freshness", "fictional")}
                    for entry in unavailable[:5]]}


def fictional_knowledge(facility_id):
    """Explicit demo registration payloads; never inserted automatically."""
    today = datetime.now(JST).date()
    common = {"facility_id": facility_id, "source_type": "fictional", "fictional": True, "status": "active",
              "source_url": "https://example.invalid/fictional-facility/guide", "effective_from": today.isoformat(),
              "effective_to": None, "source_updated_at": today.isoformat()}
    return [
        {**common, "title": "架空施設の休憩・設備案内", "content": "これは動作確認用の架空資料です。施設案内では、展望エリアの東側に休憩スペース、入口付近にベンチが掲載されています。展望台への道順は入口の案内図で確認できます。資料は現在の混雑・空席や、来訪者が見つけられたかを確認したものではありません。"},
        {**common, "title": "架空施設の利用時間と休館日", "content": "これは動作確認用の架空資料です。案内上の営業時間は9時から17時、最終入場は16時30分です。水曜日が休館日です。臨時休館や現地の当日の運営状況は、この資料だけでは確認できません。"},
        {**common, "title": "架空施設の前年度臨時休館案内（失効例）", "effective_from": (today - timedelta(days=365)).isoformat(), "effective_to": (today - timedelta(days=364)).isoformat(), "content": "これは動作確認用の失効資料です。前年度の指定日のみ臨時休館しました。今日取得した資料であっても、現在の休館情報としては使えません。"},
    ]
