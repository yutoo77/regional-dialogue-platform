"""The proxy contract stays separate from Cloudflare edge authentication."""
from contextlib import ExitStack, closing
from secrets import token_urlsafe

from fastapi.testclient import TestClient
import pytest

from backend.app import main
from backend.app.access import PROXY_TOKEN_HEADER
from backend.tests.test_facility_guides import configure_asset, draft
from backend.tests.test_staff_access import PASSWORD, add_staff, login, store, survey


PUBLIC = "https://protected-rdp.example"
PEER = ("127.0.0.1", 49152)


def test_proxy_setup_requires_postgres_demo_and_explicit_https(postgres_dsn):
    token = token_urlsafe(32)
    for invalid_origin in ("", "http://protected-rdp.example", PUBLIC + "/settings"):
        with pytest.raises(ValueError, match="HTTPS"):
            main.create_app(database_url=postgres_dsn, ai_mode="demo", public_origin=invalid_origin, proxy_token=token)
    with pytest.raises(ValueError, match="中継用トークン"):
        main.create_app(database_url=postgres_dsn, ai_mode="demo", public_origin=PUBLIC, proxy_token="short")
    with pytest.raises(ValueError, match="認証付き模擬モード"):
        main.create_app(database_url=postgres_dsn, ai_mode="llm", public_origin=PUBLIC, proxy_token=token)
    with pytest.raises(ValueError, match="認証付き模擬モード"):
        main.create_app(db_path="unused.sqlite", ai_mode="demo", public_origin=PUBLIC, proxy_token=token)


def test_proxy_requires_exact_host_loopback_token_and_mutation_origin(postgres_dsn):
    token = token_urlsafe(32)
    app = main.create_app(database_url=postgres_dsn, ai_mode="demo", public_origin=PUBLIC,
                          proxy_token=token, generation_enabled=False)
    with TestClient(app, base_url="http://protected-rdp.example", client=PEER) as browser:
        health = "/api/health"
        trusted = {PROXY_TOKEN_HEADER: token}
        assert browser.get(health, headers={"X-Forwarded-Proto": "https", "CF-Connecting-IP": PEER[0]}).status_code == 403
        assert browser.get(health, headers={PROXY_TOKEN_HEADER: "wrong"}).status_code == 403
        assert browser.get(health, headers=[(PROXY_TOKEN_HEADER, token), (PROXY_TOKEN_HEADER, token)]).status_code == 403
        assert browser.get(health, headers={**trusted, "Host": "other.example",
                                            "X-Forwarded-Host": "protected-rdp.example"}).status_code == 403
        assert browser.get(health, headers={**trusted, "Host": "protected-rdp.example:0"}).status_code == 403
        response = browser.get(health, headers={**trusted, "X-Forwarded-Proto": "http",
                                                "X-Forwarded-Host": "other.example"})
        assert response.status_code == 200
        assert response.json()["server_audio_only"] is True
        assert response.json()["ai_mode"] == "demo"
        assert "llm" not in response.json()
        assert response.headers["Cache-Control"] == "no-store"

        for origin in ({}, {"Origin": "http://protected-rdp.example"}, {"Origin": PUBLIC + ":0"},
                       {"Origin": PUBLIC + "?"}, {"Origin": "https://other.example"},
                       {"Origin": PUBLIC, "Sec-Fetch-Site": "cross-site"}):
            assert browser.post("/api/auth/login", headers={**trusted, **origin}, json={}).status_code == 403
        with closing(TestClient(app, base_url=PUBLIC, client=("192.0.2.5", 49152), headers=trusted)) as direct:
            assert direct.get(health).status_code == 403


