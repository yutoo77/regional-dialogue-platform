from fastapi.testclient import TestClient
import pytest
from contextlib import contextmanager

from backend.app.access import STAFF_COOKIE, VISITOR_COOKIE
from backend.app.main import create_app
from backend.app.pg_store import PostgresStore
from backend.app.staff_accounts import StaffAccounts, StaffCreate


PASSWORD = "fictional password for isolated access checks"
ORIGIN = "http://127.0.0.1:8000"
VISITOR = {"X-RDP-Visitor": "1", "Content-Type": "application/json", "Origin": ORIGIN}


def client(app):
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49152))


@contextmanager
def browsers(app):
    # Independent cookie jars share one running app, as in a normal deployment.
    first, second = client(app), client(app)
    try:
        with client(app) as primary:
            yield primary, first, second
    finally:
        first.close()
        second.close()


@pytest.fixture
def store(postgres_dsn):
    store = PostgresStore(postgres_dsn)
    try:
        yield store
    finally:
        store.close()


def add_staff(store, facility, username):
    return StaffAccounts(store).bootstrap(facility, f"架空施設 {facility}", StaffCreate(
        username=username, password=PASSWORD, display_name="架空管理者", role="admin",
    ))


def login(browser, username):
    response = browser.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.json()
    assert "HttpOnly" in response.headers["Set-Cookie"]
    assert "SameSite=strict" in response.headers["Set-Cookie"]
    payload = response.json()
    browser.headers["X-RDP-CSRF"] = payload["csrf_token"]
    return payload["account"]


def survey(browser, title):
    response = browser.post("/api/projects/start", json={"title": title, "purpose": "架空の意見を確認"})
    assert response.status_code == 201, response.json()
    return response.json()


def test_staff_roles_facility_and_session_lifecycle(postgres_dsn, store):
    administrator = add_staff(store, "park", "park-admin")
    other_account = add_staff(store, "museum", "museum-admin")
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True)
    with browsers(app) as (admin, outsider, staff):
        assert staff.get("/api/surveys").status_code == 401
        assert staff.get("/api/conversations/some-id").status_code == 401
        assert staff.get("/api/anything-new").status_code == 404
        assert staff.get("/api/surveys/").status_code == 404
        assert staff.get("/api/surveys", headers={"Host": "arbitrary.invalid"}).status_code == 403
        assert staff.get("/api/auth/session").json() == {"account": None, "csrf_token": None}
        assert login(admin, "park-admin")["role"] == "admin"
        login(outsider, "museum-admin")
        park, museum = survey(admin, "公園"), survey(outsider, "博物館")
        assert [item["id"] for item in admin.get("/api/surveys").json()] == [park["id"]]
        assert staff.get("/api/visitor/surveys").json() == []
        assert admin.get(f"/api/surveys/{museum['id']}").status_code == 404
        assert admin.get(f"/api/export.csv?survey_id={museum['id']}").status_code == 404
        assert admin.get("/api/export.csv").status_code == 422
        assert admin.get("/api/export.csv", params=[("survey_id", park["id"]), ("survey_id", museum["id"])]).status_code == 422
        assert admin.get("/api/export.csv", params={"survey_id": park["id"], "schema_id": museum["active_schema_id"]}).status_code == 404
        assert admin.get("/api/knowledge", params={"facility_id": "museum"}).status_code == 404
        foreign_source = outsider.post("/api/knowledge", json={"facility_id": "museum", "title": "架空資料", "content": "架空の内容"}).json()
        assert admin.put(f"/api/knowledge/{foreign_source['source_id']}", json={"expected_revision": 1, "title": "混入"}).status_code == 404
        imported = {"facility_id": "park", "items": [{"external_id": "test", "source_id": foreign_source["source_id"]}]}
        assert admin.post("/api/knowledge/import/preview", json=imported).status_code == 404
        assert admin.post("/api/projects/start", json={"title": "他施設", "purpose": "目的", "facility_id": "museum"}).status_code == 404
        assert admin.patch(f"/api/staff/accounts/{other_account['id']}", json={"role": "editor"}).status_code == 404
        assert admin.patch(f"/api/staff/accounts/{administrator['id']}", json={"active": False}).status_code == 409

        blocked = admin.post("/api/staff/accounts", json={}, headers={"X-RDP-CSRF": ""})
        assert blocked.status_code == 403
        blocked = admin.post("/api/staff/accounts", json={}, headers={"Origin": "http://example.test"})
        assert blocked.status_code == 403
        payload = {"username": "park-staff", "password": PASSWORD, "display_name": "架空職員", "role": "viewer"}
        saved = admin.post("/api/staff/accounts", json=payload)
        assert saved.status_code == 201, saved.json()
        member = saved.json()
        assert "password_hash" not in member
        assert login(staff, "park-staff")["role"] == "viewer"
        assert staff.get("/api/results", params={"survey_id": park["id"]}).status_code == 200
        assert staff.get("/api/export.csv", params={"survey_id": park["id"]}).status_code == 200
        assert staff.patch("/api/candidates/some-id", json={}).status_code == 403
        assert staff.post("/api/jobs/some-id/retry").status_code == 403
        assert staff.get("/api/staff/accounts").status_code == 403
        assert admin.patch(f"/api/staff/accounts/{member['id']}", json={"role": "editor"}).status_code == 200
        assert staff.get("/api/auth/session").json()["account"] is None
        assert login(staff, "park-staff")["role"] == "editor"
        assert staff.patch("/api/candidates/some-id", json={}).status_code == 404
        assert staff.post("/api/projects/start", json={"title": "禁制", "purpose": "目的"}).status_code == 403
        assert {item["id"] for item in staff.get("/api/staff/directory").json()} == {member["id"], administrator["id"]}
        old_cookie = staff.cookies.get(STAFF_COOKIE)
        assert staff.post("/api/auth/logout").status_code == 200
        assert staff.get("/api/surveys", headers={"Cookie": f"{STAFF_COOKIE}={old_cookie}"}).status_code == 401
        login(staff, "park-staff")
        with store.transaction() as conn:
            conn.execute("UPDATE staff_sessions SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day' WHERE account_id = %s", (member["id"],))
        assert staff.get("/api/surveys").status_code == 401
        with store.connection() as conn:
            account = conn.execute("SELECT password_hash FROM staff_accounts WHERE id = %s", (member["id"],)).fetchone()
            actions = conn.execute("SELECT action FROM staff_access_audit WHERE target_id = %s", (member["id"],)).fetchall()
        assert PASSWORD not in account["password_hash"] and account["password_hash"].startswith("scrypt:")
        assert {"account_created", "account_updated", "login", "logout"} <= {entry["action"] for entry in actions}


