"""Facility guide publication, provenance and immutable visitor presentation."""
from copy import deepcopy
import hashlib
import json
import struct

from fastapi.testclient import TestClient

from backend.app.characters import SHIZUKU_PROFILE
from backend.app.guides import FacilityGuides, GuideAssets
from backend.app.main import create_app
from backend.app.pg_store import PostgresStore
from backend.app.prompts import FACILITY_DIALOGUE_PROMPT_VERSION
from backend.app.providers import DemoProvider
from backend.tests.test_staff_access import ORIGIN, PASSWORD, VISITOR, add_staff, client, login, survey


GUIDE = "/api/staff/visitor-guide"


def draft(saved, **identity_fields):
    profile = {key: value for key, value in saved["profile"].items() if key != "version"}
    profile.update(identity_fields)
    return {"expected_revision": saved["revision"], "profile": profile, "presentation": saved["presentation"]}


def configure_asset(tmp_path, monkeypatch, *, generator="demo-one"):
    payload = json.dumps({"asset": {"version": "2.0", "generator": generator}}).encode("utf-8")
    payload += b" " * (-len(payload) % 4)
    chunk = struct.pack("<I4s", len(payload), b"JSON") + payload
    vrm = struct.pack("<4sII", b"glTF", 2, 12 + len(chunk)) + chunk
    (tmp_path / "test-model.vrm").write_bytes(vrm)
    (tmp_path / "manifest.json").write_text(json.dumps({"assets": [
        {"id": "test-model", "label": "架空の試験モデル", "sha256": hashlib.sha256(vrm).hexdigest(),
         "facility_ids": ["park"]},
    ]}), encoding="utf-8")
    monkeypatch.setenv("RDP_GUIDE_ASSET_DIR", str(tmp_path))
    return vrm


class CapturingProvider(DemoProvider):
    def __init__(self):
        self.profile = None

    def reply(self, survey, schema, messages, knowledge_context=None, character_profile=None):
        self.profile = character_profile
        return super().reply(survey, schema, messages, knowledge_context, character_profile)


