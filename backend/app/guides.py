"""Facility guide revisions and a scoped catalog of operator-approved VRMs."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import os
from pathlib import Path
import struct
from typing import Literal
from urllib.parse import quote, urlencode

from pydantic import Field, ValidationError, model_validator
from psycopg.types.json import Jsonb

from .characters import CharacterDraft, CharacterProfile, GuideId, GuidePresentation, load_character_profile
from .model_policy import MODEL_POLICIES, VISITOR_DIALOGUE_MODELS, VISITOR_REASONING_EFFORTS
from .models import StrictModel

_MAX_ASSET_BYTES = 50 * 1024**2


_DIALOGUE_MODEL_LABELS = {"gpt-6-luna": "GPT-6 Luna", "gpt-6.2-sol": "GPT-6.2 Sol"}


def _visitor_efforts(model):
    return [effort for effort in VISITOR_REASONING_EFFORTS if effort in MODEL_POLICIES[model]["reasoning"]]


class VisitorDialogueSettings(StrictModel):
    model: str
    reasoning_effort: str

    @model_validator(mode="after")
    def compatible_reasoning(self):
        if self.model not in VISITOR_DIALOGUE_MODELS:
            raise ValueError("対話モデルは Luna または Sol を選んでください。")
        if self.reasoning_effort not in _visitor_efforts(self.model):
            raise ValueError("選んだ対話モデルに対応する推論強度を指定してください。")
        return self


class GuideUpdate(StrictModel):
    expected_revision: int = Field(ge=0)
    profile: CharacterDraft
    presentation: GuidePresentation
    dialogue_settings: VisitorDialogueSettings | None = None
    knowledge_search: Literal["hybrid", "agentic"] | None = None


class GuideAsset(StrictModel):
    id: GuideId
    label: str = Field(min_length=1, max_length=100)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    facility_ids: list[str] = Field(min_length=1, max_length=100)


class GuideAssetManifest(StrictModel):
    assets: list[GuideAsset] = Field(max_length=40)


@lru_cache(maxsize=100)
def _asset_matches(path, digest, stat_identity):
    try:
        with path.open("rb") as asset:
            expected_length = stat_identity[0]
            if expected_length < 20 or expected_length > _MAX_ASSET_BYTES:
                return False
            magic, version, length = struct.unpack("<4sII", asset.read(12))
            if (magic, version, length) != (b"glTF", 2, expected_length):
                return False
            asset.seek(0)
            return hashlib.file_digest(asset, "sha256").hexdigest() == digest
    except (OSError, struct.error):
        return False


class GuideAssets:
    def __init__(self, directory=None):
        value = directory if directory is not None else os.getenv("RDP_GUIDE_ASSET_DIR")
        self.root = None
        self.items = {}
        if not value:
            return
        try:
            self.root = Path(value).resolve(strict=True)
            manifest = (self.root / "manifest.json").resolve(strict=True)
            if not manifest.is_relative_to(self.root):
                return
            with manifest.open("rb") as source:
                content = source.read(65537)
            if len(content) > 65536:
                return
            items = GuideAssetManifest.model_validate_json(content).assets
        except (OSError, RuntimeError, ValidationError):
            return
        if len({item.id for item in items}) == len(items):
            self.items = {item.id: item for item in items}

    def file(self, facility_id, asset_id, *, expected_digest=None):
        item = self.items.get(asset_id)
        if item is None or facility_id not in item.facility_ids:
            return None
        digest = item.sha256.lower()
        if expected_digest is not None and digest != expected_digest:
            return None
        try:
            file = (self.root / f"{item.id}.vrm").resolve(strict=True)
            if not file.is_relative_to(self.root) or not file.is_file():
                return None
            info = file.stat()
        except (OSError, RuntimeError):
            return None
        identity = (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
        return file if _asset_matches(file, digest, identity) else None

    def digest(self, facility_id, asset_id):
        return self.items[asset_id].sha256.lower() if self.file(facility_id, asset_id) else None

    def list_for(self, facility_id):
        return [{"id": asset.id, "label": asset.label} for asset in self.items.values()
                if self.file(facility_id, asset.id) is not None]


def _presentation_without_digest(presentation):
    return GuidePresentation.model_validate(
        {key: value for key, value in presentation.items() if key != "asset_sha256"})


def public_character(profile, opening, presentation=None, *, survey_id, conversation_id=None):
    value = {"display_name": profile.display_name, "opening_text": opening}
    if presentation is not None:
        selection = _presentation_without_digest(presentation)
        display = selection.model_dump(exclude={"asset_id"})
        if selection.asset_id:
            route = (f"/api/visitor/surveys/{quote(survey_id, safe='')}"
                     f"/guide-assets/{quote(selection.asset_id, safe='')}")
            display["asset_url"] = f"{route}?{urlencode({'conversation_id': conversation_id})}" if conversation_id else route
        value["presentation"] = display
    return value


class FacilityGuides:
    def __init__(self, store, assets, *, dialogue_supported=False, knowledge_search_default=None):
        self.store = store
        self.assets = assets
        self.dialogue_supported = dialogue_supported
        self.knowledge_search_default = knowledge_search_default

    @staticmethod
    def _version(row):
        result = {key: row[key] for key in ("facility_id", "revision", "profile", "presentation", "updated_at")}
        result["profile"] = CharacterProfile.model_validate(result["profile"]).model_dump(exclude={"visual_ref", "voice_ref"})
        result["presentation"] = _presentation_without_digest(result["presentation"]).model_dump()
        settings = row.get("dialogue_settings")
        result["dialogue_settings"] = VisitorDialogueSettings.model_validate(settings).model_dump() if settings is not None else None
        result["knowledge_search"] = row.get("knowledge_search")
        return result

    @staticmethod
    def _default(facility_id):
        return {"facility_id": facility_id, "revision": 0,
                "profile": load_character_profile().model_dump(exclude={"visual_ref", "voice_ref"}),
                "presentation": GuidePresentation().model_dump(), "dialogue_settings": None, "knowledge_search": None,
                "updated_at": None}

    def _with_catalog(self, identity, row):
        options = [{"model": model, "label": _DIALOGUE_MODEL_LABELS[model], "reasoning_efforts": _visitor_efforts(model)}
                   for model in VISITOR_DIALOGUE_MODELS] if self.dialogue_supported else []
        return {**row, "facility_name": identity.facility_name, "assets": self.assets.list_for(identity.facility_id),
                "dialogue_options": options, "knowledge_search_default": self.knowledge_search_default}

    def get(self, identity):
        with self.store.connection() as conn:
            record = self.store.current_guide(conn, identity.facility_id)
        row = self._version(record) if record else self._default(identity.facility_id)
        return self._with_catalog(identity, row)

    def versions(self, identity):
        with self.store.connection() as conn:
            rows = conn.execute("""
                SELECT facility_id, revision, profile, presentation, dialogue_settings, knowledge_search, updated_at
                FROM facility_guide_revisions
                WHERE facility_id = %s ORDER BY revision DESC LIMIT 30
            """, (identity.facility_id,)).fetchall()
        return {"versions": [self._version(row) for row in rows]}

    def update(self, identity, data):
        from .service import ServiceError
        from .staff_accounts import StaffAccounts

        facility_id = identity.facility_id
        presentation = data.presentation.model_dump()
        if data.presentation.asset_id:
            digest = self.assets.digest(facility_id, data.presentation.asset_id)
            if digest is None:
                raise ServiceError(422, "この施設で使用できる登録済みVRMを選んでください。")
            presentation["asset_sha256"] = digest
        with self.store.transaction() as conn:
            StaffAccounts._lock_facility(conn, facility_id)
            StaffAccounts._assert_admin(conn, identity)
            record = self.store.current_guide(conn, facility_id)
            current = self._version(record) if record else self._default(facility_id)
            if data.expected_revision != current["revision"]:
                raise ServiceError(409, "他の編集が保存されました。最新の設定を読み込んでから編集してください。")
            if data.dialogue_settings is not None and not self.dialogue_supported:
                raise ServiceError(409, "この起動では対話モデルを変更できません。起動設定を使います。")
            if data.knowledge_search is not None and self.knowledge_search_default is None:
                raise ServiceError(409, "この起動では検索方式を変更できません。起動設定を使います。")
            previous_draft = {key: value for key, value in current["profile"].items() if key != "version"}
            previous_presentation = current["presentation"].copy()
            if record and "asset_sha256" in record["presentation"]:
                previous_presentation["asset_sha256"] = record["presentation"]["asset_sha256"]
            dialogue_settings = current["dialogue_settings"]
            if "dialogue_settings" in data.model_fields_set:
                dialogue_settings = data.dialogue_settings.model_dump() if data.dialogue_settings is not None else None
            knowledge_search = (data.knowledge_search if "knowledge_search" in data.model_fields_set
                                else current["knowledge_search"])
            guide_changed = previous_draft != data.profile.model_dump() or previous_presentation != presentation
            settings_changed = (current["dialogue_settings"] != dialogue_settings
                                or current["knowledge_search"] != knowledge_search)
            if not guide_changed and not settings_changed:
                result = current
            else:
                revision = current["revision"] + 1
                profile = CharacterProfile(**data.profile.model_dump(), version=current["profile"]["version"] + int(guide_changed))
                row = conn.execute("""
                    INSERT INTO facility_guide_revisions
                        (facility_id, revision, profile, presentation, dialogue_settings, knowledge_search, actor_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING facility_id, revision, profile, presentation, dialogue_settings, knowledge_search, updated_at
                """, (facility_id, revision, Jsonb(profile.model_dump()), Jsonb(presentation),
                      Jsonb(dialogue_settings) if dialogue_settings is not None else None, knowledge_search, identity.id)).fetchone()
                conn.execute("""
                    INSERT INTO staff_access_audit (facility_id, actor_id, target_id, action, details)
                    VALUES (%s, %s, %s, 'visitor_guide_updated', %s)
                """, (facility_id, identity.id, identity.id, Jsonb({"revision": revision})))
                result = self._version(row)
        return self._with_catalog(identity, result)

    def visitor_asset(self, survey_id, asset_id, conversation_id=None):
        with self.store.connection() as conn:
            survey = self.store.get(conn, "survey", survey_id)
            if survey is None or not survey.get("active_schema_id"):
                return None
            facility_id = survey["facility_id"]
            if conversation_id:
                conversation = self.store.get(conn, "conversation", conversation_id)
                if conversation is None or conversation["survey_id"] != survey_id:
                    return None
                selection = conversation.get("guide_presentation")
            else:
                guide = self.store.current_guide(conn, facility_id)
                selection = guide["presentation"] if guide else None
            if not selection or selection.get("vrm_mode") != "asset" or selection.get("asset_id") != asset_id:
                return None
            digest = selection.get("asset_sha256")
            if not digest:
                return None
        return self.assets.file(facility_id, asset_id, expected_digest=digest)
