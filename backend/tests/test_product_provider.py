"""Product connection contracts; all responses are synthetic, network is denied."""
import json

import httpx
import pytest

from backend.app.models import Extraction
from backend.app.providers import LLMProvider, ProviderError
from backend.app.structured import require_explicit_fields, strict_output_schema
from backend.app.usage import RequestAllowance, UsageLimitError


def test_official_key_fallback_and_sol_compatibility(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai-product-key")
    provider = LLMProvider(config={"model": "gpt-6.1-sol", "reasoning_effort": "low"})
    assert provider.key_source == "OPENAI_API_KEY"
    body = provider.build_request("extract", {"messages": [], "schema": {
        "fields": [{"id": "edited_item"}], "categories": ["edited_category"]}})
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["reasoning_effort"] == "low" and body["service_tier"] == "default"
    proposal = body["response_format"]["json_schema"]["schema"]["$defs"]["CandidateProposal"]["properties"]
    assert proposal["item_id"]["enum"] == ["edited_item"]
    assert proposal["category"]["enum"] == ["edited_category"]
    assert "synthetic-openai-product-key" not in json.dumps(body)
    assert LLMProvider(config={"base_url": "https://other.example.invalid/v1"}).key == ""
    provider.reasoning_effort = "none"
    with pytest.raises(ProviderError, match="none"):
        provider.build_request("extract", {})


def test_strict_output_does_not_hide_missing_optional_fields():
    schema = strict_output_schema(Extraction)
    with pytest.raises(ValueError):
        require_explicit_fields({"candidates": []}, schema)
    require_explicit_fields({"candidates": [], "warnings": []}, schema)
    point = schema["$defs"]["ConfirmationPoint"]
    assert set(point["required"]) == {"kind", "question", "evidence", "audience", "resolution"}


def test_allowance_is_persistent_and_counts_failed_attempts(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-openai-product-key")
    monkeypatch.setenv("LLM_REQUEST_LIMIT", "1")
    monkeypatch.setenv("LLM_BUDGET_USD", "1")
    monkeypatch.setenv("LLM_USAGE_PATH", str(tmp_path / "usage.sqlite3"))
    calls = []

    def timeout(*args, **kwargs):
        calls.append(1)
        raise httpx.ReadTimeout("synthetic upstream timeout")

    monkeypatch.setattr(httpx, "post", timeout)
    with pytest.raises(ProviderError):
        LLMProvider().reply({}, {"fields": [], "categories": []}, [])
    # A new provider/process still sees the reservation; no second HTTP call.
    with pytest.raises(ProviderError):
        LLMProvider().reply({}, {"fields": [], "categories": []}, [])
    assert calls == [1]
    assert LLMProvider().allowance.summary()["requests_reserved"] == 1


def test_unknown_price_or_excess_budget_stops_before_reservation(tmp_path):
    budget = RequestAllowance(tmp_path / "usage.sqlite3", 6, 0.001)
    context = {"call_id": "synthetic-1", "task": "schema", "endpoint": "https://api.openai.com/v1/chat/completions", "request": {
        "model": "gpt-6.1-sol", "service_tier": "default", "max_completion_tokens": 4096}}
    with pytest.raises(UsageLimitError):
        budget.reserve(context)
    context["request"]["model"] = "gpt-6.1-sol"
    context["endpoint"] = "https://other.example.invalid/v1/chat/completions"
    with pytest.raises(UsageLimitError):
        budget.reserve(context)
    assert budget.summary()["requests_reserved"] == 0
    context["request"]["model"] = "unknown-model"
    with pytest.raises(UsageLimitError):
        budget.reserve(context)
