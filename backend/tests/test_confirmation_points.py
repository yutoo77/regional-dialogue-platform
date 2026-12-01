"""確認事項と根拠・レビュー記録の境界。架空応答のみ、外部LLMは呼ばない。"""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.providers import DemoProvider


def ok(response):
    assert response.status_code < 300, response.text
    return response.json()


class ConfirmationProvider(DemoProvider):
    def __init__(self, variant="valid", model="synthetic-model-a"):
        self.variant = variant
        self.model = model

    def metadata(self):
        return {"provider": self.origin, "model": self.model, "test_provenance": "synthetic"}

    def extract(self, survey, schema, messages):
        result = super().extract(survey, schema, messages)
        user = next(m for m in messages if m["role"] == "user")
        evidence = {"message_id": user["id"], "quote": "景色は良かった"}
        if self.variant == "foreign":
            evidence["message_id"] = "message_in_another_conversation"
        elif self.variant == "assistant":
            assistant = next(m for m in messages if m["role"] == "assistant")
            evidence = {"message_id": assistant["id"], "quote": assistant["text"]}
        elif self.variant == "mismatch":
            evidence["quote"] = "入力に存在しない引用"
        point = {"kind": "location", "question": "景色を眺めた場所はどこですか？", "evidence": [evidence]}
        if self.variant == "contradiction":
            point["kind"] = "contradiction"
            point["question"] = "このテスト用の未解決の解釈分岐を、判断する場合は記録する。"
        if self.variant == "blank_question":
            point["question"] = "　 "
        elif self.variant == "empty_evidence":
            point["evidence"] = []
        result["candidates"][0]["confirmation_points"] = [point]
        return result


def setup(api):
    survey = ok(api.post("/api/surveys", json={"title": "架空の確認事項調査", "purpose": "不明点の根拠と確認判断を保存する。"}))
    schema = ok(api.post(f"/api/surveys/{survey['id']}/schema/propose"))
    ok(api.post(f"/api/schemas/{schema['id']}/confirm"))
    conv = ok(api.post("/api/conversations", json={"survey_id": survey["id"]}))
    text = ok(api.get("/api/demo/fixtures"))[0]["messages"][0]
    conv = ok(api.post(f"/api/conversations/{conv['id']}/messages", json={"text": text}))
    return survey, schema, conv


def test_ordinary_missing_location_is_usable_without_a_mandatory_review_memo(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "review.sqlite3", ai_mode="demo", provider=ConfirmationProvider())) as api:
        _, schema, conv = setup(api)
        candidate = ok(api.post(f"/api/conversations/{conv['id']}/finish"))["candidates"][0]
        proposal = deepcopy(candidate["ai_proposal"])
        assert candidate["confirmation_points"] == proposal["confirmation_points"]
        assert candidate["status"] == "pending"
        assert candidate["needs_confirmation"] is False
        assert candidate["aggregation_status"] == "included"
        assert candidate["human_review"] == "unreviewed"
        assert candidate["provider_info"] == schema["provider_info"]
        saved = ok(api.patch(f"/api/candidates/{candidate['id']}", json={
            "status": "confirmed", "location": None, "summary": "景観への肯定的評価。場所は特定できていない。",
            "expected_revision": 1,
        }))
        assert saved["status"] == "confirmed" and saved["revision"] == 2
        assert saved["confirmation_points"] == candidate["confirmation_points"]
        assert saved["ai_proposal"] == proposal
        assert saved["history"][-1]["before"]["confirmation_points"] == candidate["confirmation_points"]
        assert saved["history"][-1]["after"]["confirmation_points"] == candidate["confirmation_points"]
        assert saved["history"][-1]["note"]
        persisted = ok(api.get(f"/api/conversations/{conv['id']}"))["candidates"][0]
        assert persisted == saved


@pytest.mark.parametrize("variant", ["foreign", "assistant", "mismatch"])
def test_invalid_point_is_quarantined_without_discarding_supported_observation(tmp_path, variant):
    with TestClient(create_app(db_path=tmp_path / "bad_evidence.sqlite3", ai_mode="demo", provider=ConfirmationProvider(variant))) as api:
        _, _, conv = setup(api)
        candidate = ok(api.post(f"/api/conversations/{conv['id']}/finish"))["candidates"][0]
        assert candidate["validation_issues"] == []
        assert candidate["aggregation_status"] == "partial"
        assert candidate["confirmation_points"] == []
        assert len(candidate["quarantined_confirmation_points"]) == 1
        assert candidate["ai_proposal"]["confirmation_points"] == candidate["quarantined_confirmation_points"]
        assert any(reason["code"] == "quarantined_detail" for reason in candidate["review_reasons"])
        saved = ok(api.patch(f"/api/candidates/{candidate['id']}", json={
            "status": "confirmed", "note": "支持された景観の声を照合した。無効な確認事項は原案に残す。", "expected_revision": 1,
        }))
        assert saved["status"] == "confirmed"
        assert saved["ai_proposal"] == candidate["ai_proposal"]
        assert saved["evidence"] == candidate["evidence"]


@pytest.mark.parametrize("variant", ["blank_question", "empty_evidence"])
def test_invalid_extraction_shape_keeps_source_closed_and_records_failed_job(tmp_path, variant):
    with TestClient(create_app(db_path=tmp_path / "invalid.sqlite3", ai_mode="demo", provider=ConfirmationProvider(variant))) as api:
        _, _, conv = setup(api)
        assert api.post(f"/api/conversations/{conv['id']}/finish").status_code == 200
        unchanged = ok(api.get(f"/api/conversations/{conv['id']}"))
        assert unchanged["status"] == "closed" and unchanged["processing_status"] == "failed"
        assert unchanged["candidates"] == [] and unchanged["messages"] == conv["messages"]
        jobs = ok(api.get("/api/jobs",params={"survey_id":conv["survey_id"]}))
        assert len(jobs)==1 and jobs[0]["state"] == "failed" and jobs[0]["retryable"] is True


