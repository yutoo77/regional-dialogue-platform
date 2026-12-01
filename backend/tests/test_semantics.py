"""非文字列のスキーマと根拠・由来の境界。すべて架空データ、外部通信なし。"""
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.providers import DemoProvider


def ok(response):
    assert response.status_code < 300, response.text
    return response.json()


def setup_survey(api, *, field_type="string", options=None, extra_fields=None):
    survey = ok(api.post("/api/surveys", json={"title": "架空の型検証調査", "purpose": "型と原文の対応を検証する"}))
    schema = ok(api.post(f"/api/surveys/{survey['id']}/schema/propose"))
    fields = [{**schema["fields"][0], "type": field_type, "options": options or []}] + (extra_fields or [])
    ok(api.put(f"/api/schemas/{schema['id']}", json={"fields": fields, "categories": schema["categories"]}))
    ok(api.post(f"/api/schemas/{schema['id']}/confirm"))
    return survey


def start_with_fixture(api, survey):
    conversation = ok(api.post("/api/conversations", json={"survey_id": survey["id"]}))
    text = ok(api.get("/api/demo/fixtures"))[0]["messages"][0]
    return ok(api.post(f"/api/conversations/{conversation['id']}/messages", json={"text": text}))


@pytest.mark.parametrize("kind,options,invalid,corrected", [
    ("number", [], False, 0),
    ("boolean", [], 0, False),
    ("enum", ["快適", "改善"], "未定義の選択肢", "改善"),
])
def test_typed_review_corrects_invalid_proposal_without_coercing_zero_or_false(tmp_path, kind, options, invalid, corrected):
    with TestClient(create_app(db_path=tmp_path / "typed.sqlite3", ai_mode="demo")) as api:
        survey = setup_survey(api, field_type=kind, options=options)
        conversation = start_with_fixture(api, survey)
        finished = ok(api.post(f"/api/conversations/{conversation['id']}/finish"))
        candidate = finished["candidates"][0]
        assert candidate["status"] == "pending" and candidate["validation_issues"]
        blocked = api.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "value": invalid, "expected_revision": 1})
        assert blocked.status_code == 422
        reviewed = ok(api.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "value": corrected, "expected_revision": 1}))
        assert reviewed["validation_issues"] == []
        assert type(reviewed["value"]) is type(corrected)
        assert reviewed["value"] == corrected
        assert reviewed["ai_proposal"] == candidate["ai_proposal"]
        saved = ok(api.get(f"/api/conversations/{conversation['id']}"))["candidates"][0]
        assert type(saved["value"]) is type(corrected)
        assert saved["history"][-1]["after"]["value"] == corrected


def test_missing_required_item_is_reported_without_creating_an_answer(tmp_path):
    required = {"id": "visit_count", "label": "訪問回数", "type": "number", "options": [], "required": True, "confirmation_rule": "本人の発言で確認"}
    with TestClient(create_app(db_path=tmp_path / "required.sqlite3", ai_mode="demo")) as api:
        survey = setup_survey(api, extra_fields=[required])
        conversation = start_with_fixture(api, survey)
        finished = ok(api.post(f"/api/conversations/{conversation['id']}/finish"))
        assert any("訪問回数" in warning for warning in finished["extraction_warnings"])
        assert not any(c["item_id"] == "visit_count" for c in finished["candidates"])
        assert len(finished["candidates"]) == 3


class EvidenceProvider(DemoProvider):
    def __init__(self, variant):
        self.variant = variant

    def extract(self, survey, schema, messages):
        result = super().extract(survey, schema, messages)
        if self.variant == "empty":
            evidence = []
        elif self.variant == "assistant":
            message = next(m for m in messages if m["role"] == "assistant")
            evidence = [{"message_id": message["id"], "quote": message["text"]}]
        else:
            message = next(m for m in messages if m["role"] == "user")
            evidence = [{"message_id": message["id"], "quote": "元の発言に存在しない架空の引用"}]
        result["candidates"][0]["evidence"] = evidence
        return result


def test_empty_evidence_keeps_closed_source_and_records_failed_processing(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "empty.sqlite3", ai_mode="demo", provider=EvidenceProvider("empty"))) as api:
        survey = setup_survey(api)
        conversation = start_with_fixture(api, survey)
        assert api.post(f"/api/conversations/{conversation['id']}/finish").status_code == 200
        saved = ok(api.get(f"/api/conversations/{conversation['id']}"))
        assert saved["status"] == "closed" and saved["processing_status"] == "failed"
        assert saved["messages"] == conversation["messages"]
        assert saved["candidates"] == []
        assert api.get(f"/api/jobs?survey_id={survey['id']}").json()[0]["state"] == "failed"


def test_assistant_quote_cannot_be_confirmed_as_visitor_evidence(tmp_path):
    assert_semantically_invalid_evidence_blocked(tmp_path / "assistant.sqlite3", "assistant")


def test_nonmatching_quote_cannot_be_confirmed_as_visitor_evidence(tmp_path):
    assert_semantically_invalid_evidence_blocked(tmp_path / "quote.sqlite3", "wrong_quote")