def test_facility_guide_admin_access_and_pinned_visitor_revision(postgres_dsn, tmp_path, monkeypatch):
    vrm = configure_asset(tmp_path, monkeypatch)
    store = PostgresStore(postgres_dsn)
    provider = CapturingProvider()
    try:
        add_staff(store, "park", "park-admin")
        add_staff(store, "museum", "museum-admin")
        app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True, provider=provider)
        with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49152)) as admin, \
                client(app) as other, client(app) as visitor, client(app) as previous, \
                client(app) as viewer, client(app) as editor:
            assert visitor.get(GUIDE).status_code == 401
            assert visitor.get(GUIDE + "/versions").status_code == 401
            login(admin, "park-admin")
            login(other, "museum-admin")
            for role in ("viewer", "editor"):
                created = admin.post("/api/staff/accounts", json={"username": f"park-{role}",
                    "display_name": f"試験 {role}", "password": PASSWORD, "role": role})
                assert created.status_code == 201, created.json()
            login(viewer, "park-viewer")
            login(editor, "park-editor")
            park, museum = survey(admin, "架空公園"), survey(other, "架空博物館")
            for staff in (viewer, editor):
                assert staff.get(GUIDE).status_code == 403
                assert staff.get(GUIDE + "/versions").status_code == 403
                assert staff.put(GUIDE, json={}).status_code == 403

            default = admin.get(GUIDE).json()
            assert default["revision"] == 0 and default["profile"]["id"] == SHIZUKU_PROFILE.id
            default_voice = {"speed": 1, "pitch": 0, "intonation": 1}
            assert default["presentation"]["voice_tuning"] == default_voice
            assert default["assets"] == [{"id": "test-model", "label": "架空の試験モデル"}]
            assert other.get(GUIDE).json()["assets"] == []
            first = draft(default, id="mizuki", display_name="みずき", opening_text="公園のご感想をうかがいます。",
                          fictional_memories=["物語の中で白い花を育てています。"])
            tuned_voice = {"speed": 0.85, "pitch": 0.07, "intonation": 1.15}
            first["presentation"] = {"background": "neutral", "voice_mode": "voicevox", "speaker_id": 3,
                                     "voice_tuning": tuned_voice, "vrm_mode": "asset", "asset_id": "test-model"}
            assert admin.put(GUIDE, json=first, headers={"X-RDP-CSRF": ""}).status_code == 403
            assert admin.put(GUIDE, json={**first, "facility_id": "museum"}).status_code == 422
            assert other.put(GUIDE, json=first).status_code == 422
            invalid = deepcopy(first)
            invalid["presentation"]["voice_mode"] = "browser"
            assert admin.put(GUIDE, json=invalid).status_code == 422
            invalid = deepcopy(first)
            invalid["presentation"]["voice_tuning"]["pitch"] = 0.11
            assert admin.put(GUIDE, json=invalid).status_code == 422

            accepted = admin.put(GUIDE, json=first)
            assert accepted.status_code == 200, accepted.json()
            version_one = accepted.json()
            assert version_one["revision"] == 1 and version_one["profile"]["version"] == 2
            assert version_one["presentation"]["voice_tuning"] == tuned_voice
            assert admin.put(GUIDE, json=first).status_code == 409
            assert other.get(GUIDE).json()["revision"] == 0

            public = {item["id"]: visitor.get("/api/visitor/surveys/" + item["id"]).json()["character"]
                      for item in (park, museum)}
            assert public[museum["id"]]["display_name"] == SHIZUKU_PROFILE.display_name
            assert public[park["id"]]["display_name"] == first["profile"]["display_name"]
            assert set(public[park["id"]]) == {"display_name", "opening_text", "presentation"}
            assert public[park["id"]]["presentation"]["voice_tuning"] == tuned_voice
            url = public[park["id"]]["presentation"]["asset_url"]
            assert visitor.get(url).content == vrm
            assert visitor.get(url.replace(park["id"], museum["id"])).status_code == 404
            assert visitor.get(url + "?conversation_id=other").status_code == 404

            session = previous.post("/api/visitor/conversations", headers=VISITOR, json={"survey_id": park["id"]}).json()
            assert session["character"]["opening_text"] == first["profile"]["opening_text"]
            assert session["messages"][0]["text"] == first["profile"]["opening_text"]
            assert "guide_revision" not in session and "character_profile" not in session
            pinned_url = session["character"]["presentation"]["asset_url"]
            assert previous.get(pinned_url).content == vrm
            assert visitor.get(pinned_url).status_code == 404
            assert "asset_sha256" not in version_one["presentation"]
            assert "asset_sha256" not in session["character"]["presentation"]

            second = draft(version_one, id="aoi", display_name="あおい", opening_text=None)
            second["presentation"] = {"background": "coastal", "voice_mode": "browser", "speaker_id": None,
                                      "vrm_mode": "guide", "asset_id": None}
            changed = admin.put(GUIDE, json=second).json()
            assert changed["revision"] == 2 and changed["profile"]["version"] == 3
            assert changed["presentation"]["voice_tuning"] == default_voice
            # Rows saved before tuning was introduced receive defaults on read
            # without the next unchanged save producing another revision.
            with store.transaction() as conn:
                conn.execute("""UPDATE facility_guide_revisions SET presentation = presentation - 'voice_tuning'
                    WHERE facility_id = 'park' AND revision = 2""")
            assert admin.get(GUIDE).json()["presentation"]["voice_tuning"] == default_voice
            assert admin.put(GUIDE, json=draft(changed)).json()["revision"] == 2  # no-op
            versions = admin.get(GUIDE + "/versions").json()["versions"]
            assert [(v["revision"], v["presentation"]["voice_tuning"]) for v in versions] == [
                (2, default_voice), (1, tuned_voice),
            ]
            assert other.get(GUIDE + "/versions").json() == {"versions": []}
            assert visitor.get(url).status_code == 404
            assert previous.get(pinned_url).content == vrm

            replied = previous.post("/api/visitor/conversations/" + session["id"] + "/messages",
                                    headers=VISITOR, json={"text": "みずきは何が好きですか？"}).json()
            assert replied["character"] == session["character"]
            assert replied["character"]["presentation"]["voice_tuning"] == tuned_voice
            assert provider.profile.display_name == "みずき"
            assert provider.profile.version == 2
            assert provider.profile.fictional_memories[0] in replied["messages"][-1]["text"]
            fresh = visitor.post("/api/visitor/conversations", headers=VISITOR, json={"survey_id": park["id"]}).json()
            assert fresh["character"]["display_name"] == "あおい"
            assert fresh["character"]["presentation"]["voice_mode"] == "browser"
            assert fresh["character"]["presentation"]["voice_tuning"] == default_voice
            assert fresh["character"]["presentation"]["vrm_mode"] == "guide"
            assert "asset_url" not in fresh["character"]["presentation"]

            # A registered revision cannot return a model replaced on disk.
            (tmp_path / "test-model.vrm").write_bytes(b"fake")
            assert previous.get(pinned_url).status_code == 404
            replacement = configure_asset(tmp_path, monkeypatch, generator="demo-two")
            refreshed_asset_catalog = GuideAssets(tmp_path)
            assert refreshed_asset_catalog.file("park", "test-model").read_bytes() == replacement
            assert FacilityGuides(store, refreshed_asset_catalog).visitor_asset(
                park["id"], "test-model", session["id"]) is None

            with store.connection() as conn:
                snapshot = store.get(conn, "conversation", session["id"])
                assert snapshot["guide_revision"] == 1
                assert snapshot["guide_presentation"]["asset_sha256"] == hashlib.sha256(vrm).hexdigest()
                assert snapshot["character_prompt_version"] == FACILITY_DIALOGUE_PROMPT_VERSION
                assert conn.execute("""SELECT details FROM staff_access_audit
                    WHERE action='visitor_guide_updated' AND facility_id='park' ORDER BY id""").fetchall() == [
                    {"details": {"revision": 1}}, {"details": {"revision": 2}},
                ]
    finally:
        store.close()


