"""A review session must never create extra billable evaluation calls."""
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.providers import DemoProvider


class NoCallsProvider:
    origin = "llm"

    def propose_schema(self, *args):
        raise AssertionError("Review-only startup must not generate a schema")

    def reply(self, *args):
        raise AssertionError("Review-only startup must not generate a reply")

    def extract(self, *args):
        raise AssertionError("Review-only startup must not extract")

    def summarize(self, *args):
        raise AssertionError("Review-only startup must not summarize")


def test_review_only_denies_generation_keeps_review_and_export(tmp_path):
    db = tmp_path / "evaluation.sqlite3"
    with TestClient(create_app(db_path=db, provider=DemoProvider())) as setup:
        survey = setup.post("/api/surveys", json={"title": "架空", "purpose": "根拠を確認"}).json()
        schema = setup.post(f"/api/surveys/{survey['id']}/schema/propose").json()
        setup.post(f"/api/schemas/{schema['id']}/confirm")
        conv = setup.post("/api/conversations", json={"survey_id": survey["id"]}).json()
        text = setup.get("/api/demo/fixtures").json()[0]["messages"][0]
        setup.post(f"/api/conversations/{conv['id']}/messages", json={"text": text})
        completed = setup.post(f"/api/conversations/{conv['id']}/finish").json()
    with TestClient(create_app(db_path=db, ai_mode="llm", provider=NoCallsProvider(), generation_enabled=False)) as review:
        assert review.get("/api/health").json()["generation_enabled"] is False
        assert review.post(f"/api/surveys/{survey['id']}/schema/propose").status_code == 403
        assert review.post("/api/conversations", json={"survey_id": survey["id"]}).status_code == 403
        assert review.post(f"/api/conversations/{conv['id']}/messages", json={"text": "追加"}).status_code == 403
        assert review.post(f"/api/conversations/{conv['id']}/finish").status_code == 403
        assert review.get(f"/api/conversations/{conv['id']}").status_code == 200
        candidate = completed["candidates"][0]
        result = review.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "note": "架空データの保存操作試験", "expected_revision": 1})
        assert result.status_code == 200
        assert result.json()["ai_proposal"] == candidate["ai_proposal"]
        exported = review.get("/api/export.csv")
        assert exported.status_code == 200
        assert "confirmation_points" in exported.text and "provider_info" in exported.text


def test_environment_review_only_is_enforced(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_GENERATION_ENABLED", "false")
    with TestClient(create_app(db_path=tmp_path / "review.sqlite3", provider=NoCallsProvider(), ai_mode="llm")) as review:
        assert review.get("/api/health").json()["generation_enabled"] is False
        assert review.post("/api/conversations", json={"survey_id": "any"}).status_code == 403


def test_review_only_edits_do_not_queue_summary_for_a_future_paid_boot(monkeypatch, tmp_path):
    class SavedFixtureProvider(DemoProvider):
        origin = "llm"

    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    db = tmp_path / "saved-voices.sqlite3"
    with TestClient(create_app(db_path=db, ai_mode="llm", provider=SavedFixtureProvider(), generation_enabled=True)) as setup:
        survey = setup.post("/api/projects/start", json={"title": "架空", "purpose": "根拠を確認"}).json()
        conversation = setup.post("/api/conversations", json={"survey_id": survey["id"]}).json()
        conversation_url = f"/api/conversations/{conversation['id']}"
        fixture = setup.get("/api/demo/fixtures").json()[0]["messages"][0]
        assert setup.post(conversation_url + "/messages", json={"text": fixture}).status_code == 200
        completed = setup.post(conversation_url + "/finish").json()
        candidate = completed["candidates"][0]

    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "true")
    with TestClient(create_app(db_path=db, ai_mode="llm", provider=NoCallsProvider(), generation_enabled=False)) as review:
        params = {"survey_id": survey["id"]}
        before = review.get("/api/jobs", params=params).json()
        assert [job["task"] for job in before] == ["extraction"]
        assert review.get("/api/health").json()["generation_enabled"] is False
        response = review.patch(f"/api/candidates/{candidate['id']}", json={
            "status": "confirmed", "note": "架空データの保存操作試験", "expected_revision": candidate["revision"],
        })
        assert response.status_code == 200
        assert response.json()["revision"] == candidate["revision"] + 1
        assert review.get("/api/results", params=params).status_code == 200
        assert review.get("/api/jobs", params=params).json() == before