def test_visitor_discovery_requires_facility_admin_opt_in_and_preserves_invites(postgres_dsn, store):
    park_admin = add_staff(store, "park", "park-admin")
    add_staff(store, "museum", "museum-admin")
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True)
    public = "/api/visitor/surveys"
    setting = "/api/staff/visitor-discovery/"
    with browsers(app) as (admin, other, visitor):
        login(admin, "park-admin")
        login(other, "museum-admin")
        park, museum = survey(admin, "架空公園"), survey(other, "架空博物館")
        target = setting + park["id"]
        draft = admin.post("/api/surveys", json={"title": "準備中", "purpose": "架空の目的"}).json()
        assert visitor.get(public).json() == []
        assert visitor.get(public).headers["Cache-Control"] == "no-store"
        for item in (park, museum):
            invited = visitor.get(public + "/" + item["id"])
            assert invited.status_code == 200
            assert set(invited.json()) == {"id", "title", "active_schema_id", "character"}
            assert invited.json()["id"] == item["id"]
        assert visitor.get(public + "/unknown").status_code == 404
        assert visitor.get(public + "/" + draft["id"]).status_code == 404

        update = {"listed": True, "expected_revision": 0}
        assert visitor.get(target).status_code == 401
        assert other.get(target).status_code == 404
        assert other.put(target, json=update).status_code == 404
        assert admin.put(target, json=update, headers={"X-RDP-CSRF": ""}).status_code == 403
        assert admin.put(setting + draft["id"], json=update).status_code == 422
        for role in ("viewer", "editor"):
            member = admin.post("/api/staff/accounts", json={
                "username": "park-" + role, "display_name": role, "password": PASSWORD, "role": role,
            })
            assert member.status_code == 201
            with client(app) as staff:
                login(staff, "park-" + role)
                assert staff.get(target).status_code == 403
                assert staff.put(target, json=update).status_code == 403

        assert admin.get(target).json() == {"survey_id": park["id"], "listed": False, "revision": 0, "updated_at": None}
        assert admin.put(target, json={**update, "listed": "true"}).status_code == 422
        first = admin.put(target, json=update)
        assert first.status_code == 200, first.json()
        assert first.json()["listed"] is True and first.json()["revision"] == 1
        assert visitor.get(public).json() == [visitor.get(public + "/" + park["id"]).json()]
        assert admin.put(target, json=update).status_code == 409
        assert admin.put(target, json={**update, "expected_revision": 1}).json()["revision"] == 1

        conversation = visitor.post("/api/visitor/conversations", headers=VISITOR, json={"survey_id": park["id"]})
        assert conversation.status_code == 201
        second = admin.put(target, json={"listed": False, "expected_revision": 1})
        assert second.status_code == 200 and second.json()["revision"] == 2
        assert visitor.get(public).json() == []
        assert visitor.get(public + "/" + park["id"]).status_code == 200
        assert visitor.get("/api/visitor/conversations/" + conversation.json()["id"]).status_code == 200
        assert visitor.post("/api/visitor/conversations", headers=VISITOR, json={"survey_id": park["id"]}).status_code == 201

        with store.connection() as conn:
            rows = conn.execute("""
                SELECT facility_id, revision, actor_id, listed
                FROM visitor_survey_discovery WHERE survey_id = %s ORDER BY revision
            """, (park["id"],)).fetchall()
        assert rows == [
            {"facility_id": "park", "revision": 1, "actor_id": park_admin["id"], "listed": True},
            {"facility_id": "park", "revision": 2, "actor_id": park_admin["id"], "listed": False},
        ]


