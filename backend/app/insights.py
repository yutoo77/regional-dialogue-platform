"""Deterministic analysis of saved opinions and a separate improvement workflow.

No LLM is used. Candidate dates refer to extraction/creation time, in JST;
conversation collection dates refer to conversation creation, never visit dates.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlencode

from pydantic import Field, model_validator

from .models import StrictModel
from .service import ServiceError, identifier, now
from .observations import eligible, observation_view
from .information import is_information_request, information_type

JST = timezone(timedelta(hours=9), name="Asia/Tokyo")
CANDIDATE_STATUSES = {"pending", "confirmed", "on_hold", "rejected"}
SENTIMENTS = {"positive", "negative", "neutral", "mixed"}
ISSUE_STATUSES = {"needs_review", "investigating", "planning", "resolved"}
FILTER_KEYS = ("survey_id", "status", "category", "location", "sentiment", "date_from", "date_to", "schema_id")


def _date(value, label):
    if value in (None, ""):
        return None
    try:
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise ServiceError(422, f"{label}はYYYY-MM-DD形式の有効な日付で指定してください") from None


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp
    except ValueError:
        return None


def _local_day(value):
    stamp = _timestamp(value)
    try:
        return stamp.astimezone(JST).date() if stamp else None
    except (OverflowError, ValueError):
        return None


def normalized_filters(**values):
    result = {key: values.get(key) or None for key in FILTER_KEYS}
    if result["status"] == "all":
        result["status"] = None
    if result["status"] is not None and result["status"] not in CANDIDATE_STATUSES | {"eligible"}:
        raise ServiceError(422, "確認状態の指定が不正です")
    if result["sentiment"] is not None and result["sentiment"] not in SENTIMENTS:
        raise ServiceError(422, "評価の指定が不正です")
    first, last = _date(result["date_from"], "開始日"), _date(result["date_to"], "終了日")
    if first and last and first > last:
        raise ServiceError(422, "開始日は終了日以前にしてください")
    return result


def _within_date(item, filters):
    first, last = _date(filters.get("date_from"), "開始日"), _date(filters.get("date_to"), "終了日")
    if first is None and last is None:
        return True
    day = _local_day(item.get("created_at"))
    if day is None:
        return False
    return (first is None or first <= day) and (last is None or day <= last)


def filter_candidates(candidates, *, survey_id=None, status=None, category=None, location=None,
                      sentiment=None, date_from=None, date_to=None, schema_id=None):
    """One filter implementation for analysis, candidate lists and CSV exports.

    A missing status retains the legacy all-status list/export behavior.
    Boundaries are inclusive calendar dates in Asia/Tokyo, on created_at.
    """
    filters = normalized_filters(survey_id=survey_id, status=status, category=category, location=location,
                                 sentiment=sentiment, date_from=date_from, date_to=date_to, schema_id=schema_id)
    return [candidate for candidate in candidates
            if (not filters["survey_id"] or candidate.get("survey_id") == filters["survey_id"])
            and (not filters["schema_id"] or candidate.get("schema_id") == filters["schema_id"])
            and (not filters["status"] or (eligible(candidate) if filters["status"] == "eligible" else candidate.get("status") == filters["status"]))
            and (not filters["category"] or candidate.get("category") == filters["category"])
            and (not filters["sentiment"] or candidate.get("sentiment") == filters["sentiment"])
            and (not filters["location"] or any(filters["location"].casefold() in label.casefold() for label in
                 (analysis_location(candidate) or "場所未確認", (candidate.get("location") or "").strip())))
            and _within_date(candidate, filters)]


def _counts(candidates):
    counts = Counter(candidate.get("status") for candidate in candidates)
    return {"opinions": len(candidates), "conversations": len({candidate["conversation_id"] for candidate in candidates}),
            "inquiries": sum(is_information_request(candidate) for candidate in candidates),
            "voices": sum(information_type(candidate) not in ("inquiry", "social") for candidate in candidates),
            **{status: counts[status] for status in sorted(CANDIDATE_STATUSES)}}


def analysis_location(candidate):
    """Only a saved reviewer label can replace the original location expression."""
    return (candidate.get("location_label") or candidate.get("location") or "").strip() or None


def group_key(candidate):
    """Explicit reviewer labels or exact source expressions; no inferred aliases."""
    return {"survey_id": candidate["survey_id"], "schema_id": candidate["schema_id"],
            "item_id": candidate["item_id"], "category": candidate["category"].strip(),
            "location": analysis_location(candidate)}


def _group_id(key):
    encoded = json.dumps(key, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "group_" + hashlib.sha256(encoded).hexdigest()[:24]


def _sort_key(candidate):
    return (_timestamp(candidate.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc), candidate["id"])


def _review_url(candidate):
    return "/admin/review?" + urlencode({"survey_id": candidate["survey_id"], "candidate_id": candidate["id"]})


def _evidence(candidate, conversations):
    conversation = conversations.get(candidate["conversation_id"], {})
    messages = {message["id"]: message for message in conversation.get("messages", [])}
    result = []
    for evidence in candidate.get("evidence", []):
        message = messages.get(evidence.get("message_id"), {})
        quote = evidence.get("quote", "")
        if message.get("role") != "user" or not quote or quote not in message.get("text", ""):
            continue
        result.append({"candidate_id": candidate["id"], "conversation_id": candidate["conversation_id"],
                       "message_id": message["id"], "quote": quote, "created_at": message.get("created_at"),
                       "candidate_created_at": candidate.get("created_at"), "origin": candidate.get("origin"),
                       "review_url": _review_url(candidate)})
    return result


class IssueCreate(StrictModel):
    title: str = Field(min_length=1, max_length=160)
    candidate_ids: list[str] = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=4000)
    status: Literal["needs_review", "investigating", "planning", "resolved"] = "needs_review"
    assignee_id: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def check_values(self):
        self.title = self.title.strip()
        if not self.title or len(set(self.candidate_ids)) != len(self.candidate_ids) or any(not item for item in self.candidate_ids):
            raise ValueError("改善検討の件名と重複しない意見IDを指定してください")
        return self


class IssueUpdate(StrictModel):
    expected_revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    status: Literal["needs_review", "investigating", "planning", "resolved"] | None = None
    note: str | None = Field(default=None, max_length=4000)
    assignee_id: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def check_values(self):
        for key in ("title", "status", "note"):
            if key in self.model_fields_set and getattr(self, key) is None:
                raise ValueError("更新値をnullにはできません")
        if self.title is not None:
            self.title = self.title.strip()
            if not self.title:
                raise ValueError("改善検討の件名は空白だけにはできません")
        return self


class InsightsService:
    def __init__(self, store):
        self.store = store

    def candidates(self, **filters):
        with self.store.connection() as conn:
            rows = self.store.select(conn, "candidate", survey_id=filters.get("survey_id"), schema_id=filters.get("schema_id"))
            conversations = {item["id"]: item for item in self.store.select(conn, "conversation", survey_id=filters.get("survey_id"))}
            schemas = {sid: self.store.get(conn, "schema", sid) for sid in {c["schema_id"] for c in rows}}
            rows = [observation_view(c, schemas.get(c["schema_id"]), conversations.get(c["conversation_id"], {}).get("messages", [])) for c in rows]
            return filter_candidates(rows, **filters)

    def snapshot(self, *, status="eligible", granularity="day", **values):
        if granularity not in ("day", "week"):
            raise ServiceError(422, "推移の単位はdayまたはweekにしてください")
        filters = normalized_filters(status=status, **values)
        with self.store.connection() as conn:
            all_candidates = self.store.select(conn, "candidate", survey_id=filters["survey_id"])
            conversations = {item["id"]: item for item in self.store.select(conn, "conversation", survey_id=filters["survey_id"])}
            schemas = {item["id"]: item for item in self.store.select(conn, "schema", survey_id=filters["survey_id"])}
            surveys = {item["id"]: item for item in self.store.all(conn, "survey")}
            issues = self.store.all(conn, "improvement_issue")
        all_candidates = [observation_view(c, schemas.get(c["schema_id"]), conversations.get(c["conversation_id"], {}).get("messages", [])) for c in all_candidates]
        selected = sorted(filter_candidates(all_candidates, **filters), key=_sort_key, reverse=True)
        review_candidates = filter_candidates(all_candidates, **{**filters, "status": None})
        collected = [conversation for conversation in conversations.values()
                     if (not filters["survey_id"] or conversation["survey_id"] == filters["survey_id"])
                     and (not filters["schema_id"] or conversation["schema_id"] == filters["schema_id"])
                     and _within_date(conversation, filters)]

        def breakdown(key, fallback):
            buckets = defaultdict(list)
            for candidate in selected:
                label = candidate.get(key)
                if key == "location":
                    label = analysis_location(candidate)
                buckets[label or fallback].append(candidate)
            return [{"label": label, "count": len(items), "conversations": len({item["conversation_id"] for item in items})}
                    for label, items in sorted(buckets.items(), key=lambda pair: (-len(pair[1]), pair[0]))]

        timeline = defaultdict(list)
        invalid_dates = 0
        for candidate in selected:
            day = _local_day(candidate.get("created_at"))
            if day is None:
                invalid_dates += 1
                continue
            if granularity == "week":
                day -= timedelta(days=day.weekday())
            timeline[day.isoformat()].append(candidate)

        buckets = defaultdict(list)
        for candidate in selected:
            buckets[_group_id(group_key(candidate))].append(candidate)
        groups = []
        for key_id, items in buckets.items():
            first = items[0]
            key = group_key(first)
            schema = schemas.get(first["schema_id"], {})
            field = next((field for field in schema.get("fields", []) if field["id"] == first["item_id"]), {})
            quotes = [evidence for candidate in items for evidence in _evidence(candidate, conversations)]
            groups.append({"id": key_id, "key": key, **key, "survey_title": surveys.get(key["survey_id"], {}).get("title", "調査不明"),
                           "schema_version": schema.get("version", first.get("schema_version")),
                           "item_label": field.get("label", first["item_id"]), "opinion_count": len(items),
                           "conversation_count": len({item["conversation_id"] for item in items}),
                           "grouping_kind": "location_label" if key["location"] else "missing_location",
                           "original_locations": sorted({(item.get("location") or "").strip() for item in items if (item.get("location") or "").strip()}),
                           "reviewed_location_labels": sorted({item["location_label"] for item in items if item.get("location_label")}),
                           "grouping_note": ("担当者の共通場所ラベル、未設定時は元の場所表記でまとめている。同一原因の課題と自動判定した結果ではない。"
                                             if key["location"] else "場所不明の意見一覧。同じ物理的な場所に届いた声とは扱わない。"),
                           "candidate_ids": [item["id"] for item in items], "representative_quotes": quotes[:3],
                           "latest_at": max((item.get("created_at", "") for item in items), default=None),
                           "sentiments": dict(Counter(item.get("sentiment", "neutral") for item in items)),
                           "improvement_issue_ids": [issue["id"] for issue in issues if issue.get("group_key") == key]})
        groups.sort(key=lambda group: (-group["conversation_count"], -group["opinion_count"], group["id"]))

        proposals = defaultdict(list)
        for candidate in selected:
            suggested = (candidate.get("suggested_category") or "").strip()
            if suggested:
                proposals[(candidate["survey_id"], candidate["schema_id"], suggested)].append(candidate)
        category_proposals = []
        for (survey_id, schema_id, suggested), items in proposals.items():
            category_proposals.append({"survey_id": survey_id, "schema_id": schema_id,
                                       "schema_version": schemas.get(schema_id, {}).get("version", items[0].get("schema_version")),
                                       "suggested_category": suggested, "opinion_count": len(items),
                                       "conversation_count": len({item["conversation_id"] for item in items}),
                                       "candidate_ids": [item["id"] for item in items]})
        category_proposals.sort(key=lambda item: (-item["opinion_count"], item["suggested_category"]))

        schema_ids = sorted({candidate["schema_id"] for candidate in selected})
        selected_issues = [issue for issue in issues
                           if not filters["survey_id"] or issue.get("survey_id") == filters["survey_id"]]
        return {"filters": {**filters, "timezone": "Asia/Tokyo", "date_basis": "candidate.created_at"},
                "summary": _counts(selected), "review_totals": _counts(review_candidates),
                "collection": {"conversations": len(collected), "date_basis": "conversation.created_at",
                               "note": "調査・スキーマ・期間に一致する収集会話数。意見の分類・場所・評価・確認状態では絞り込まない。"},
                "by_category": breakdown("category", "分類不明"), "by_location": breakdown("location", "場所未確認"),
                "by_sentiment": breakdown("sentiment", "neutral"),
                "granularity": granularity, "timeline": [{"period": period, **{key: value for key, value in _counts(items).items() if key in ("opinions", "conversations")}}
                                                            for period, items in sorted(timeline.items())],
                "timeline_note": "意見の作成日（日本時間）。週は月曜始まり。意見0件の日・週は省略。来訪日や確認日は推定しない。",
                "invalid_timestamp_candidates": invalid_dates,
                "groups": groups, "repeated_groups": [group for group in groups if group["location"] is not None and group["conversation_count"] >= 2],
                "location_quality": {"with_location_label": sum(group["opinion_count"] for group in groups if group["location"] is not None),
                                     "missing_location": sum(group["opinion_count"] for group in groups if group["location"] is None),
                                     "note": "場所の表記有無であり、実際の位置を地理的に確認した件数ではない。場所不明の意見は同じ場所の繰り返しから除外する。"},
                "category_proposals": category_proposals,
                "candidates": [{**candidate, "source_evidence": _evidence(candidate, conversations),
                                "review_url": _review_url(candidate)} for candidate in selected],
                "tendency": self._tendency(selected, filters),
                "schema_scope": {"schema_ids": schema_ids, "crosses_versions": len(schema_ids) > 1,
                                 "notes": "分類別の概要件数は同名分類を足し合わせる。課題グループは調査・スキーマ・項目を分離し、分類提案は調査・スキーマを分離する。異なる版の分類の意味が同じとは判定していない。"},
                "grouping_note": "同じ調査・スキーマ版・項目・分類・分析用場所の意見をまとめる。場所は担当者が確認した共通ラベルを優先し、未設定なら元の表記を使う。意味を推測して表記揺れを統合しない。場所不明は同じ場所の繰り返しに含めず、複数意見を一つの改善検討へ統合しない。",
                "issues": sorted(selected_issues, key=lambda issue: issue["updated_at"], reverse=True)}

    @staticmethod
    def _tendency(candidates, filters):
        dated = [(candidate, _local_day(candidate.get("created_at"))) for candidate in candidates]
        dated = [(candidate, day) for candidate, day in dated if day is not None]
        end = _date(filters.get("date_to"), "終了日") or max((day for _, day in dated), default=datetime.now(JST).date())
        current_start = date.fromordinal(max(1, end.toordinal() - 6))
        previous_start = date.fromordinal(max(1, end.toordinal() - 13))
        previous_end = date.fromordinal(max(1, end.toordinal() - 7))
        topics = defaultdict(lambda: [0, 0])
        for candidate, day in dated:
            if current_start <= day <= end:
                topics[candidate["category"]][0] += 1
            elif previous_start <= day <= previous_end:
                topics[candidate["category"]][1] += 1
        first = _date(filters.get("date_from"), "開始日")
        truncated = (first is not None and first > previous_start) or end.toordinal() <= 13
        return {"window_days": 7, "current_start": current_start.isoformat(), "current_end": end.isoformat(),
                "previous_start": previous_start.isoformat(), "previous_end": previous_end.isoformat(),
                "comparison_truncated_by_filter": truncated,
                "topics": [{"category": category, "current_count": counts[0], "previous_count": counts[1], "change": counts[0] - counts[1]}
                           for category, counts in sorted(topics.items(), key=lambda pair: (-(pair[1][0] - pair[1][1]), pair[0]))],
                "note": ("選択期間が比較窓を一部除外するため、増減比較は不完全。" if truncated else "")
                        + "選択条件内の件数を同じ7日幅で比較。終点は指定終了日または対象の最新作成日。収集量の変化や標本差を補正した地域全体の増減ではない。"}

    def _assignee(self, conn, actor, account_id):
        if account_id is None:
            return None
        if actor is None:
            raise ServiceError(422, "担当者の指定には職員ログインが必要です")
        row = conn.execute(
            "SELECT a.display_name FROM staff_accounts a JOIN staff_memberships m ON m.account_id=a.id "
            "WHERE m.account_id=%s AND m.facility_id=%s AND m.active",
            (account_id, actor.facility_id),
        ).fetchone()
        if not row:
            raise ServiceError(422, "この施設の有効な職員を選んでください")
        return row["display_name"]

    def create_issue(self, data, actor=None):
        values = IssueCreate.model_validate(data).model_dump()
        with self.store.transaction() as conn:
            candidates = [self.store.get(conn, "candidate", item_id) for item_id in values["candidate_ids"]]
            if any(candidate is None for candidate in candidates):
                raise ServiceError(404, "選択した意見が見つかりません")
            for index, candidate in enumerate(candidates):
                schema = self.store.get(conn, "schema", candidate["schema_id"])
                conversation = self.store.get(conn, "conversation", candidate["conversation_id"])
                candidates[index] = observation_view(candidate, schema, (conversation or {}).get("messages", []))
            if any(not eligible(candidate) for candidate in candidates):
                raise ServiceError(422, "根拠を使える申告を選んでください。保留・除外した声は登録できません")
            key = group_key(candidates[0])
            if any(group_key(candidate) != key for candidate in candidates):
                raise ServiceError(422, "異なる調査・スキーマ・項目・分類・場所を一つの改善検討へ自動統合できません")
            if key["location"] is None and len(candidates) > 1:
                raise ServiceError(422, "場所不明の複数意見を同じ場所の改善検討へまとめることはできません。個別に登録するか、原文で場所を確認してください")
            stamp = now()
            assignee_name = self._assignee(conn, actor, values["assignee_id"])
            actor_fields = {"actor_id": actor.id, "actor_display_name": actor.display_name} if actor else {}
            snapshots = [{field: deepcopy(candidate.get(field)) for field in (
                "id", "conversation_id", "survey_id", "schema_id", "schema_version", "item_id", "category", "location", "location_label",
                "summary", "value", "sentiment", "status", "revision", "created_at", "evidence", "origin", "aggregation_status", "human_review", "review_reasons")}
                         for candidate in candidates]
            issue = {"id": identifier("issue"), "title": values["title"], "status": values["status"], "note": values["note"],
                     "survey_id": key["survey_id"], "group_key": key, "candidate_ids": values["candidate_ids"],
                     "source_snapshots": snapshots, "revision": 1, "created_at": stamp, "updated_at": stamp,
                     "assignee_id": values["assignee_id"], "assignee_name": assignee_name,
                     "history": [{"id": identifier("issue_event"), "created_at": stamp, "action": "created", "note": values["note"],
                                  **actor_fields, "before": None, "after": {"title": values["title"], "status": values["status"],
                                  "note": values["note"], "assignee_id": values["assignee_id"]}}]}
            self.store.put(conn, "improvement_issue", issue)
        return self.get_issue(issue["id"])

    def update_issue(self, issue_id, data, actor=None):
        values = IssueUpdate.model_validate(data).model_dump(exclude_unset=True)
        with self.store.transaction() as conn:
            issue = self.store.get(conn, "improvement_issue", issue_id)
            if issue is None:
                raise ServiceError(404, "改善検討が見つかりません")
            if issue["revision"] != values["expected_revision"]:
                raise ServiceError(409, "改善検討が更新されています。再読み込みしてください")
            fields = ("title", "status", "note", "assignee_id")
            before = {key: issue.get(key) for key in fields}
            if "assignee_id" in values:
                issue["assignee_name"] = self._assignee(conn, actor, values["assignee_id"])
            for field in fields:
                if field in values:
                    issue[field] = values[field]
            issue["revision"] += 1
            issue["updated_at"] = now()
            actor_fields = {"actor_id": actor.id, "actor_display_name": actor.display_name} if actor else {}
            issue["history"].append({"id": identifier("issue_event"), "created_at": issue["updated_at"], "action": "updated",
                                     "note": values.get("note", ""), "before": before, **actor_fields,
                                     "after": {key: issue.get(key) for key in fields}})
            self.store.put(conn, "improvement_issue", issue)
        return self.get_issue(issue_id)

    def list_issues(self, survey_id=None):
        with self.store.connection() as conn:
            issues = self.store.select(conn, "improvement_issue", survey_id=survey_id)
        return sorted([issue for issue in issues if not survey_id or issue["survey_id"] == survey_id],
                      key=lambda issue: issue["updated_at"], reverse=True)

    def get_issue(self, issue_id):
        with self.store.connection() as conn:
            issue = self.store.get(conn, "improvement_issue", issue_id)
            if issue is None:
                raise ServiceError(404, "改善検討が見つかりません")
            candidates = [self.store.get(conn, "candidate", item_id) for item_id in issue["candidate_ids"]]
            conversations = {item["id"]: item for item in self.store.select(conn, "conversation", survey_id=issue["survey_id"])}
            schemas = {sid: self.store.get(conn, "schema", sid) for sid in {c["schema_id"] for c in candidates if c}}
            candidates = [observation_view(item, schemas.get(item["schema_id"]),
                            conversations.get(item["conversation_id"], {}).get("messages", [])) if item else None
                          for item in candidates]
        snapshots = {item["id"]: item for item in issue["source_snapshots"]}
        changes = []
        for item_id, candidate in zip(issue["candidate_ids"], candidates):
            reasons = []
            if candidate is None:
                reasons.append("元の意見が見つかりません")
            else:
                if candidate["status"] in ("on_hold", "rejected") or candidate.get("aggregation_status") in ("held", "excluded"):
                    reasons.append("元の意見は現在、集計対象外または保留です")
                if group_key(candidate) != issue["group_key"]:
                    reasons.append("元の意見の分類・場所・項目が登録時から変わっています")
                if candidate.get("revision") != snapshots[item_id].get("revision"):
                    reasons.append("元の意見が登録後に更新されています")
            if reasons:
                changes.append({"candidate_id": item_id, "reasons": reasons})
        present = [candidate for candidate in candidates if candidate is not None]
        warnings = ["元の意見に更新または確認状態の変更があります。登録時の参照は保持しています。"] if changes else []
        if issue["group_key"]["location"] is None:
            warnings.append("登録時の場所は不明です。同じ地点で発生した課題とは確認されていません。")
        return {**issue, "source_candidates": present,
                "source_evidence": [evidence for candidate in present for evidence in _evidence(candidate, conversations)],
                "source_changes": changes,
                "warnings": warnings}
