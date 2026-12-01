"""Small product-boundary checks; external generation is replaced in process."""
import json
from copy import deepcopy

import httpx
import pytest
from pydantic import ValidationError

from backend.app.fixtures import FIXTURES
from backend.app.models import DialogueReply, Extraction, SchemaDefinition
from backend.app.providers import DemoProvider, LLMProvider, ProviderError
from backend.app.structured import strict_output_schema


def test_legacy_models_are_readable_without_faking_human_confirmation():
    old = {"fields": [{"id": "opinion", "label":"意見"}], "categories":["その他"]}
    schema = SchemaDefinition.model_validate(old)
    assert schema.opening_prompt and schema.follow_up_policy
    proposal = Extraction.model_validate({"candidates":[{"item_id":"opinion","category":"その他","value":"声","summary":"声","evidence":[{"message_id":"m","quote":"声"}]}]}).candidates[0]
    assert proposal.needs_confirmation is False
    assert proposal.attributes == []
    assert "enum" not in strict_output_schema(Extraction)["$defs"]["CandidateProposal"]["properties"]["needs_confirmation"]


def test_presentation_has_limited_authority_and_text_cannot_be_repaired():
    result = DialogueReply.model_validate({"text":"お話を受け取りました。","interaction":"execute_code","presentation":{"expression":"angry","gesture":"download","intensity":1}})
    assert result.presentation.model_dump() == {"expression":"neutral","gesture":"none","intensity":0.0}
    assert result.interaction == "acknowledge"
    for text in (None,"","   "):
        with pytest.raises(ValidationError):
            DialogueReply.model_validate({"text":text,"presentation":{"expression":"neutral","gesture":"none","intensity":0}})


def test_transport_sanitizes_only_bad_display_metadata(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY","synthetic-test-value-key")
    monkeypatch.delenv("LLM_REQUEST_LIMIT",raising=False)
    monkeypatch.delenv("LLM_BUDGET_USD",raising=False)
    provider = LLMProvider(config={"model":"gpt-6.1-sol","reasoning_effort":"low","response_format":"json_schema"})
    reply={"text":"それは気になったのですね。","interaction":"acknowledge","presentation":{"expression":"bad","gesture":"arbitrary_url","intensity":42},"knowledge_source_ids":[]}
    def response(*args, **kwargs):
        assert kwargs["json"]["max_completion_tokens"] == 1536
        return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(reply)}}]},request=httpx.Request("POST","https://api.openai.com/v1/chat/completions"))
    monkeypatch.setattr(httpx,"post",response)
    result=provider.reply({}, {}, [])
    assert result["text"]==reply["text"] and result["presentation"]["intensity"]==0
    reply["text"]=""
    with pytest.raises(ProviderError):
        provider.reply({}, {}, [])


def test_synthetic_event_attributes_remain_on_one_report_and_keep_uncertainty():
    provider=DemoProvider()
    fixture=next(f for f in FIXTURES if f["id"]=="event_attributes")
    before=deepcopy(fixture)
    messages=[{"id":"user_1","role":"user","text":fixture["messages"][0]}]
    result=provider.extract({}, {}, messages)
    assert len(result["candidates"])==2
    event=result["candidates"][0]
    attrs={a["name"]:a for a in event["attributes"]}
    assert attrs["quantity"]["value"]==3 and attrs["quantity"]["raw_text"]=="3本くらい" and attrs["quantity"]["approximate"]
    assert attrs["time_expression"]["value"]=="朝9時頃"
    assert all(e["quote"] in messages[0]["text"] for a in attrs.values() for e in a["evidence"])
    assert fixture==before
    reply=provider.reply({}, {}, [{"role":"user","text":"これ以上は答えたくないです。"}])
    assert reply["interaction"]=="thanks" and "？" not in reply["text"]
