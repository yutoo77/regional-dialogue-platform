"""Role routing contracts use synthetic HTTP only and temporary usage ledgers."""
import json
import sqlite3
from copy import deepcopy

import httpx
import pytest
from pydantic import ValidationError

from backend.app.fixtures import DEMO_SCHEMA
from backend.app.models import FacilityAnswerPlan, SummaryOutput
from backend.app.providers import DemoProvider, LLMProvider, ProviderError
from backend.app.structured import require_explicit_fields, strict_output_schema
from backend.app.usage import RequestAllowance


@pytest.fixture(autouse=True)
def isolated_role_configuration(monkeypatch):
    for name in tuple(__import__("os").environ):
        if name.startswith("LLM_") or name == "OPENAI_API_KEY":
            monkeypatch.delenv(name, raising=False)


def upstream(content, *, finish="stop", refusal=None):
    return httpx.Response(200, json={"model": "synthetic-returned", "usage": {"prompt_tokens": 15, "completion_tokens": 7},
        "choices": [{"finish_reason": finish, "message": {"content": json.dumps(content), "refusal": refusal}}]},
        request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))


def sample_summary():
    return {"claims": [{"kind": "concern", "text": "案内板を見つけにくかったという声です。",
        "supporting_observation_ids": ["o1"], "supporting_evidence": [
            {"observation_id": "o1", "message_id": "m1", "quote": "案内板が見つからなかった"}],
        "interpretation_type": "direct", "topic_id": None}], "topic_relations": []}


def test_roles_inherit_common_settings_and_override_independently(monkeypatch):
    monkeypatch.setenv("LLM_DIALOGUE_MODEL", "synthetic-dialogue")
    monkeypatch.setenv("LLM_DIALOGUE_REASONING_EFFORT", "none")
    monkeypatch.setenv("LLM_DIALOGUE_RESPONSE_FORMAT", "json_object")
    monkeypatch.setenv("LLM_DIALOGUE_TIMEOUT_SECONDS", "12")
    monkeypatch.setenv("LLM_DIALOGUE_MAX_OUTPUT_TOKENS", "500")
    provider = LLMProvider(config={"roles": {"summary": {"model": "synthetic-summary", "timeout_seconds": 30}}})
    common_before = (provider.model, provider.reasoning_effort, provider.timeout)
    dialogue = provider.build_request("dialogue", {})
    summary = provider.build_request("summary", {})
    extract = provider.build_request("extract", {})
    assert (dialogue["model"], dialogue["reasoning_effort"], dialogue["max_completion_tokens"]) == ("synthetic-dialogue", "none", 500)
    assert dialogue["response_format"]["type"] == "json_object"
    assert summary["model"] == "synthetic-summary" and summary["reasoning_effort"] == "low"
    assert extract["model"] == common_before[0]
    assert (provider.model, provider.reasoning_effort, provider.timeout) == common_before
    roles = provider.metadata()["roles"]
    assert set(roles) == {"schema", "dialogue", "extract", "summary", "knowledge_route", "knowledge_assess",
                          "guidance", "semantic_group"}
    assert roles["guidance"]["model"] == roles["dialogue"]["model"]
    assert roles["dialogue"]["timeout_seconds"] == 12
    assert roles["summary"]["prompt_version"] and roles["summary"]["task"] == "summary"
    assert "key" not in json.dumps(roles).lower()