def test_proxy_preserves_sessions_scope_writes_and_assets(postgres_dsn, store, tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    model = configure_asset(assets, monkeypatch)
    static = tmp_path / "frontend" / "dist"
    static.mkdir(parents=True)
    (static / "test.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    monkeypatch.setattr(main, "ROOT", tmp_path)
    add_staff(store, "park", "park-admin")
    add_staff(store, "museum", "museum-admin")
    token = token_urlsafe(32)
    app = main.create_app(database_url=postgres_dsn, ai_mode="demo", public_origin=PUBLIC,
                          proxy_token=token, generation_enabled=True)
    headers = {PROXY_TOKEN_HEADER: token, "Origin": PUBLIC}
    with TestClient(app, base_url=PUBLIC, client=PEER, headers=headers) as admin, ExitStack() as clients:
        viewer, editor, foreign, visitor, guest = [
            clients.enter_context(closing(TestClient(app, base_url=PUBLIC, client=PEER, headers=headers)))
            for _ in range(5)
        ]
        response = admin.post("/api/auth/login", json={"username": "park-admin", "password": PASSWORD})
        assert response.status_code == 200
        assert response.json()["account"]["role"] == "admin"
        admin.headers["X-RDP-CSRF"] = response.json()["csrf_token"]
        cookie = response.headers["Set-Cookie"].lower()
        assert all(attribute in cookie for attribute in ("secure", "httponly", "samesite=strict", "path=/api"))
        assert "domain=" not in cookie
        assert admin.get("/api/llm/diagnostics").status_code == 404
        assert admin.get("/api/visitor-preview/avatar").status_code == 404
        assert guest.get("/docs").status_code == 404
        assert guest.get("/openapi.json").status_code == 404
        assert guest.get("/api/surveys").status_code == 401
        assert guest.get("/api/auth/session").json()["account"] is None
        assert guest.get("/test.svg").headers["Cache-Control"] == "no-store"
        assert guest.get("/test.svg").headers["X-Content-Type-Options"] == "nosniff"
        assert guest.get("/test.svg").headers["Referrer-Policy"] == "same-origin"
        assert guest.get("/test.svg", headers={PROXY_TOKEN_HEADER: "wrong"}).status_code == 403

        for role in ("viewer", "editor"):
            member = admin.post("/api/staff/accounts", json={
                "username": f"park-{role}", "display_name": f"架空の{role}", "password": PASSWORD, "role": role,
            })
            assert member.status_code == 201
        assert login(viewer, "park-viewer")["role"] == "viewer"
        assert login(editor, "park-editor")["role"] == "editor"
        assert login(foreign, "museum-admin")["facility_id"] == "museum"
        park, museum = survey(admin, "架空の公園"), survey(foreign, "架空の展示館")
        assert viewer.get("/api/staff/accounts").status_code == 403
        assert editor.get("/api/staff/accounts").status_code == 403
        assert editor.post("/api/projects/start", json={"title": "受付不可", "purpose": "架空"}).status_code == 403
        assert foreign.get("/api/results", params={"survey_id": park["id"]}).status_code == 404

        route = "/api/staff/visitor-guide"
        settings = draft(admin.get(route).json())
        settings["presentation"] = {"background": "neutral", "voice_mode": "voicevox", "speaker_id": 3,
                                    "vrm_mode": "asset", "asset_id": "test-model"}
        assert admin.put(route, json=settings).status_code == 200
        asset = guest.get(f"/api/visitor/surveys/{park['id']}").json()["character"]["presentation"]["asset_url"]
        asset_response = guest.get(asset)
        assert asset_response.status_code == 200
        assert asset_response.content == model
        assert asset_response.headers["Content-Type"] == "model/gltf-binary"
        assert guest.get(asset.replace(park["id"], museum["id"])).status_code == 404

        visitor.headers["X-RDP-Visitor"] = "1"
        started = visitor.post("/api/visitor/conversations", json={"survey_id": park["id"]})
        assert started.status_code == 201
        assert "secure" in started.headers["Set-Cookie"].lower()
        session = started.json()
        pinned = session["character"]["presentation"]["asset_url"]
        assert visitor.get(pinned).content == model
        assert guest.get(pinned).status_code == 404
        original = visitor.get("/api/visitor/fixtures").json()[0]["messages"][0]
        cid = session["id"]
        conversation = f"/api/visitor/conversations/{cid}"
        assert visitor.post(conversation + "/messages", json={"text": original}).status_code == 200
        assert visitor.post(conversation + "/close", json={}).status_code == 202
        app.state.service.finish(cid)
        assert guest.get(conversation).status_code == 404
        assert guest.get(f"/api/conversations/{cid}").status_code == 401
        assert foreign.get(f"/api/conversations/{cid}").status_code == 404
        original_response = viewer.get(f"/api/conversations/{cid}").json()
        assert original in [entry["text"] for entry in original_response["messages"]]

        candidate = editor.get("/api/candidates", params={"survey_id": park["id"]}).json()[0]
        candidate_route = f"/api/candidates/{candidate['id']}"
        review = {"status": "confirmed", "expected_revision": candidate["revision"],
                  "summary": candidate["summary"] + "（原文確認）"}
        assert viewer.patch(candidate_route, json=review).status_code == 403
        assert foreign.patch(candidate_route, json=review).status_code == 404
        assert editor.patch(candidate_route, headers={"X-RDP-CSRF": ""}, json=review).status_code == 403
        assert editor.patch(candidate_route, headers={"Origin": "https://other.example"}, json=review).status_code == 403
        saved = editor.patch(candidate_route, json=review)
        assert saved.status_code == 200, saved.json()
        assert saved.json()["summary"] == review["summary"]
        case = {"title": "架空の改善検討", "candidate_ids": [candidate["id"]]}
        assert viewer.post("/api/improvement-issues", json=case).status_code == 403
        result = editor.post("/api/improvement-issues", json=case)
        assert result.status_code == 201, result.json()
        issue = result.json()
        case_route = "/api/improvement-issues/" + issue["id"]
        assert foreign.get(case_route).status_code == 404
        assert guest.get(case_route).status_code == 401
        assert viewer.get(case_route).status_code == 200
        update = editor.patch(case_route, json={"expected_revision": issue["revision"], "status": "investigating"})
        assert update.status_code == 200, update.json()
        assert editor.post("/api/auth/logout").status_code == 200
        assert editor.get(case_route).status_code == 401