def assert_semantically_invalid_evidence_blocked(path, variant):
    with TestClient(create_app(db_path=path, ai_mode="demo", provider=EvidenceProvider(variant))) as api:
        survey = setup_survey(api)
        conversation = start_with_fixture(api, survey)
        finished = ok(api.post(f"/api/conversations/{conversation['id']}/finish"))
        candidate = finished["candidates"][0]
        assert candidate["status"] == "pending"
        assert candidate["validation_issues"]
        assert api.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "expected_revision": 1}).status_code == 422
        unchanged = ok(api.get(f"/api/conversations/{conversation['id']}"))["candidates"][0]
        assert unchanged["revision"] == 1 and unchanged["history"] == []
        assert unchanged["evidence"] == candidate["evidence"]


class NeverCalledLLMProvider:
    origin = "llm"

    def reply(self, *args):
        pytest.fail("モードが異なる会話をLLMへ送信してはいけません")

    def extract(self, *args):
        pytest.fail("モードが異なる会話をLLMで抽出してはいけません")


class SchemaAwareProvider:
    origin = "synthetic_schema_workflow"

    def propose_schema(self, survey):
        return {"fields": [{"id": "rating", "label": "体験の評価", "type": "enum", "options": ["良い", "改善"],
                            "required": False, "confirmation_rule": "明示した評価のみ"}], "categories": ["体験"]}

    def reply(self, survey, schema, messages):
        assert schema["fields"][0]["id"] == "experience_rating"
        assert schema["fields"][0]["options"] == ["満足", "不満"]
        assert schema["categories"] == ["利用体験"]
        return "体験について教えてくださりありがとうございます。"

    def extract(self, survey, schema, messages):
        assert schema["fields"][0]["id"] == "experience_rating"
        assert schema["fields"][0]["options"] == ["満足", "不満"]
        assert schema["categories"] == ["利用体験"]
        user = next(m for m in messages if m["role"] == "user")
        return {"candidates": [{"item_id": "experience_rating", "category": "利用体験", "value": "満足",
                                "summary": "体験に満足した。", "location": None, "sentiment": "positive",
                                "evidence": [{"message_id": user["id"], "quote": user["text"]}]}], "warnings": []}


def test_edited_confirmed_schema_drives_dialogue_and_extraction_without_rebinding(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "schema_flow.sqlite3", ai_mode="demo", provider=SchemaAwareProvider())) as api:
        survey = ok(api.post("/api/surveys", json={"title": "架空の体験調査", "purpose": "体験の評価を収集する"}))
        draft = ok(api.post(f"/api/surveys/{survey['id']}/schema/propose"))
        definition = {"fields": [{**draft["fields"][0], "id": "experience_rating", "options": ["満足", "不満"]}],
                      "categories": ["利用体験"]}
        ok(api.put(f"/api/schemas/{draft['id']}", json=definition))
        schema = ok(api.post(f"/api/schemas/{draft['id']}/confirm"))
        conversation = ok(api.post("/api/conversations", json={"survey_id": survey["id"]}))
        # A later active version must not change the schema of this conversation.
        later = ok(api.post(f"/api/surveys/{survey['id']}/schema/propose"))
        ok(api.post(f"/api/schemas/{later['id']}/confirm"))
        ok(api.post(f"/api/conversations/{conversation['id']}/messages", json={"text": "体験には満足しました。"}))
        finished = ok(api.post(f"/api/conversations/{conversation['id']}/finish"))
        candidate = finished["candidates"][0]
        assert candidate["schema_id"] == schema["id"]
        assert candidate["schema_version"] == schema["version"]
        assert candidate["item_id"] == "experience_rating" and candidate["value"] == "満足"
        assert candidate["validation_issues"] == []
        saved = ok(api.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "expected_revision": 1}))
        assert saved["status"] == "confirmed"


def test_existing_conversation_mode_cannot_change_even_after_completion(tmp_path):
    path = tmp_path / "provenance.sqlite3"
    with TestClient(create_app(db_path=path, ai_mode="demo")) as demo:
        survey = setup_survey(demo)
        active = start_with_fixture(demo, survey)
        completed = start_with_fixture(demo, survey)
        completed = ok(demo.post(f"/api/conversations/{completed['id']}/finish"))
    with TestClient(create_app(db_path=path, ai_mode="llm", provider=NeverCalledLLMProvider())) as llm:
        assert llm.post(f"/api/conversations/{active['id']}/messages", json={"text": "追加の架空発言"}).status_code == 409
        assert llm.post(f"/api/conversations/{active['id']}/finish").status_code == 409
        assert llm.post(f"/api/conversations/{completed['id']}/finish").status_code == 409
        assert ok(llm.get(f"/api/conversations/{active['id']}"))["messages"] == active["messages"]
        assert ok(llm.get(f"/api/conversations/{completed['id']}"))["candidates"] == completed["candidates"]
    with TestClient(create_app(db_path=path, ai_mode="demo")) as restored:
        result = ok(restored.post(f"/api/conversations/{active['id']}/finish"))
        assert result["origin"] == "demo_fixture" and len(result["candidates"]) == 3