def test_role_transport_uses_its_timeout_endpoint_and_credentials(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-official-key")
    monkeypatch.setenv("LLM_SUMMARY_API_KEY", "synthetic-role-key")
    calls, events = [], []
    provider = LLMProvider(config={"roles": {"summary": {"base_url": "https://other.example.invalid/v1/", "timeout_seconds": 21}}}, recorder=events.append)

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return upstream(sample_summary())

    monkeypatch.setattr(httpx, "post", post)
    assert provider.summarize({"observations": []}) == sample_summary()
    assert calls[0][0] == "https://other.example.invalid/v1/chat/completions"
    assert calls[0][1]["timeout"] == 21
    assert calls[0][1]["headers"]["Authorization"] == "Bearer synthetic-role-key"
    assert events[-1]["task"] == "summary" and events[-1]["settings"]["timeout_seconds"] == 21
    assert events[-1]["usage"]["completion_tokens"] == 7
    assert "synthetic-role-key" not in json.dumps(events)


def test_guidance_and_semantic_roles_reserve_under_one_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-official-key")
    monkeypatch.setenv("LLM_GUIDANCE_MODEL", "gpt-6-luna")
    monkeypatch.setenv("LLM_GUIDANCE_REASONING_EFFORT", "none")
    events = []
    provider = LLMProvider(config={"model": "gpt-6.2-sol", "roles": {
        "semantic_group": {"reasoning_effort": "medium"}}}, recorder=events.append)
    provider.allowance = RequestAllowance(tmp_path / "roles.sqlite3", 2, 1)

    def post(url, **kwargs):
        body = kwargs["json"]
        if body["model"] == "gpt-6-luna":
            assert body["reasoning_effort"] == "none"
            return upstream(FacilityAnswerPlan(statement_ids=["s1"]).model_dump())
        assert body["model"] == "gpt-6.2-sol" and body["reasoning_effort"] == "medium"
        return upstream({"target_id": None, "relation": "uncertain", "label": ""})

    monkeypatch.setattr(httpx, "post", post)
    assert provider.plan_guidance("休憩所は？", [{"role": "user", "text": "休憩所は？"}], {})["statement_ids"] == ["s1"]
    assert provider.assess_semantic_topic({"incoming": {}, "options": []})["relation"] == "uncertain"
    assert [event["task"] for event in events if event["event"] == "started"] == ["guidance", "semantic_group"]
    assert provider.allowance.summary()["requests_reserved"] == 2


def test_official_key_is_never_forwarded_to_custom_role_endpoint(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-official-key")
    provider = LLMProvider(config={"roles": {"summary": {"base_url": "https://other.example.invalid/v1"}}})
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("No explicit credential for custom endpoint"))
    with pytest.raises(ProviderError, match="API_KEY"):
        provider.summarize({"observations": []})
    # Building a request for planning must not require or expose a credential.
    assert "synthetic-official-key" not in json.dumps(provider.build_request("summary", {}))


def test_input_bound_rejects_before_reservation_or_transport(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    monkeypatch.setenv("LLM_REQUEST_LIMIT", "6")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_USAGE_PATH", str(tmp_path / "usage.sqlite3"))
    provider = LLMProvider(config={"roles": {"summary": {"max_input_bytes": 1024}}})
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Overlong request must not send HTTP"))
    with pytest.raises(ProviderError, match="入力上限"):
        provider.summarize({"observations": []})
    assert provider.allowance.summary()["requests_reserved"] == 0


def test_one_persistent_allowance_covers_every_role(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    monkeypatch.setenv("LLM_REQUEST_LIMIT", "2")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_USAGE_PATH", str(tmp_path / "usage.sqlite3"))
    calls = []

    def post(url, **kwargs):
        task = kwargs["json"]["response_format"]["json_schema"]["name"]
        calls.append(task)
        return upstream(DEMO_SCHEMA if task == "regional_schema" else sample_summary())

    monkeypatch.setattr(httpx, "post", post)
    provider = LLMProvider()
    provider.propose_schema({"purpose": "架空"})
    provider.summarize({"observations": []})
    with pytest.raises(ProviderError, match="上限"):
        LLMProvider().route_knowledge({"text": "休憩所はどこですか"})
    assert calls == ["regional_schema", "regional_summary"]
    assert provider.allowance.summary()["requests_reserved"] == 2
    assert {row["task"] for row in provider.allowance.by_task()} == {"schema", "summary"}
    executions = provider.allowance.executions()
    assert len(executions) == 2 and all(item["state"] == "succeeded" for item in executions)
    assert {item["task"] for item in executions} == {"schema", "summary"}
    assert all(item["prompt_version"] and item["usage"]["prompt_tokens"] == 15 for item in executions)


def test_unknown_model_can_be_planned_but_not_charged(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    monkeypatch.setenv("LLM_REQUEST_LIMIT", "6")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_USAGE_PATH", str(tmp_path / "usage.sqlite3"))
    provider = LLMProvider(config={"roles": {"summary": {"model": "unknown-price-model"}}})
    assert provider.build_request("summary", {})["model"] == "unknown-price-model"
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Unknown price must not send HTTP"))
    with pytest.raises(ProviderError, match="費用上限"):
        provider.summarize({"observations": []})
    assert provider.allowance.summary()["requests_reserved"] == 0


def test_strict_summary_requires_evidence_and_valid_local_relationships():
    valid = sample_summary()
    assert SummaryOutput.model_validate(valid).model_dump() == valid
    schema = strict_output_schema(SummaryOutput)
    require_explicit_fields(valid, schema)
    with pytest.raises(ValueError):
        require_explicit_fields({"claims": []}, schema)
    for broken in ("missing_evidence", "foreign_evidence", "duplicate_ids"):
        output = deepcopy(valid)
        claim = output["claims"][0]
        if broken == "missing_evidence":
            claim["supporting_evidence"] = []
        elif broken == "foreign_evidence":
            claim["supporting_evidence"][0]["observation_id"] = "other"
        else:
            claim["supporting_observation_ids"].append("o1")
        with pytest.raises(ValidationError):
            SummaryOutput.model_validate(output)
    # Existence and semantic support must still be checked against saved data.
    fabricated = deepcopy(valid)
    fabricated["claims"][0]["text"] = "無関係な主張"
    assert SummaryOutput.model_validate(fabricated)


@pytest.mark.parametrize("finish,refusal", [("length", None), ("stop", "cannot comply")])
def test_summary_refusal_or_incomplete_output_is_not_repaired(monkeypatch, finish, refusal):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    calls = []
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: calls.append(1) or upstream(sample_summary(), finish=finish, refusal=refusal))
    with pytest.raises(ProviderError, match="完全な結果"):
        LLMProvider().summarize({"observations": []})
    assert calls == [1]


def test_extraction_never_receives_assistant_guidance_as_visitor_evidence(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    requests = []
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: requests.append(kw["json"]) or upstream({"candidates": [], "warnings": []}))
    LLMProvider().extract({}, {}, [{"id": "u", "role": "user", "text": "ベンチが見つからなかった"},
                                  {"id": "a", "role": "assistant", "text": "OFFICIAL_GUIDANCE_SENTINEL"}])
    assert "OFFICIAL_GUIDANCE_SENTINEL" not in json.dumps(requests)


def test_demo_summary_uses_only_supplied_saved_observations():
    payload = {"observations": [{"id": "o1", "summary": "案内板が見つからなかった", "sentiment": "negative",
                               "evidence": [{"message_id": "m1", "quote": "案内板が見つからなかった"}]}]}
    original = deepcopy(payload)
    provider = DemoProvider()
    result = provider.summarize(payload)
    assert result["claims"][0]["supporting_observation_ids"] == ["o1"]
    assert result["claims"][0]["supporting_evidence"][0]["quote"] == payload["observations"][0]["evidence"][0]["quote"]
    assert result["topic_relations"] == [] and payload == original
    assert provider.task_metadata("summary")["provider"] == "demo_fixture"


def test_execution_log_preserves_old_reservations_and_drops_upstream_secret_echoes(tmp_path, monkeypatch):
    path = tmp_path / "usage.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE requests(call_id TEXT PRIMARY KEY,task TEXT,model TEXT,reserved_usd REAL,input_bound INTEGER,output_bound INTEGER,created_at TEXT)")
        conn.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?)", ("historical", "extract", "historical-model", 0.1, 1, 2, "historical-time"))
        before = conn.execute("SELECT * FROM requests").fetchall()
    budget = RequestAllowance(path, 3, 1)
    assert budget.executions() == []
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key-do-not-record")
    monkeypatch.setenv("LLM_REQUEST_LIMIT", "3")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_USAGE_PATH", str(path))
    raw = {"model": "synthetic-key-do-not-record", "usage": {"prompt_tokens": 10, "completion_tokens": 2,
        "private_echo": "synthetic-key-do-not-record", "prompt_tokens_details": {"cached_tokens": 5, "input": "PRIVATE_INPUT"}},
        "choices": [{"finish_reason": "stop", "message": {"content": "invalid output containing PRIVATE_INPUT"}}]}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json=raw,
        request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")))
    provider = LLMProvider()
    with pytest.raises(ProviderError):
        provider.summarize({"observations": [], "private_input": "PRIVATE_INPUT"})
    entry = provider.allowance.executions()[0]
    assert entry["state"] == "failed" and entry["error_kind"] == "output_validation"
    assert entry["returned_model"] is None
    assert entry["usage"] == {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 5}}
    assert "PRIVATE_INPUT" not in json.dumps(entry) and "synthetic-key-do-not-record" not in json.dumps(entry)
    assert entry["settings"]["model"] == "gpt-6.1-sol" and entry["prompt_version"]
    assert provider.allowance.summary()["requests_reserved"] == 2
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT * FROM requests WHERE call_id='historical'").fetchall() == before
        conn.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO executions(call_id,task,model,settings_json,state,created_at,updated_at) VALUES ('orphan','summary','model','{}','reserved','now','now')")


