"""架空会話だけを使うAPI・永続化・監査の受入テスト。外部APIは呼ばない。"""
import csv
import io

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "acceptance.sqlite3", ai_mode="demo")) as api:
        yield api


def ok(response):
    assert response.status_code < 300, response.text
    return response.json()


def survey(client, *, confirm=True):
    result = ok(client.post("/api/surveys", json={
        "title": "架空・みどり展望公園 来訪者調査",
        "purpose": "来訪体験の良かった点と改善点を、場所と原文根拠とともに収集する。",
        "collection_targets": "景観、清掃、騒音、案内、その他",
        "reference_material": "架空分類表：景観／清掃／騒音／案内／その他",
    }))
    schema = ok(client.post(f"/api/surveys/{result['id']}/schema/propose"))
    if confirm:
        schema = ok(client.post(f"/api/schemas/{schema['id']}/confirm"))
    return result, schema


def conversation(client, survey_id, fixture_id="scenery_litter_noise", *, finish=True):
    fixtures = ok(client.get("/api/demo/fixtures"))
    fixture = next(x for x in fixtures if x["id"] == fixture_id)
    conv = ok(client.post("/api/conversations", json={"survey_id": survey_id}))
    for text in fixture["messages"]:
        conv = ok(client.post(f"/api/conversations/{conv['id']}/messages", json={"text": text}))
    if finish:
        conv = ok(client.post(f"/api/conversations/{conv['id']}/finish"))
    return conv


def test_explicit_visitor_consent_is_checked_before_creating_a_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("RDP_VISITOR_REQUIRE_EXPLICIT_CONSENT", "true")
    with TestClient(create_app(db_path=tmp_path / "consent.sqlite3", ai_mode="demo")) as api:
        assert ok(api.get("/api/health"))["visitor_consent_required"] is True
        created, _ = survey(api)
        body = {"survey_id": created["id"]}
        for request_body in (body, {**body, "consent_accepted": False}, {**body, "consent_accepted": "true"}):
            assert api.post("/api/conversations", json=request_body).status_code == 422
        assert ok(api.get("/api/conversations", params=body)) == []
        assert api.post("/api/conversations", json={**body, "consent_accepted": True}).status_code == 201


def test_return_before_first_response_keeps_history_without_answer_count(client):
    s, _ = survey(client)
    empty = ok(client.post("/api/conversations", json={"survey_id": s["id"]}))
    assert ok(client.get("/api/stats"))["conversations"] == 0
    ended = ok(client.post(f"/api/conversations/{empty['id']}/abandon"))
    assert ended["status"] == "abandoned"
    assert ended["messages"] == empty["messages"] and ended["schema_id"] == empty["schema_id"]
    assert ended["candidates"] == [] and ended["origin"] == empty["origin"]
    assert ok(client.post(f"/api/conversations/{empty['id']}/abandon")) == ended
    assert client.post(f"/api/conversations/{empty['id']}/messages", json={"text": "再開"}).status_code == 409
    assert client.post(f"/api/conversations/{empty['id']}/finish").status_code == 409
    answered = conversation(client, s["id"], finish=False)
    assert client.post(f"/api/conversations/{answered['id']}/abandon").status_code == 409
    assert ok(client.get(f"/api/conversations/{answered['id']}")) == answered
    stats = ok(client.get("/api/stats"))
    assert stats["conversations"] == 1 and stats["started_conversations"] == 2 and stats["abandoned_conversations"] == 1


def test_empty_return_needs_no_ai_generation(client):
    s, _ = survey(client)
    empty = ok(client.post("/api/conversations", json={"survey_id": s["id"]}))
    database = client.app.state.service.store.path
    with TestClient(create_app(db_path=database, ai_mode="demo", generation_enabled=False)) as read_only:
        assert read_only.post(f"/api/conversations/{empty['id']}/abandon").status_code == 200


def test_schema_confirmation_required_and_immutable(client):
    s, definition = survey(client, confirm=False)
    blocked = client.post("/api/conversations", json={"survey_id": s["id"]})
    assert blocked.status_code == 409
    edited = {"fields": definition["fields"], "categories": definition["categories"] + ["交通"]}
    ok(client.put(f"/api/schemas/{definition['id']}", json=edited))
    ok(client.post(f"/api/schemas/{definition['id']}/confirm"))
    assert client.put(f"/api/schemas/{definition['id']}", json=edited).status_code == 409


