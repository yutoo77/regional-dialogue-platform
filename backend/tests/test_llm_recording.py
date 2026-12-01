"""Frozen-evaluation instrumentation exercises synthetic HTTP responses only."""
import json

import httpx
import pytest

from backend.app.fixtures import DEMO_SCHEMA
from backend.app.providers import LLMProvider, ProviderError


@pytest.fixture
def config():
    return {
        "model": "synthetic-model", "base_url": "https://api.example.invalid/v1",
        "reasoning_effort": "none", "timeout_seconds": 10,
        "max_completion_tokens": {"schema": 2400, "dialogue": 500, "extract": 3000},
    }


def response(content, *, finish_reason="stop", status=200):
    return httpx.Response(status, json={"model": "returned-synthetic-model", "usage": {"prompt_tokens": 30, "completion_tokens": 10},
        "choices": [{"finish_reason": finish_reason, "message": {"content": content}}]},
        headers={"x-request-id": "synthetic-request-id"},
        request=httpx.Request("POST", "https://api.example.invalid/v1/chat/completions"))


def test_planning_builds_bounded_request_without_key_or_network(config, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Planning must not send HTTP"))
    provider = LLMProvider(config=config)
    request = provider.build_request("dialogue", {"messages": []})
    assert request["max_completion_tokens"] == 500
    assert request["reasoning_effort"] == "none"
    assert request["store"] is False
    assert "Authorization" not in json.dumps(request)


def test_guard_denial_prevents_network_and_started_event(config, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-instrumentation-key")
    events = []

    def deny(context):
        assert context["task"] == "schema"
        assert context["endpoint"].endswith("/chat/completions")
        raise RuntimeError("approval absent")

    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Denied requests must not send HTTP"))
    provider = LLMProvider(config=config, recorder=events.append, before_request=deny)
    with pytest.raises(RuntimeError, match="approval absent"):
        provider.propose_schema({"purpose": "架空"})
    assert events == []


def test_first_response_and_usage_recorded_without_auth_header(config, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-instrumentation-key")
    events, seen = [], []

    def post(url, **kwargs):
        seen.append(kwargs)
        return response(json.dumps(DEMO_SCHEMA))

    monkeypatch.setattr(httpx, "post", post)
    provider = LLMProvider(config=config, recorder=events.append)
    assert provider.propose_schema({"purpose": "架空"}) == DEMO_SCHEMA
    assert [e["event"] for e in events] == ["started", "response", "completed"]
    assert len({e["call_id"] for e in events}) == 1
    assert events[1]["request_id"] == "synthetic-request-id"
    assert events[2]["usage"]["prompt_tokens"] == 30
    assert events[2]["returned_model"] == "returned-synthetic-model"
    assert seen[0]["follow_redirects"] is False
    assert "synthetic-instrumentation-key" not in json.dumps(events)
    assert "Authorization" not in json.dumps(events)


@pytest.mark.parametrize("content,finish", [("not valid JSON", "stop"), ("{}", "length")])
def test_failed_first_output_preserved_without_repair(config, monkeypatch, content, finish):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-instrumentation-key")
    events, requests = [], []

    def post(*args, **kwargs):
        requests.append(1)
        return response(content, finish_reason=finish)

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(ProviderError):
        LLMProvider(config=config, recorder=events.append).propose_schema({"purpose": "架空"})
    assert len(requests) == 1
    assert [e["event"] for e in events] == ["started", "response", "error"]
    assert events[1]["response"]["choices"][0]["message"]["content"] == content


def test_timeout_keeps_started_record_with_unknown_usage_no_retry(config, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-instrumentation-key")
    events, requests = [], []

    def post(*args, **kwargs):
        requests.append(1)
        raise httpx.ReadTimeout("synthetic-instrumentation-key private upstream details")

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(ProviderError):
        LLMProvider(config=config, recorder=events.append).propose_schema({})
    assert len(requests) == 1
    assert [e["event"] for e in events] == ["started", "error"]
    assert "usage" not in events[-1]
    assert events[-1]["error_type"] == "ReadTimeout"
    assert "private upstream details" not in json.dumps(events)


def test_credentials_echoed_in_upstream_error_are_redacted(config, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-instrumentation-key")
    events = []
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: response("synthetic-instrumentation-key", status=401))
    with pytest.raises(ProviderError):
        LLMProvider(config=config, recorder=events.append).propose_schema({})
    assert "synthetic-instrumentation-key" not in json.dumps(events)
    assert "REDACTED_API_KEY" in json.dumps(events)


def test_reference_expectations_are_not_sent_as_survey_context(config, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-instrumentation-key")
    requests = []

    def post(url, **kwargs):
        requests.append(kwargs["json"])
        return response(json.dumps(DEMO_SCHEMA))

    monkeypatch.setattr(httpx, "post", post)
    LLMProvider(config=config).propose_schema({"purpose": "架空", "expected": "gold-secret-sentinel", "schemas": ["gold-schema-sentinel"]})
    assert "gold-secret-sentinel" not in json.dumps(requests)
    assert "gold-schema-sentinel" not in json.dumps(requests)


def test_invalid_endpoint_cannot_be_persisted_as_metadata(config):
    config["base_url"] = "https://name:private-value@example.invalid/v1?secret=private-value"
    with pytest.raises(ProviderError) as error:
        LLMProvider(config=config).metadata()
    assert "private-value" not in str(error.value)


def test_nonfinite_raw_json_is_retained_as_text_before_validation_failure(config, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-instrumentation-key")
    events = []
    bad = httpx.Response(200, content=b'{"usage":{"prompt_tokens":NaN}}',
        request=httpx.Request("POST", "https://api.example.invalid/v1/chat/completions"))
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: bad)
    with pytest.raises(ProviderError):
        LLMProvider(config=config, recorder=events.append).propose_schema({})
    assert [event["event"] for event in events] == ["started", "response", "error"]
    assert "NaN" in events[1]["response"]["unparsed_text"]
    json.dumps(events, allow_nan=False)
