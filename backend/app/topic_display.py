"""Versioned category presentation for staff, independent of stored opinions."""
from __future__ import annotations

import hashlib
import json
from psycopg.types.json import Jsonb
from pydantic import Field, field_validator

from .models import TOPIC_ICONS, SchemaProposal, StrictModel, TopicIcon
from .service import ServiceError
from .staff_accounts import StaffAccounts


class TopicDisplayEntry(StrictModel):
    id: str = Field(pattern=r"^category_[0-9a-f]{64}$")
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    icon: TopicIcon = "default"
    inherit_icon: bool = False

    @field_validator("display_name")
    @classmethod
    def clean_display_name(cls, value):
        if value is not None and not value.strip():
            raise ValueError("表示名は空白だけにはできません")
        return value.strip() if value is not None else None


class TopicDisplayUpdate(StrictModel):
    expected_revision: int = Field(ge=0)
    categories: list[TopicDisplayEntry] = Field(max_length=100)


def category_id(schema_id, category):
    # Legacy schemas store only the original category string. Scope its ID to
    # the immutable schema and keep any staff display name out of this key.
    key = json.dumps((schema_id, category), ensure_ascii=False, separators=(",", ":"))
    return "category_" + hashlib.sha256(key.encode()).hexdigest()


def _survey(store, conn, survey_id, facility_id):
    survey = store.get(conn, "survey", survey_id)
    if survey is None or survey["facility_id"] != facility_id:
        raise ServiceError(404, "対象の調査が見つかりません。")
    return survey


def _suggestions(schema):
    return {category_id(schema["id"], item["category"]): item["icon"]
            for item in SchemaProposal.safe_icon_suggestions(schema.get("category_icons"), schema["categories"])
            if item["icon"] != "default"}


def _schema_view(schema, survey, saved):
    categories = []
    overrides = saved["categories"] if saved else {}
    suggestions = _suggestions(schema)
    generated_source = "ai" if schema.get("origin") == "llm" else "demo"
    for category in schema["categories"]:
        identifier = category_id(schema["id"], category)
        override = overrides.get(identifier, {})
        suggestion = suggestions.get(identifier)
        icon = override.get("icon")
        manual_icon = isinstance(icon, str) and icon in TOPIC_ICONS and icon != (suggestion or "default")
        categories.append({"id": identifier, "category": category,
                           "display_name": override.get("display_name"),
                           "icon": icon if manual_icon else suggestion or "default",
                           "icon_source": "manual" if manual_icon else generated_source if suggestion else "default",
                           "suggested_icon": suggestion})
    return {
        "schema_id": schema["id"], "schema_version": schema["version"],
        "active": schema["id"] == survey.get("active_schema_id"),
        "revision": saved["revision"] if saved else 0, "updated_at": saved["updated_at"] if saved else None,
        "categories": categories,
    }


class TopicDisplay:
    def __init__(self, store):
        self.store = store

    def get(self, identity, survey_id, schema_id=None):
        with self.store.connection() as conn:
            survey = _survey(self.store, conn, survey_id, identity.facility_id)
            if schema_id is None:
                schemas = self.store.select(conn, "schema", survey_id=survey_id)
            else:
                schema = self.store.get(conn, "schema", schema_id)
                if schema is None or schema["survey_id"] != survey_id:
                    raise ServiceError(404, "対象の設定版が見つかりません。")
                schemas = [schema]
            saved = {row["schema_id"]: row for row in conn.execute("""
                SELECT DISTINCT ON (schema_id) schema_id, revision, categories, updated_at
                FROM topic_display_revisions WHERE survey_id = %s AND facility_id = %s
                ORDER BY schema_id, revision DESC
            """, (survey_id, identity.facility_id))}
        views = [_schema_view(schema, survey, saved.get(schema["id"])) for schema in schemas if schema["status"] != "draft"]
        views.sort(key=lambda item: (not item["active"], -item["schema_version"]))
        return {"survey_id": survey_id, "schemas": views}

    def update(self, identity, schema_id, data):
        facility_id = identity.facility_id
        with self.store.transaction() as conn:
            StaffAccounts._lock_facility(conn, facility_id)
            StaffAccounts._assert_admin(conn, identity)
            schema = self.store.get(conn, "schema", schema_id)
            if schema is None:
                raise ServiceError(404, "対象の設定版が見つかりません。")
            survey = _survey(self.store, conn, schema["survey_id"], facility_id)
            if schema["status"] == "draft":
                raise ServiceError(422, "確定した設定版を選んでください。")
            saved = conn.execute("""
                SELECT revision, categories, updated_at FROM topic_display_revisions
                WHERE schema_id = %s AND survey_id = %s AND facility_id = %s ORDER BY revision DESC LIMIT 1
            """, (schema_id, survey["id"], facility_id)).fetchone()
            current = saved["revision"] if saved else 0
            if data.expected_revision != current:
                raise ServiceError(409, "他の編集が保存されました。最新の設定を読み込んでから編集してください。")
            identifiers = [entry.id for entry in data.categories]
            allowed = {category_id(schema_id, name) for name in schema["categories"]}
            if len(identifiers) != len(set(identifiers)) or not allowed.issuperset(identifiers):
                raise ServiceError(422, "この設定版の分類を重複せずに指定してください。")
            suggestions = _suggestions(schema)
            previous = saved["categories"] if saved else {}
            overrides = {}
            for entry in data.categories:
                default = suggestions.get(entry.id, "default")
                icon = default if entry.inherit_icon else entry.icon
                if entry.display_name is None and icon == default:
                    continue
                record = {"display_name": entry.display_name}
                # A legacy name-only row may contain the old explicit standard icon.
                old_icon = previous.get(entry.id, {}).get("icon")
                if icon != default or default == old_icon == "default" and not entry.inherit_icon:
                    record["icon"] = icon
                overrides[entry.id] = record
            if overrides == previous:
                return _schema_view(schema, survey, saved)
            row = conn.execute("""
                INSERT INTO topic_display_revisions (schema_id, survey_id, facility_id, revision, categories, actor_id)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING revision, categories, updated_at
            """, (schema_id, survey["id"], facility_id, current + 1, Jsonb(overrides), identity.id)).fetchone()
            conn.execute("""
                INSERT INTO staff_access_audit (facility_id, actor_id, target_id, action, details)
                VALUES (%s, %s, %s, 'topic_display_updated', %s)
            """, (facility_id, identity.id, identity.id,
                  Jsonb({"survey_id": survey["id"], "schema_id": schema_id, "revision": row["revision"]})))
        return _schema_view(schema, survey, row)
