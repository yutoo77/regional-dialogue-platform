from __future__ import annotations

import unicodedata
from typing import Literal, get_args
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationError, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class SurveyCreate(StrictModel):
    title: str = Field(min_length=1, max_length=160)
    purpose: str = Field(min_length=1, max_length=4000)
    collection_targets: str = Field(default="", max_length=4000)
    reference_material: str = Field(default="", max_length=12000)

    @model_validator(mode="after")
    def check_text(self):
        self.title = self.title.strip()
        self.purpose = self.purpose.strip()
        if not self.title or not self.purpose:
            raise ValueError("調査名と目的は空白だけにはできません")
        return self


class ProjectStart(SurveyCreate):
    client_request_id: str | None = Field(default=None, min_length=1, max_length=100)
    facility_id: str | None = Field(default=None, min_length=1, max_length=100)
    review_before_activation: bool = False
    theme_profile: Literal["legacy_park"] | None = None


class SchemaField(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    label: str = Field(min_length=1, max_length=120)
    type: Literal["string", "number", "boolean", "enum"] = "string"
    options: list[str] = Field(default_factory=list, max_length=100)
    required: bool = False
    confirmation_rule: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def check_options(self):
        if self.type == "enum" and not self.options:
            raise ValueError("enumには選択肢が必要です")
        if len(set(self.options)) != len(self.options) or any(not x.strip() for x in self.options):
            raise ValueError("選択肢は空白・重複を含められません")
        return self


class SchemaDefinition(StrictModel):
    fields: list[SchemaField] = Field(min_length=1, max_length=40)
    categories: list[str] = Field(min_length=1, max_length=100)
    opening_prompt: str = Field(default="今日はどのような体験がありましたか？良かったことや気になったことを、自由にお聞かせください。", min_length=1, max_length=500)
    follow_up_policy: str = Field(default="有益な不足があるときだけ一つ尋ね、不明・辞退・終了を尊重する。", max_length=1500)

    @model_validator(mode="after")
    def unique_items(self):
        if len({f.id for f in self.fields}) != len(self.fields):
            raise ValueError("項目IDは一意にしてください")
        if len(set(self.categories)) != len(self.categories) or any(not x.strip() or len(x) > 100 for x in self.categories):
            raise ValueError("分類は空白・重複を含めず100文字以内にしてください")
        if not self.opening_prompt.strip():
            raise ValueError("開始の問いかけは空白だけにはできません")
        return self


TopicIcon = Literal["default", "scenery", "cleaning", "wayfinding", "reception",
                    "rest", "noise", "exhibition", "access", "question"]
TOPIC_ICONS = frozenset(get_args(TopicIcon))


class CategoryIconProposal(StrictModel):
    category: str = Field(min_length=1, max_length=100)
    icon: TopicIcon


class SchemaProposal(SchemaDefinition):
    """Initial category appearance belongs to the proposed schema version."""

    category_icons: list[CategoryIconProposal] = Field(default_factory=list, max_length=100)

    @staticmethod
    def safe_icon_suggestions(raw, categories):
        if not isinstance(raw, list):
            return []
        names = {name for name in categories if isinstance(name, str)}
        icons = {}
        for entry in raw:
            if not isinstance(entry, dict) or not isinstance(entry.get("category"), str):
                continue
            name = entry["category"].strip()
            if name not in names or name == "その他":
                continue
            icon = entry.get("icon")
            if not isinstance(icon, str) or icon not in TOPIC_ICONS:
                icon = "default"
            icons[name] = "default" if name in icons and icons[name] != icon else icon
        return [{"category": name, "icon": icon} for name, icon in icons.items()]

    @model_validator(mode="before")
    @classmethod
    def prepare_categories(cls, value):
        if not isinstance(value, dict):
            return value
        categories = value.get("categories")
        if not isinstance(categories, list) or not categories or not all(isinstance(name, str) for name in categories):
            return value
        unique = {}
        for raw in categories:
            name = raw.strip()
            key = unicodedata.normalize("NFKC", name).casefold()
            unique.setdefault(key, name)
        unique.setdefault("その他", "その他")
        names = list(unique.values())
        return {**value, "categories": names, "category_icons": cls.safe_icon_suggestions(value.get("category_icons"), names)}


class ConversationCreate(StrictModel):
    survey_id: str
    consent_accepted: bool = False


class MessageCreate(StrictModel):
    text: str = Field(min_length=1, max_length=8000)
    client_message_id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_text(self):
        if not self.text.strip():
            raise ValueError("発言は空白だけにはできません")
        return self


class Evidence(StrictModel):
    message_id: str
    quote: str = Field(min_length=1, max_length=8000)


class ConfirmationPoint(StrictModel):
    kind: Literal["location", "contradiction", "detail", "classification", "uncertainty"]
    question: str = Field(min_length=1, max_length=1000)
    evidence: list[Evidence] = Field(min_length=1, max_length=20)
    audience: Literal["visitor", "reviewer"] = "reviewer"
    resolution: Literal["open", "answered", "unknown", "declined"] = "open"

    @model_validator(mode="after")
    def nonblank_question(self):
        if not self.question.strip():
            raise ValueError("確認事項は空白だけにはできません")
        if self.audience == "visitor" and self.resolution != "open":
            raise ValueError("回答済み・不明・回答辞退の事項を利用者への再質問にはできません")
        return self


Value = StrictStr | StrictInt | StrictFloat | StrictBool


class ObservationAttribute(StrictModel):
    """A sourced property of one observation, never a standalone respondent count."""
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    label: str = Field(min_length=1, max_length=100)
    value: Value
    raw_text: str = Field(min_length=1, max_length=1000)
    unit: str | None = Field(default=None, max_length=100)
    approximate: bool = False
    evidence: list[Evidence] = Field(min_length=1, max_length=10)


class CandidateProposal(StrictModel):
    item_id: str
    category: str = Field(min_length=1, max_length=100)
    value: Value
    summary: str = Field(min_length=1, max_length=2000)
    location: str | None = Field(default=None, max_length=500)
    sentiment: Literal["positive", "negative", "neutral", "mixed"] = "neutral"
    evidence: list[Evidence] = Field(min_length=1, max_length=20)
    needs_confirmation: bool = False
    suggested_category: str | None = Field(default=None, max_length=100)
    confirmation_points: list[ConfirmationPoint] = Field(default_factory=list, max_length=20)
    kind: Literal["appreciation", "problem", "request", "inquiry", "social", "context", "correction"] = "context"
    attributes: list[ObservationAttribute] = Field(default_factory=list, max_length=30)
    uncertainty: list[str] = Field(default_factory=list, max_length=20)


class Extraction(StrictModel):
    candidates: list[CandidateProposal] = Field(max_length=100)
    warnings: list[str] = Field(default_factory=list, max_length=100)


class Presentation(StrictModel):
    expression: Literal["neutral", "warm", "attentive", "gentle"] = "neutral"
    gesture: Literal["none", "nod", "tilt"] = "none"
    intensity: float = Field(default=0.0, ge=0, le=0.4)


class DialogueReply(StrictModel):
    text: str = Field(min_length=1, max_length=3000)
    interaction: Literal["acknowledge", "clarify", "thanks", "closing"] = "acknowledge"
    presentation: Presentation = Field(default_factory=Presentation)
    knowledge_source_ids: list[str] = Field(default_factory=list, max_length=5)

    @model_validator(mode="before")
    @classmethod
    def safe_presentation(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        # Display metadata must not invalidate an otherwise valid saved reply.
        # Text is never repaired or replaced with a simulated success.
        try:
            data["presentation"] = Presentation.model_validate(data.get("presentation", {})).model_dump()
        except (ValidationError, TypeError, ValueError):
            data["presentation"] = Presentation().model_dump()
        if data.get("interaction") not in ("acknowledge", "clarify", "thanks", "closing"):
            data["interaction"] = "acknowledge"
        return data

    @model_validator(mode="after")
    def meaningful_text(self):
        if not self.text.strip():
            raise ValueError("返答は空白だけにはできません")
        return self


class FacilityAnswerPlan(StrictModel):
    statement_ids: list[str] = Field(max_length=4)
    opening: Literal["direct", "acknowledge"] = "direct"
    unanswered: bool = False
    presentation: Presentation = Field(default_factory=Presentation)


class SummaryEvidence(StrictModel):
    observation_id: str = Field(min_length=1, max_length=100)
    message_id: str = Field(min_length=1, max_length=100)
    quote: str = Field(min_length=1, max_length=4000)


class SummaryClaim(StrictModel):
    kind: Literal["overview", "positive", "concern", "difference", "uncertainty", "attention", "suggestion"]
    text: str = Field(min_length=1, max_length=1200)
    supporting_observation_ids: list[str] = Field(min_length=1, max_length=30)
    supporting_evidence: list[SummaryEvidence] = Field(min_length=1, max_length=30)
    interpretation_type: Literal["direct", "commonality", "hypothesis"]
    topic_id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def meaningful_claim(self):
        if not self.text.strip() or len(set(self.supporting_observation_ids)) != len(self.supporting_observation_ids):
            raise ValueError("主張本文と重複しない参照IDが必要です")
        if any(e.observation_id not in self.supporting_observation_ids for e in self.supporting_evidence):
            raise ValueError("引用の意見IDは主張の参照先に含めてください")
        return self


class TopicRelationProposal(StrictModel):
    label: str = Field(min_length=1, max_length=120)
    observation_ids: list[str] = Field(min_length=2, max_length=30)
    reason: str = Field(min_length=1, max_length=1000)
    canonical_topic_id: str | None = Field(default=None, min_length=1, max_length=100)
    relation_status: Literal["related", "possible"] = "related"
    alias_topic_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def distinct_observations(self):
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ValueError("話題の意見IDは重複できません")
        return self


class SummaryOutput(StrictModel):
    claims: list[SummaryClaim] = Field(default_factory=list, max_length=20)
    topic_relations: list[TopicRelationProposal] = Field(default_factory=list, max_length=20)


class KnowledgeRoute(StrictModel):
    route: Literal["hearing", "guidance", "clarify"]
    query: str = Field(default="", max_length=500)
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def check_query(self):
        self.query = self.query.strip()
        if self.route == "guidance" and not self.query:
            raise ValueError("施設案内には検索語が必要です")
        return self


class KnowledgeTurnPlan(KnowledgeRoute):
    intentions: list[Literal["experience", "question", "smalltalk", "correction", "boundary", "closing"]] = Field(max_length=4)
    question: str = Field(max_length=1500)


class DialogueTurnPlan(KnowledgeTurnPlan):
    reason: str = Field(min_length=1, max_length=80)
    reply: DialogueReply | None

    @model_validator(mode="after")
    def check_action(self):
        if self.route == "guidance":
            if self.reply is not None or not self.question.strip():
                raise ValueError("案内の検索には発言中の質問だけを指定します")
        elif self.question or self.query or self.reply is None:
            raise ValueError("検索しない場合は返答のみを指定します")
        return self


class KnowledgeQuote(StrictModel):
    chunk_id: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=320)


class KnowledgeAssessment(StrictModel):
    action: Literal["sufficient", "retry", "insufficient", "clarify"]
    evidence: list[KnowledgeQuote] = Field(max_length=5)
    retry_query: str = Field(max_length=500)
    retry_method: Literal["hybrid", "keyword", "dense"]

    @model_validator(mode="after")
    def check_action(self):
        self.retry_query = self.retry_query.strip()
        if self.action == "sufficient" and not self.evidence:
            raise ValueError("回答可能とするには資料からの引用が必要です")
        if self.action == "retry" and not self.retry_query:
            raise ValueError("再検索には検索語が必要です")
        return self


class Review(StrictModel):
    status: Literal["pending", "confirmed", "on_hold", "rejected"]
    item_id: str | None = None
    category: str | None = Field(default=None, min_length=1, max_length=100)
    value: Value | None = None
    summary: str | None = Field(default=None, min_length=1, max_length=2000)
    location: str | None = Field(default=None, max_length=500)
    location_label: str | None = Field(default=None, max_length=100)
    sentiment: Literal["positive", "negative", "neutral", "mixed"] | None = None
    kind: Literal["appreciation", "problem", "request", "inquiry", "social", "context", "correction"] | None = None
    confirmation_points: list[ConfirmationPoint] | None = Field(default=None, max_length=20)
    attributes: list[ObservationAttribute] | None = Field(default=None, max_length=30)
    note: str = Field(default="", max_length=3000)
    expected_revision: int = Field(ge=1)