def test_schema_validation_rejects_duplicate_ids_and_empty_options(client):
    _, definition = survey(client, confirm=False)
    original = definition["fields"][0]
    invalid = {"fields": [original, original], "categories": definition["categories"]}
    assert client.put(f"/api/schemas/{definition['id']}", json=invalid).status_code == 422
    invalid["fields"] = [{**original, "type": "enum", "options": []}]
    assert client.put(f"/api/schemas/{definition['id']}", json=invalid).status_code == 422


def test_one_utterance_splits_three_grounded_opinions(client):
    s, schema = survey(client)
    conv = conversation(client, s["id"])
    assert conv["status"] == "completed"
    assert conv["schema_id"] == schema["id"]
    assert len(conv["candidates"]) == 3
    assert {x["category"] for x in conv["candidates"]} == {"景観", "清掃", "騒音"}
    assert {x["sentiment"] for x in conv["candidates"]} == {"positive", "negative"}
    messages = {x["id"]: x for x in conv["messages"]}
    for candidate in conv["candidates"]:
        assert candidate["origin"] == "demo_fixture"
        assert candidate["status"] == "pending"
        assert candidate["ai_proposal"]["summary"] == candidate["summary"]
        for evidence in candidate["evidence"]:
            message = messages[evidence["message_id"]]
            assert message["role"] == "user"
            assert evidence["quote"] in message["text"]
    stats = ok(client.get("/api/stats", params={"survey_id": s["id"]}))
    assert stats["conversations"] == 1
    assert stats["opinions"] == 3
    assert stats["pending"] == 3


@pytest.mark.parametrize("fixture_id", ["positive", "ambiguous", "correction", "out_of_category"])
def test_canned_edge_conversations_have_traceable_evidence(client, fixture_id):
    s, _ = survey(client)
    conv = conversation(client, s["id"], fixture_id)
    assert conv["candidates"]
    texts = {m["id"]: m["text"] for m in conv["messages"] if m["role"] == "user"}
    for candidate in conv["candidates"]:
        assert all(e["message_id"] in texts and e["quote"] in texts[e["message_id"]]
                   for e in candidate["evidence"])
    if fixture_id == "ambiguous":
        assert any(c["location"] is None and c["aggregation_status"] == "included"
                   and not c["needs_confirmation"] for c in conv["candidates"])
    if fixture_id == "correction":
        assert any(len(c["evidence"]) >= 2 for c in conv["candidates"])
    if fixture_id == "out_of_category":
        assert any(c["suggested_category"] for c in conv["candidates"])


def test_unknown_demo_input_reports_limit_without_fabricating_extraction(client):
    s, _ = survey(client)
    conv = ok(client.post("/api/conversations", json={"survey_id": s["id"]}))
    ok(client.post(f"/api/conversations/{conv['id']}/messages", json={"text": "未収録の架空の会話をここに入力する。"}))
    completed = ok(client.post(f"/api/conversations/{conv['id']}/finish"))
    assert completed["candidates"] == []
    assert completed["extraction_warnings"]


def test_finish_is_idempotent_and_completed_messages_are_rejected(client):
    s, _ = survey(client)
    conv = conversation(client, s["id"])
    again = ok(client.post(f"/api/conversations/{conv['id']}/finish"))
    assert [c["id"] for c in again["candidates"]] == [c["id"] for c in conv["candidates"]]
    assert client.post(f"/api/conversations/{conv['id']}/messages", json={"text": "追加"}).status_code == 409


def test_review_preserves_ai_proposal_records_audit_and_rejects_stale_write(client):
    s, _ = survey(client)
    candidate = conversation(client, s["id"])["candidates"][1]
    proposal = candidate["ai_proposal"]
    updated = ok(client.patch(f"/api/candidates/{candidate['id']}", json={
        "status": "confirmed", "summary": "ベンチ付近の清掃を検討する。",
        "location": "展望台のベンチ付近", "note": "原文と照合し、表現と場所を確認。",
        "expected_revision": candidate["revision"],
    }))
    assert updated["status"] == "confirmed"
    assert updated["ai_proposal"] == proposal
    assert updated["summary"] != proposal["summary"]
    assert updated["revision"] == candidate["revision"] + 1
    assert updated["history"][-1]["before"]["summary"] == candidate["summary"]
    assert updated["history"][-1]["after"]["summary"] == updated["summary"]
    assert updated["history"][-1]["note"]
    stale = client.patch(f"/api/candidates/{candidate['id']}", json={
        "status": "rejected", "expected_revision": candidate["revision"],
    })
    assert stale.status_code == 409


