from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.pg_store import PostgresStore
from backend.tests.test_staff_access import PASSWORD, add_staff, browsers, login, survey


DISPLAY = "/api/staff/topic-display"


def test_topic_display_scoped_revisions_leave_existing_feedback_untouched(postgres_dsn):
    store = PostgresStore(postgres_dsn)
    try:
        add_staff(store, "park", "park-admin")
        add_staff(store, "museum", "museum-admin")
        app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True)
        with browsers(app) as (admin, outsider, staff):
            assert staff.get(DISPLAY, params={"survey_id": "park"}).status_code == 401
            login(admin, "park-admin")
            login(outsider, "museum-admin")
            park, museum = survey(admin, "架空公園"), survey(outsider, "架空博物館")
            same_facility = survey(admin, "架空の別調査")
            first_url = f"{DISPLAY}/{park['active_schema_id']}"
            params = {"survey_id": park["id"]}
            assert admin.get(DISPLAY).status_code == 422
            assert outsider.get(DISPLAY, params=params).status_code == 404
            assert outsider.put(first_url, json={}).status_code == 404
            assert admin.get(DISPLAY, params={**params, "schema_id": museum["active_schema_id"]}).status_code == 404
            assert admin.get(DISPLAY, params={**params, "schema_id": same_facility["active_schema_id"]}).status_code == 404

            initial = admin.get(DISPLAY, params=params).json()["schemas"][0]
            assert initial["active"] and initial["schema_version"] == 1 and initial["revision"] == 0
            original = initial["categories"][0]
            assert original["display_name"] is None and original["icon"] == "default"
            separate = admin.get(DISPLAY, params={"survey_id": same_facility["id"]}).json()["schemas"][0]
            assert separate["categories"][0]["id"] != original["id"]

            staff_entry = admin.post("/api/staff/accounts", json={"username": "park-staff",
                "display_name": "架空職員", "password": PASSWORD, "role": "viewer"})
            assert staff_entry.status_code == 201
            saved_staff = staff_entry.json()
            login(staff, "park-staff")
            assert staff.get(DISPLAY, params=params).json()["schemas"][0] == initial
            assert staff.put(first_url, json={}).status_code == 403
            assert admin.patch("/api/staff/accounts/" + saved_staff["id"], json={"role": "editor"}).status_code == 200
            login(staff, "park-staff")
            assert staff.get(DISPLAY, params=params).status_code == 200
            assert staff.put(first_url, json={}).status_code == 403

            response = admin.post("/api/conversations", json=params)
            assert response.status_code == 201
            conversation_url = "/api/conversations/" + response.json()["id"]
            fixture = next(row for row in admin.get("/api/demo/fixtures").json() if row["id"] == "event_attributes")
            for message in fixture["messages"]:
                assert admin.post(conversation_url + "/messages", json={"text": message}).status_code == 200
            assert admin.post(conversation_url + "/finish", json={}).status_code == 200
            before = admin.get(conversation_url).json()
            assert before["candidates"]
            before_result = admin.get("/api/results", params=params).json()
            assert before_result["topics"]

            entry = {"id": original["id"], "display_name": "風景の印象", "icon": "scenery"}
            changes = {"expected_revision": 0, "categories": [entry]}
            assert admin.put(first_url, json=changes, headers={"X-RDP-CSRF": ""}).status_code == 403
            assert admin.put(first_url, json={**changes, "facility_id": "museum"}).status_code == 422
            for invalid in (
                    [{**entry, "icon": "<svg/>"}],
                    [entry, entry],
                    [{**entry, "id": separate["categories"][0]["id"]}],
                    [{**entry, "display_name": "   "}],
            ):
                assert admin.put(first_url, json={**changes, "categories": invalid}).status_code == 422
            accepted = admin.put(first_url, json=changes)
            assert accepted.status_code == 200, accepted.json()
            configured = accepted.json()
            assert configured["revision"] == 1
            assert configured["categories"][0] == {**original, **entry, "icon_source": "manual"}
            assert staff.get(DISPLAY, params=params).json()["schemas"][0] == configured
            assert admin.put(first_url, json=changes).status_code == 409
            assert admin.put(first_url, json={**changes, "expected_revision": 1}).json()["revision"] == 1
            assert outsider.get(DISPLAY, params={"survey_id": museum["id"]}).json()["schemas"][0]["revision"] == 0
            assert admin.get(conversation_url).json() == before
            assert admin.get("/api/results", params=params).json()["topics"] == before_result["topics"]

            proposed = admin.post(f"/api/surveys/{park['id']}/schema/propose")
            assert proposed.status_code == 201
            next_id = proposed.json()["id"]
            next_url = f"{DISPLAY}/{next_id}"
            assert admin.put(next_url, json={"expected_revision": 0, "categories": []}).status_code == 422
            assert admin.post(f"/api/schemas/{next_id}/confirm", json={}).status_code == 200
            current, old = admin.get(DISPLAY, params=params).json()["schemas"]
            assert current["active"] and current["schema_id"] == next_id and current["revision"] == 0
            assert not old["active"] and old["categories"][0] == {**original, **entry, "icon_source": "manual"}
            assert current["categories"][0]["id"] != original["id"]
            assert admin.put(next_url, json=changes).status_code == 422
            reset = admin.put(first_url, json={"expected_revision": 1, "categories": []})
            assert reset.status_code == 200
            assert reset.json()["categories"][0] == original and reset.json()["revision"] == 2
            assert admin.get(DISPLAY, params={**params, "schema_id": old["schema_id"]}).json()["schemas"] == [reset.json()]

            with store.connection() as conn:
                assert conn.execute("""
                    SELECT revision, categories FROM topic_display_revisions ORDER BY revision
                """).fetchall() == [
                    {"revision": 1, "categories": {entry["id"]: {"display_name": entry["display_name"], "icon": entry["icon"]}}},
                    {"revision": 2, "categories": {}},
                ]
                assert conn.execute("""
                    SELECT details->'revision' AS revision FROM staff_access_audit
                    WHERE facility_id='park' AND action='topic_display_updated' ORDER BY id
                """).fetchall() == [{"revision": 1}, {"revision": 2}]
    finally:
        store.close()