def test_legacy_sqlite_has_no_guide_management(tmp_path):
    app = create_app(db_path=tmp_path / "demo.sqlite3", ai_mode="demo", generation_enabled=False)
    with TestClient(app) as browser:
        assert browser.get(GUIDE).status_code == 404
        assert browser.put(GUIDE, json={}).status_code in (404, 405)


def test_dialogue_settings_are_scoped_validated_and_revisioned(postgres_dsn):
    store = PostgresStore(postgres_dsn)
    try:
        add_staff(store, "park", "park-admin")
        add_staff(store, "museum", "museum-admin")
        app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True, provider=DemoProvider())
        with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49152)) as admin, client(app) as other, client(app) as visitor:
            login(admin, "park-admin")
            login(other, "museum-admin")
            park = survey(admin, "架空公園")
            initial = admin.get(GUIDE).json()
            assert initial["dialogue_settings"] is None
            assert initial["knowledge_search_default"] is None
            assert admin.put(GUIDE, json={**draft(initial), "knowledge_search": "agentic"}).status_code == 409
            assert initial["dialogue_options"] == [
                {"model": "gpt-6-luna", "label": "GPT-6 Luna", "reasoning_efforts": ["none", "low", "medium", "high"]},
                {"model": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "reasoning_efforts": ["low", "medium", "high"]},
            ]
            for invalid in (
                {"model": "gpt-6.2-sol", "reasoning_effort": "none"},
                {"model": "gpt-6-luna", "reasoning_effort": "max"},
                {"model": "other-model", "reasoning_effort": "low"},
                {"model": "gpt-6-luna", "reasoning_effort": "low", "base_url": "https://example.invalid"},
            ):
                assert admin.put(GUIDE, json={**draft(initial), "dialogue_settings": invalid}).status_code == 422

            settings = {"model": "gpt-6-luna", "reasoning_effort": "none"}
            change = {**draft(initial), "dialogue_settings": settings}
            result = admin.put(GUIDE, json=change)
            assert result.status_code == 200, result.json()
            saved = result.json()
            assert saved["dialogue_settings"] == settings and saved["revision"] == 1
            assert saved["profile"]["version"] == initial["profile"]["version"]
            assert admin.put(GUIDE, json=change).status_code == 409
            assert admin.put(GUIDE, json={**draft(saved), "dialogue_settings": settings}).json()["revision"] == 1
            assert other.get(GUIDE).json()["dialogue_settings"] is None
            public = visitor.get("/api/visitor/surveys/" + park["id"]).json()
            assert "dialogue_settings" not in public and "dialogue_settings" not in public["character"]

            # An older client editing the persona without the new field keeps the selection.
            renamed = admin.put(GUIDE, json=draft(saved, display_name="案内役")).json()
            assert renamed["dialogue_settings"] == settings and renamed["revision"] == 2
            inherited = admin.put(GUIDE, json={**draft(renamed), "dialogue_settings": None}).json()
            assert inherited["dialogue_settings"] is None and inherited["revision"] == 3
            assert [v["dialogue_settings"] for v in admin.get(GUIDE + "/versions").json()["versions"]] == [None, settings, settings]
            assert admin.put(GUIDE, json={**draft(inherited), "dialogue_settings": settings}).status_code == 200

        unsupported = create_app(database_url=postgres_dsn, ai_mode="llm", generation_enabled=False, provider=DemoProvider())
        with client(unsupported) as admin:
            login(admin, "park-admin")
            saved = admin.get(GUIDE).json()
            assert saved["dialogue_settings"] == settings and saved["dialogue_options"] == []
            assert admin.put(GUIDE, json={**draft(saved), "dialogue_settings": settings}).status_code == 409
            renamed = admin.put(GUIDE, json=draft(saved, display_name="別の案内役")).json()
            assert renamed["dialogue_settings"] == settings
            assert admin.put(GUIDE, json={**draft(renamed), "dialogue_settings": None}).json()["dialogue_settings"] is None
    finally:
        store.close()