def test_legacy_candidate_without_confirmation_points_keeps_review_compatibility(tmp_path):
    app = create_app(db_path=tmp_path / "legacy.sqlite3", ai_mode="demo", provider=DemoProvider())
    with TestClient(app) as api:
        _, _, conv = setup(api)
        candidate = ok(api.post(f"/api/conversations/{conv['id']}/finish"))["candidates"][0]
        # 初期版の保存文書を再現する。現在のLLM出力を修正する処理ではない。
        service = app.state.service
        with service.store.transaction() as conn:
            document = service.require(conn, "candidate", candidate["id"])
            document.pop("confirmation_points", None)
            service.store.put(conn, "candidate", document)
        saved = ok(api.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "expected_revision": 1}))
        assert saved["status"] == "confirmed"


def test_same_origin_configuration_change_is_rejected_and_original_can_resume(tmp_path):
    path = tmp_path / "provider.sqlite3"
    with TestClient(create_app(db_path=path, ai_mode="demo", provider=ConfirmationProvider())) as first:
        _, _, conv = setup(first)
    with TestClient(create_app(db_path=path, ai_mode="demo", provider=ConfirmationProvider(model="synthetic-model-b"))) as changed:
        response = changed.post(f"/api/conversations/{conv['id']}/messages", json={"text": "追加の架空発言"})
        assert response.status_code == 409
        assert "LLMの設定" in response.json()["detail"]
        assert changed.post(f"/api/conversations/{conv['id']}/finish").status_code == 409
    with TestClient(create_app(db_path=path, ai_mode="demo", provider=ConfirmationProvider())) as restored:
        finished = ok(restored.post(f"/api/conversations/{conv['id']}/finish"))
        assert finished["status"] == "completed"
        assert finished["provider_info"]["model"] == "synthetic-model-a"


def test_review_edits_confirmation_state_without_erasing_ai_proposal_or_audit(tmp_path):
    path = tmp_path / "confirmation_edit.sqlite3"
    with TestClient(create_app(db_path=path, ai_mode="demo", provider=ConfirmationProvider())) as api:
        survey, _, conv = setup(api)
        candidate = ok(api.post(f"/api/conversations/{conv['id']}/finish"))["candidates"][0]
        original = deepcopy(candidate["ai_proposal"])
        point = {**candidate["confirmation_points"][0], "audience": "reviewer", "resolution": "unknown",
                 "question": "場所は特定できないため、不明のまま保存する。"}
        saved = ok(api.patch(f"/api/candidates/{candidate['id']}", json={
            "status": "confirmed", "confirmation_points": [point], "location": None,
            "note": "原文には場所がないため、場所不明の感想として確認した。", "expected_revision": 1,
        }))
        assert saved["confirmation_points"] == [point]
        assert saved["ai_proposal"] == original
        assert saved["history"][-1]["before"]["confirmation_points"] == original["confirmation_points"]
        assert saved["history"][-1]["after"]["confirmation_points"] == [point]
        stats = ok(api.get("/api/stats", params={"survey_id": survey["id"]}))
        assert stats["opinions"] == 3 and stats["confirmed"] == 1
        assert stats["confirmed_by_category"] == [{"label": "景観", "count": 1}]
        assert stats["confirmed_by_location"] == [{"label": "場所未確認", "count": 1}]
    with TestClient(create_app(db_path=path, ai_mode="demo", provider=ConfirmationProvider())) as reloaded:
        persisted = ok(reloaded.get(f"/api/conversations/{conv['id']}"))["candidates"][0]
        assert persisted == saved
        csv_result = reloaded.get("/api/export.csv", params={"survey_id": survey["id"], "status": "confirmed"})
        assert "unknown" in csv_result.text and "不明のまま保存" in csv_result.text


def test_confirmation_edit_cannot_bypass_documented_decision_or_grounding(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "confirmation_bounds.sqlite3", ai_mode="demo", provider=ConfirmationProvider("contradiction"))) as api:
        _, _, conv = setup(api)
        candidate = ok(api.post(f"/api/conversations/{conv['id']}/finish"))["candidates"][0]
        assert any(reason["code"]=="contradiction" for reason in candidate["review_reasons"])
        # Ordinary missing places do not require a memo. Removing an unresolved
        # contradiction is a significant judgment and must still be documented.
        assert api.patch(f"/api/candidates/{candidate['id']}", json={
            "status": "confirmed", "confirmation_points": [], "expected_revision": 1,
        }).status_code == 422
        point = {**candidate["confirmation_points"][0], "evidence": [{"message_id": "another_conversation", "quote": "架空引用"}]}
        assert api.patch(f"/api/candidates/{candidate['id']}", json={
            "status": "confirmed", "confirmation_points": [point], "note": "確認した", "expected_revision": 1,
        }).status_code == 422
        # Already answered, unknown and declined states can never become visitor re-questions.
        for resolution in ("answered", "unknown", "declined"):
            invalid = {**candidate["confirmation_points"][0], "audience": "visitor", "resolution": resolution}
            assert api.patch(f"/api/candidates/{candidate['id']}", json={
                "status": "on_hold", "confirmation_points": [invalid], "expected_revision": 1,
            }).status_code == 422
        unchanged = ok(api.get(f"/api/conversations/{conv['id']}"))["candidates"][0]
        assert unchanged["revision"] == 1 and unchanged["history"] == []