def test_topic_display_is_not_enabled_in_legacy_sqlite(tmp_path):
    app = create_app(db_path=tmp_path / "legacy.sqlite3", ai_mode="demo", generation_enabled=False)
    with TestClient(app) as browser:
        assert browser.get(DISPLAY, params={"survey_id": "fixture"}).status_code == 404
        assert browser.put(DISPLAY + "/version", json={}).status_code in (404, 405)


def test_generated_icons_and_manual_overrides_remain_separate_by_schema_version(postgres_dsn):
    from backend.app.fixtures import DEMO_SCHEMA
    from backend.app.providers import DemoProvider

    class SyntheticSchemaProvider(DemoProvider):
        origin = "llm"
        requests = 0

        def propose_schema(self, survey):
            self.requests += 1
            icon = "exhibition" if self.requests == 1 else "scenery"
            return {**DEMO_SCHEMA, "categories": ["展示", "設備", "順路", "清掃", "解説"],
                    "category_icons": [{"category": "展示", "icon": icon}, {"category": "設備", "icon": "invalid"}]}

    provider = SyntheticSchemaProvider()
    store = PostgresStore(postgres_dsn)
    try:
        add_staff(store, "park", "park-admin")
        add_staff(store, "museum", "museum-admin")
        app = create_app(database_url=postgres_dsn, ai_mode="llm", provider=provider, generation_enabled=True)
        with browsers(app) as (admin, outsider, reader):
            login(admin, "park-admin")
            login(outsider, "museum-admin")
            created = survey(admin, "架空の展示")
            path = f"{DISPLAY}/{created['active_schema_id']}"
            params = {"survey_id": created["id"]}
            initial = admin.get(DISPLAY, params=params).json()["schemas"][0]
            assert [row["category"] for row in initial["categories"]] == ["展示", "設備", "順路", "清掃", "解説", "その他"]
            exhibition, equipment = initial["categories"][:2]
            assert (exhibition["icon"], exhibition["icon_source"], exhibition["suggested_icon"]) == ("exhibition", "ai", "exhibition")
            assert (equipment["icon"], equipment["icon_source"], equipment["suggested_icon"]) == ("default", "default", None)
            assert outsider.get(DISPLAY, params=params).status_code == 404
            assert outsider.put(path, json={"expected_revision": 0, "categories": []}).status_code == 404

            same = admin.put(path, json={"expected_revision": 0, "categories": []})
            assert same.json() == initial
            named = {"id": exhibition["id"], "display_name": "作品の体験", "icon": "exhibition"}
            changed = admin.put(path, json={"expected_revision": 0, "categories": [named]})
            assert changed.json()["categories"][0]["icon_source"] == "ai"
            explicit_default = {**named, "icon": "default"}
            changed = admin.put(path, json={"expected_revision": 1, "categories": [explicit_default]})
            assert changed.json()["categories"][0]["icon_source"] == "manual"
            assert changed.json()["categories"][0]["suggested_icon"] == "exhibition"
            assert admin.put(path, json={"expected_revision": 1, "categories": []}).status_code == 409

            next_id = admin.post("/api/surveys/" + created["id"] + "/schema/propose").json()["id"]
            assert admin.post("/api/schemas/" + next_id + "/confirm").status_code == 200
            active, old = admin.get(DISPLAY, params=params).json()["schemas"]
            assert active["categories"][0]["icon"] == "scenery"
            assert old["categories"][0]["icon"] == "default"
            assert old["categories"][0]["display_name"] == "作品の体験"
            inherited = admin.put(path, json={"expected_revision": 2, "categories": [{**explicit_default, "inherit_icon": True}]})
            assert inherited.json()["categories"][0]["icon"] == "exhibition"
            assert inherited.json()["categories"][0]["display_name"] == "作品の体験"
            assert provider.requests == 2
    finally:
        store.close()