def test_timeout_execution_keeps_reservation_and_records_unknown_usage(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    monkeypatch.setenv("LLM_REQUEST_LIMIT", "1")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_USAGE_PATH", str(tmp_path / "usage.sqlite3"))
    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("PRIVATE_EXCEPTION")
    monkeypatch.setattr(httpx, "post", timeout)
    provider = LLMProvider()
    with pytest.raises(ProviderError):
        provider.summarize({"observations": []})
    entry = provider.allowance.executions()[0]
    assert entry["state"] == "failed" and entry["usage"] is None
    assert entry["error_kind"] == "connection_or_validation" and entry["elapsed_ms"] >= 0
    assert "PRIVATE_EXCEPTION" not in json.dumps(entry)
    assert provider.allowance.summary()["requests_reserved"] == 1


def test_post_request_log_failure_does_not_discard_valid_response_or_trigger_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    monkeypatch.setenv("LLM_REQUEST_LIMIT", "1")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_USAGE_PATH", str(tmp_path / "usage.sqlite3"))
    provider, calls = LLMProvider(), []
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: calls.append(1) or upstream(sample_summary()))
    def fail_log(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic lock")
    monkeypatch.setattr(provider.allowance, "record_execution", fail_log)
    assert provider.summarize({"observations": []}) == sample_summary()
    entry = provider.allowance.executions()[0]
    assert entry["state"] == "reserved" and entry["usage"] is None
    assert provider.allowance.summary()["requests_reserved"] == 1 and calls == [1]


@pytest.mark.parametrize("role", ["schema", "dialogue", "extract", "summary", "knowledge_route", "knowledge_assess"])
def test_incompatible_reasoning_is_rejected_for_each_role(role):
    provider = LLMProvider(config={"roles": {role: {"reasoning_effort": "none"}}})
    with pytest.raises(ProviderError, match="none"):
        provider.build_request(role, {})


def test_schema_generation_proposes_usable_icons_in_the_existing_request(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-role-key")
    calls = []
    new_schema = {
        **DEMO_SCHEMA,
        "categories": ["展示", "解説", "説明", "設備", "順路", " 展示 "],
        "category_icons": [
            {"category": "展示", "icon": "exhibition"},
            {"category": "順路", "icon": "https://invalid.example/untrusted.svg"},
            {"category": "解説", "icon": "reception"},
            {"category": "解説", "icon": "question"},
            {"category": "架空の未登録分類", "icon": "rest"},
            {"category": "説明", "icon": ["not-an-icon-id"]},
            None,
        ],
    }

    def post(_url, **kwargs):
        calls.append(kwargs["json"])
        return upstream(new_schema)

    monkeypatch.setattr(httpx, "post", post)
    result = LLMProvider().propose_schema({"purpose": "展示と順路の体験を確認する"})
    assert len(calls) == 1
    transport = calls[0]["response_format"]["json_schema"]
    assert transport["name"] == "regional_schema"
    assert "category_icons" in transport["schema"]["required"]
    assert "exhibition" in transport["schema"]["$defs"]["CategoryIconProposal"]["properties"]["icon"]["enum"]
    assert result["categories"] == ["展示", "解説", "説明", "設備", "順路", "その他"]
    assert result["category_icons"] == [
        {"category": "展示", "icon": "exhibition"},
        {"category": "順路", "icon": "default"},
        {"category": "解説", "icon": "default"},
        {"category": "説明", "icon": "default"},
    ]
