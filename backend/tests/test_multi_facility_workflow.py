"""Facility isolation for saved staff work and visitor turns on PostgreSQL."""
from backend.app.main import create_app
from backend.app.staff_accounts import StaffAccounts, StaffCreate
from backend.tests.test_staff_access import PASSWORD, VISITOR, browsers, client, login, store, survey


def test_two_facilities_keep_results_corrections_and_cases_separate(postgres_dsn, store):
    accounts = StaffAccounts(store)
    for facility in ("park", "hall"):
        accounts.bootstrap(facility, "架空の" + facility, StaffCreate(
            username=facility + "-admin", password=PASSWORD, display_name="架空の担当", role="admin",
        ))
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True)
    with browsers(app) as (park, hall, visitor), client(app) as editor:
        login(park, "park-admin")
        login(hall, "hall-admin")
        a, b = survey(park, "架空の公園"), survey(hall, "架空の展示館")
        response = park.post("/api/staff/accounts", json={
            "username": "park-editor", "password": PASSWORD, "display_name": "架空の編集者", "role": "editor",
        })
        assert response.status_code == 201
        login(editor, "park-editor")
        for foreign in ("/api/results", "/api/candidates", "/api/themes", "/api/jobs", "/api/improvement-issues",
                        "/api/staff/topic-display", "/api/conversations"):
            assert editor.get(foreign, params={"survey_id": b["id"]}).status_code == 404

        start = visitor.post("/api/visitor/conversations", json={"survey_id": b["id"]}, headers=VISITOR)
        assert start.status_code == 201
        cid = start.json()["id"]
        route = "/api/visitor/conversations/" + cid
        fixture = next(f for f in visitor.get("/api/visitor/fixtures").json() if f["id"] == "event_attributes")
        for index, text in enumerate(fixture["messages"]):
            data = {"text": text, "client_message_id": f"turn-{index}"}
            first = visitor.post(route + "/messages", json=data, headers=VISITOR)
            assert first.status_code == 200
            assert visitor.post(route + "/messages", json=data, headers=VISITOR).json()["messages"] == first.json()["messages"]
        for _ in range(2):
            assert visitor.post(route + "/close", headers=VISITOR, json={}).status_code == 202
        with app.state.service.store.connection() as conn:
            assert len(app.state.service.store.select(conn, "job", conversation_id=cid)) == 1
        app.state.service.finish(cid)
        candidates = hall.get("/api/candidates", params={"survey_id": b["id"]}).json()
        candidate = candidates[0]
        assert hall.get("/api/conversations/" + cid).status_code == 200
        assert park.get("/api/conversations/" + cid).status_code == 404
        assert editor.patch("/api/candidates/" + candidate["id"], json={}).status_code == 404
        assert editor.post("/api/results/generate", json={"survey_id": b["id"]}).status_code == 404
        assert hall.put("/api/staff/topic-display/" + a["active_schema_id"], json={}).status_code == 404
        case_data = {"title": "架空の対応", "candidate_ids": [candidate["id"]], "status": "needs_review"}
        assert editor.post("/api/improvement-issues", json=case_data).status_code == 404
        case = hall.post("/api/improvement-issues", json=case_data)
        assert case.status_code == 201
        assert editor.get("/api/improvement-issues/" + case.json()["id"]).status_code == 404
        assert editor.get("/api/results", params={"survey_id": a["id"]}).json()["counts"]["included"] == 0