def test_visitor_owns_only_its_current_conversation(postgres_dsn, store):
    add_staff(store, "park", "park-admin")
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True)
    with browsers(app) as (admin, first, second):
        login(admin, "park-admin")
        selected = survey(admin, "公園")
        data = {"survey_id": selected["id"]}
        assert first.post("/api/visitor/conversations", json=data).status_code == 403
        bad_origin = {**VISITOR, "Origin": "http://different.invalid"}
        assert first.post("/api/visitor/conversations", json=data, headers=bad_origin).status_code == 403
        response = first.post("/api/visitor/conversations", json=data, headers=VISITOR)
        assert response.status_code == 201, response.json()
        assert "HttpOnly" in response.headers["Set-Cookie"]
        conversation = response.json()["id"]
        url = f"/api/visitor/conversations/{conversation}"
        original = first.cookies.get(VISITOR_COOKIE)
        assert first.get(url).status_code == 200
        assert second.get(url).status_code == 404
        assert second.post(url + "/messages", json={"text": "第三者の発言"}, headers=VISITOR).status_code == 404
        assert first.get(f"/api/conversations/{conversation}").status_code == 401
        assert admin.get(url).status_code == 404
        assert admin.get(f"/api/conversations/{conversation}").status_code == 200
        second_conversation = first.post("/api/visitor/conversations", json=data, headers=VISITOR)
        assert second_conversation.status_code == 201
        assert second.get(url, headers={"Cookie": f"{VISITOR_COOKIE}={original}"}).status_code == 404
        second_url = "/api/visitor/conversations/" + second_conversation.json()["id"]
        assert first.get(second_url).status_code == 200
        assert first.post("/api/visitor/session", headers=VISITOR).status_code == 200
        assert first.get(second_url).status_code == 404


def test_repeated_failed_logins_are_limited(postgres_dsn):
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=False)
    with client(app) as browser:
        for _ in range(8):
            result = browser.post("/api/auth/login", json={"username": "no-such-staff", "password": PASSWORD})
            assert result.status_code == 401
        result = browser.post("/api/auth/login", json={"username": "no-such-staff", "password": PASSWORD})
        assert result.status_code == 429


def test_external_host_requires_explicit_https_origin(postgres_dsn, store, monkeypatch):
    add_staff(store, "park", "park-admin")
    monkeypatch.setenv("RDP_PUBLIC_ORIGIN", "http://rdp.example")
    with pytest.raises(ValueError, match="HTTPS"):
        create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=False)
    monkeypatch.setenv("RDP_PUBLIC_ORIGIN", "https://rdp.example")
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=False)
    with TestClient(app, base_url="https://rdp.example", client=("192.0.2.2", 49152)) as browser:
        assert browser.get("/api/auth/session").status_code == 200
        result = browser.post("/api/auth/login", json={"username": "park-admin", "password": PASSWORD},
                              headers={"Origin": "https://rdp.example"})
        assert result.status_code == 200
        assert "Secure" in result.headers["Set-Cookie"]
        assert browser.get("http://rdp.example/api/auth/session").status_code == 403
        assert browser.get("https://arbitrary.invalid/api/auth/session").status_code == 403
