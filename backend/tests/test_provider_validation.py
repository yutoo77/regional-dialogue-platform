"""Provider boundary tests; HTTP is always replaced by in-process synthetic responses."""
import json
from copy import deepcopy

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.fixtures import DEMO_SCHEMA
from backend.app.main import create_app
from backend.app.models import CandidateProposal, SchemaDefinition
from backend.app.providers import DemoProvider, LLMProvider, ProviderError


@pytest.fixture
def llm(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("LLM_MODEL", "synthetic-model")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.invalid/v1")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "10")
    return LLMProvider()


def response(body):
    return httpx.Response(200, json=body, request=httpx.Request("POST", "https://api.example.invalid/v1/chat/completions"))


def test_llm_request_json_mode_and_output_validation(llm, monkeypatch):
    seen = {}

    def post(url, **kwargs):
        seen.update(url=url, **kwargs)
        return response({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(DEMO_SCHEMA)}}]})

    monkeypatch.setattr(httpx, "post", post)
    result = llm.propose_schema({"purpose": "架空調査"})
    assert result == DEMO_SCHEMA
    assert seen["url"].endswith("/v1/chat/completions")
    assert seen["json"]["response_format"] == {"type": "json_object"}
    assert "JSON" in seen["json"]["messages"][0]["content"]


@pytest.mark.parametrize("choice", [
    {"finish_reason": "length", "message": {"content": "{}"}},
    {"finish_reason": "content_filter", "message": {"content": None}},
    {"finish_reason": "stop", "message": {"refusal": "declined", "content": None}},
    {"finish_reason": "stop", "message": {"content": "not JSON"}},
    {"finish_reason": "stop", "message": {"content": '{"fields":[],"categories":[]}'}},
])
def test_invalid_llm_output_fails_without_fallback(llm, monkeypatch, choice):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: response({"choices": [choice]}))
    with pytest.raises(ProviderError):
        llm.propose_schema({"purpose": "架空調査"})


@pytest.mark.parametrize("url", ["http://localhost.evil/v1", "http://127.0.0.1.evil/v1", "ftp://localhost/v1", "https://user:password@example.invalid/v1", "https://["])
def test_invalid_endpoint_never_sends_credentials(llm, monkeypatch, url):
    llm.base_url = url

    def forbidden(*args, **kwargs):
        pytest.fail("不正な接続先へHTTPを送ってはいけません")

    monkeypatch.setattr(httpx, "post", forbidden)
    with pytest.raises(ProviderError):
        llm.propose_schema({})


def test_timeout_error_hides_credentials_and_provider_response(llm, monkeypatch):
    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("synthetic-test-key secret provider content")

    monkeypatch.setattr(httpx, "post", timeout)
    with pytest.raises(ProviderError) as error:
        llm.propose_schema({})
    assert "synthetic-test-key" not in str(error.value)
    assert "secret provider content" not in str(error.value)


def test_nonfinite_proposal_is_rejected_before_storage():
    with pytest.raises(ValidationError):
        CandidateProposal.model_validate({"item_id": "opinion", "category": "景観", "value": float("nan"), "summary": "test", "evidence": [{"message_id": "m", "quote": "test"}]})


class InvalidEvidenceProvider(DemoProvider):
    def extract(self, survey, schema, messages):
        result = super().extract(survey, schema, messages)
        result["candidates"][0]["evidence"][0]["message_id"] = "message_from_other_conversation"
        return result


def test_cross_conversation_evidence_is_preserved_pending_but_cannot_confirm(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "evidence.sqlite3", provider=InvalidEvidenceProvider())) as api:
        survey = api.post("/api/surveys", json={"title": "架空", "purpose": "架空"}).json()
        schema = api.post(f"/api/surveys/{survey['id']}/schema/propose").json()
        api.post(f"/api/schemas/{schema['id']}/confirm")
        conv = api.post("/api/conversations", json={"survey_id": survey["id"]}).json()
        text = api.get("/api/demo/fixtures").json()[0]["messages"][0]
        api.post(f"/api/conversations/{conv['id']}/messages", json={"text": text})
        completed = api.post(f"/api/conversations/{conv['id']}/finish").json()
        candidate = completed["candidates"][0]
        assert candidate["status"] == "pending"
        assert candidate["validation_issues"]
        bad = api.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "expected_revision": 1})
        assert bad.status_code == 422
        rejected = api.patch(f"/api/candidates/{candidate['id']}", json={"status": "rejected", "expected_revision": 1}).json()
        assert rejected["revision"] == 2
        assert rejected["ai_proposal"] == candidate["ai_proposal"]


class FailingReplyProvider(DemoProvider):
    calls = 0

    def reply(self, survey, schema, messages):
        self.calls += 1
        raise ProviderError("模擬的な接続失敗")


def test_failed_reply_preserves_source_and_duplicate_receipt_never_retries_generation(tmp_path):
    provider=FailingReplyProvider()
    with TestClient(create_app(db_path=tmp_path / "failure.sqlite3", provider=provider)) as api:
        survey = api.post("/api/surveys", json={"title": "架空", "purpose": "架空"}).json()
        schema = api.post(f"/api/surveys/{survey['id']}/schema/propose").json()
        api.post(f"/api/schemas/{schema['id']}/confirm")
        conv = api.post("/api/conversations", json={"survey_id": survey["id"]}).json()
        submitted={"text":"架空の発言","client_message_id":"synthetic-send-1"}
        response=api.post(f"/api/conversations/{conv['id']}/messages",json=submitted)
        assert response.status_code==200
        saved=response.json()
        assert saved["response_error"]
        assert saved["messages"][:-1]==conv["messages"]
        user=saved["messages"][-1]
        assert user["role"]=="user" and user["text"]==submitted["text"] and user["reply_state"]=="failed"
        assert provider.calls==1
        duplicate=api.post(f"/api/conversations/{conv['id']}/messages",json=submitted).json()
        assert duplicate["messages"]==saved["messages"] and provider.calls==1
        assert api.get(f"/api/conversations/{conv['id']}").json()["messages"]==saved["messages"]