def test_invalid_review_cannot_be_confirmed(client):
    s, _ = survey(client)
    candidate = conversation(client, s["id"])["candidates"][0]
    result = client.patch(f"/api/candidates/{candidate['id']}", json={
        "status": "confirmed", "category": "スキーマにない分類", "expected_revision": candidate["revision"],
    })
    assert result.status_code in (409, 422)


def test_filters_and_csv_match_saved_review_values(client):
    s, _ = survey(client)
    candidate = next(c for c in conversation(client, s["id"])["candidates"] if c["category"] == "清掃")
    ok(client.patch(f"/api/candidates/{candidate['id']}", json={
        "status": "on_hold", "summary": "清掃状況の追加確認", "value": "=1+1",
        "location": "展望台のベンチ付近", "expected_revision": candidate["revision"],
    }))
    filters = {"survey_id": s["id"], "status": "on_hold", "category": "清掃", "location": "ベンチ"}
    selected = ok(client.get("/api/candidates", params=filters))
    assert len(selected) == 1
    assert selected[0]["id"] == candidate["id"]
    exported = client.get("/api/export.csv", params=filters)
    assert exported.status_code == 200
    assert exported.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert len(rows) == 1
    values = list(rows[0].values())
    assert candidate["id"] in values
    assert "清掃状況の追加確認" in values
    assert "'=1+1" in values
    assert any("ゴミ" in value for value in values if value)


def test_new_schema_version_does_not_rebind_existing_conversation(client):
    s, schema1 = survey(client)
    conv = conversation(client, s["id"], finish=False)
    schema2 = ok(client.post(f"/api/surveys/{s['id']}/schema/propose"))
    assert schema2["id"] != schema1["id"]
    assert schema2["version"] > schema1["version"]
    ok(client.post(f"/api/schemas/{schema2['id']}/confirm"))
    finished = ok(client.post(f"/api/conversations/{conv['id']}/finish"))
    assert finished["schema_id"] == schema1["id"]
    assert all(c["schema_id"] == schema1["id"] for c in finished["candidates"])
    newer = ok(client.post("/api/conversations", json={"survey_id": s["id"]}))
    assert newer["schema_id"] == schema2["id"]


def test_sqlite_persists_after_new_application_instance(tmp_path):
    db_path = tmp_path / "durable.sqlite3"
    with TestClient(create_app(db_path=db_path, ai_mode="demo")) as first:
        s, _ = survey(first)
        conv = conversation(first, s["id"])
        candidate = conv["candidates"][0]
        ok(first.patch(f"/api/candidates/{candidate['id']}", json={
            "status": "rejected", "note": "原文確認後、今回は集計から除外。",
            "expected_revision": candidate["revision"],
        }))
    with TestClient(create_app(db_path=db_path, ai_mode="demo")) as second:
        persisted = ok(second.get(f"/api/conversations/{conv['id']}"))
        assert persisted["candidates"][0]["status"] == "rejected"
        assert persisted["candidates"][0]["history"][-1]["note"]


def test_survey_scope_does_not_mix_counts(client):
    s1, _ = survey(client)
    s2, _ = survey(client)
    conversation(client, s1["id"])
    stats = ok(client.get("/api/stats", params={"survey_id": s2["id"]}))
    assert stats["conversations"] == stats["opinions"] == 0
    assert ok(client.get("/api/candidates", params={"survey_id": s2["id"]})) == []


def test_missing_resource_and_empty_message_have_explicit_errors(client):
    assert client.get("/api/conversations/not-found").status_code == 404
    s, _ = survey(client)
    conv = ok(client.post("/api/conversations", json={"survey_id": s["id"]}))
    assert client.post(f"/api/conversations/{conv['id']}/messages", json={"text": ""}).status_code == 422
