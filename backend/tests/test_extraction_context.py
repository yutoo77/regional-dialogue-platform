"""Contextual extraction through local storage and a captured provider request."""
import json

import httpx
import pytest

from backend.app.extraction_context import BATCH_VERSION, LEGACY_VERSION, VERSION
from backend.app.models import Extraction
from backend.app.observations import eligible
from backend.app.providers import LLMProvider
from backend.app.service import Service
from backend.app.store import Store


def ready_service(tmp_path, provider, *, character_profiles=True):
    store = Store(tmp_path / "extraction.sqlite3")
    survey = {"id": "survey", "title": "架空の展示館", "purpose": "展示体験", "active_schema_id": "schema",
              "reference_material": "OFFICIAL_REFERENCE_SENTINEL"}
    schema = {"id": "schema", "survey_id": "survey", "version": 1, "status": "active", "categories": ["展示"],
              "fields": [{"id": "opinion", "label": "意見", "type": "string", "options": [], "required": False}]}
    with store.transaction() as conn:
        store.put(conn, "survey", survey)
        store.put(conn, "schema", schema)
    return Service(store, provider, character_profiles=character_profiles)


def seed_turns(service, messages):
    conversation = service.create_conversation("survey")
    with service.store.transaction() as conn:
        current = service.require(conn, "conversation", conversation["id"])
        current["messages"].extend(messages)
        service.store.put(conn, "conversation", current)
    return conversation


def visitor(id, text):
    return {"id": id, "role": "user", "text": text}


def guide(id, replying_to, text):
    return {"id": id, "role": "assistant", "in_reply_to": replying_to, "text": text}


def candidate(summary, *evidence):
    return {"item_id": "opinion", "category": "展示", "value": summary, "summary": summary,
            "sentiment": "positive", "kind": "appreciation",
            "evidence": [{"message_id": id, "quote": quote} for id, quote in evidence]}


def test_job_binds_qualified_yes_and_holds_unlicensed_context(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-contextual-extract")
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    provider = LLMProvider()
    captured = []
    provider.before_request = captured.append
    service = ready_service(tmp_path, provider)
    messages = [
        visitor("v1", "展示の説明についてです。"),
        guide("a1", "v1", "展示の説明は分かりやすかったですか？"),
        visitor("v2", "はい。"),
        visitor("v3", "案内板のことです。"),
        guide("a2", "v3", "案内板がなかったですか？"),
        visitor("v4", "はい、たぶん。"),
        guide("a3", "v4", "OFFICIAL_ASSISTANT_SENTINEL"),
        visitor("v5", "座席が見つからなくて困りました。"),
        visitor("v6", "今の話は取り消します。"),
        visitor("v7", "模型を触りました。"),
        visitor("v8", "それが面白かったです。"),
        visitor("v9", "プリズム展示を見ました。"),
        guide("a4", "v9", "すごく良かったですよね？"),
        visitor("v10", "ええ。"),
    ]
    proposals = [
        candidate("展示の説明は分かりやすかった", ("v1", "展示の説明"), ("v2", "はい")),
        candidate("案内板がなかった", ("v3", "案内板"), ("v4", "はい、たぶん")),
        candidate("座席を見つけられなかった", ("v5", "座席が見つからなくて困りました")),
        candidate("模型を触れたことが面白かった", ("v7", "模型を触りました"), ("v8", "それが面白かった")),
        candidate("別の模型を触れたことが面白かった", ("v8", "それが面白かった")),
        candidate("模型を触れたことが面白かった", ("v7", "模型を触りました。"), ("v8", "それが面白かった")),
        candidate("プリズム展示を見ました", ("v9", "プリズム展示を見ました"), ("v10", "ええ")),
    ]
    proposals[1].update(kind="problem", sentiment="negative")
    proposals[2].update(kind="problem", sentiment="negative")

    def respond(url, **kwargs):
        output = Extraction(candidates=proposals).model_dump()
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(output)}}]})

    monkeypatch.setattr(httpx, "post", respond)
    conversation = seed_turns(service, messages)
    job_id = service.close(conversation["id"])["processing_job_id"]
    job = service.run_job(job_id)
    assert job["state"] == "succeeded" and job["extraction_context_version"] == VERSION
    assert len(captured) == 1 and captured[0]["settings"]["prompt_version"] == VERSION
    request = captured[0]["request"]
    payload = json.loads(request["messages"][1]["content"])
    assert {message["id"] for message in payload["messages"]} == {item["id"] for item in messages if item["role"] == "user"}
    assert "reference_material" not in payload["survey"]
    assert "OFFICIAL_ASSISTANT_SENTINEL" not in str(payload) and "OFFICIAL_REFERENCE_SENTINEL" not in str(payload)
    assert {cue.get("affirming_visitor_message_id") for cue in payload["reply_context"] if cue["kind"] == "short_confirmation"} == {"v2"}
    assert payload["withdrawn_visitor_message_ids"] == ["v5"]
    view = service.get_conversation(conversation["id"])
    assert [eligible(item) for item in view["candidates"]] == [True, False, False, True, False, False]
    assert view["candidates"][2]["ai_proposal"]["summary"] == proposals[2]["summary"]
    merged = view["candidates"][3]
    assert merged["ai_proposal"]["evidence"] == proposals[3]["evidence"]
    assert merged["additional_ai_proposals"][0]["evidence"] == proposals[5]["evidence"]
    assert service.run_job(job_id)["state"] == "succeeded" and len(captured) == 1


@pytest.mark.parametrize("previous, expected_subject, context_version", [
    ("見学の途中で座れる場所がもっとあると助かります。休憩所はどこですか？", "休憩所", VERSION),
    ("屋上の展望デッキの場所はどちらですか。", "屋上の展望デッキ", VERSION),
    ("休憩所はどこですか？授乳室はどこですか？", None, VERSION),
    ("休憩所と授乳室はどこですか？", None, VERSION),
    ("休憩所や授乳室はどこですか？", None, VERSION),
    ("少し休みたいです。", None, VERSION),
    ("休憩所はどこですか？", None, LEGACY_VERSION),
])
def test_contextual_inquiry_uses_only_a_single_visitor_named_subject(tmp_path, monkeypatch, previous, expected_subject, context_version):
    monkeypatch.setenv("LLM_API_KEY", "test-contextual-extract")
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    captured = []
    service = ready_service(tmp_path, LLMProvider(before_request=captured.append))
    source = "ひとりですが、そこは何時まで使えて、料金もかかりますか？"
    raw = candidate("「そこ」の利用料金についての質問。", ("question", source))
    raw.update(kind="inquiry", sentiment="neutral")
    result = Extraction(candidates=[raw]).model_dump()

    def respond(url, **_):
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(result)}}]})

    monkeypatch.setattr(httpx, "post", respond)
    messages = [visitor("prior", previous), guide("guide", "prior", "屋内休憩室は南入口です。"),
                visitor("question", source)]
    conversation = seed_turns(service, messages)
    if context_version == LEGACY_VERSION:
        with service.store.transaction() as conn:
            old_conversation = service.require(conn, "conversation", conversation["id"])
            old_conversation["extraction_context_version"] = LEGACY_VERSION
            service.store.put(conn, "conversation", old_conversation)
    assert service.run_job(service.close(conversation["id"])["processing_job_id"])["state"] == "succeeded"
    saved = service.get_conversation(conversation["id"])
    opinion, = saved["candidates"]
    payload = json.loads(captured[0]["request"]["messages"][1]["content"])
    assert captured[0]["settings"]["prompt_version"] == context_version
    assert ("visitor_inquiry_referenceがある質問" in captured[0]["request"]["messages"][0]["content"]) == (context_version == VERSION)
    assert opinion["ai_proposal"] == result["candidates"][0]
    assert saved["messages"][1:] == messages
    assert opinion["information_type"] == "inquiry" and eligible(opinion)
    assert opinion["location"] is None
    if expected_subject:
        ref, = payload["reply_context"]
        assert ref["kind"] == "visitor_inquiry_reference" and ref["subject"] == expected_subject
        assert opinion["summary"] == opinion["value"] == f"{expected_subject}の利用料金についての質問。"
        assert opinion["evidence"] == [{"message_id": "prior", "quote": ref["subject_quote"]}, *raw["evidence"]]
        edited = service.review(opinion["id"], {"expected_revision": 1, "summary": "利用料金を確認したいという質問。"})
        assert edited["summary"] == "利用料金を確認したいという質問。"
        assert edited["evidence"] == opinion["evidence"] and edited["ai_proposal"] == opinion["ai_proposal"]
    else:
        assert payload["reply_context"] == []
        assert opinion["summary"] == raw["summary"] and opinion["evidence"] == raw["evidence"]


@pytest.mark.parametrize("previous", ["休憩所はどこですか？", "少し休みたいです。"])
def test_contextual_inquiry_holds_a_model_only_subject(tmp_path, monkeypatch, previous):
    monkeypatch.setenv("LLM_API_KEY", "test-contextual-extract")
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    service = ready_service(tmp_path, LLMProvider())
    source = "ひとりですが、そこは何時まで利用できますか？"
    raw = candidate("授乳室の営業時間についての質問。", ("v2", source))
    raw.update(kind="inquiry", sentiment="neutral")
    result = Extraction(candidates=[raw]).model_dump()

    def respond(url, **_):
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(result)}}]})

    monkeypatch.setattr(httpx, "post", respond)
    messages = [visitor("v1", previous), guide("a1", "v1", "授乳室は3階にあります。"), visitor("v2", source)]
    conversation = seed_turns(service, messages)
    assert service.run_job(service.close(conversation["id"])["processing_job_id"])["state"] == "succeeded"
    opinion, = service.get_conversation(conversation["id"])["candidates"]
    assert not eligible(opinion) and opinion["aggregation_status"] == "held"
    assert "問い合わせの対象" in opinion["validation_issues"][0]
    assert opinion["evidence"] == raw["evidence"] and opinion["ai_proposal"] == result["candidates"][0]
    edited = service.review(opinion["id"], {"expected_revision": 1, "summary": "利用時間についての質問。", "status": "confirmed"})
    assert eligible(edited) and edited["human_review"] == "verified"


def test_timing_in_location_fields_is_isolated_without_holding_the_opinion(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-contextual-extract")
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    service = ready_service(tmp_path, LLMProvider())
    first = "展示を見終えたところで出口の表示に気づかなかったです。"
    second = "角を曲がったところで床が滑りやすかったです。"
    timing = "展示を見終えたところ"
    false_place = candidate(first, ("v1", first))
    false_place.update(location=timing, kind="problem", sentiment="negative", attributes=[
        {"name": "location", "label": "場所", "value": timing, "raw_text": timing, "evidence": false_place["evidence"]},
        {"name": "time", "label": "時点", "value": timing, "raw_text": timing, "evidence": false_place["evidence"]},
    ])
    real_place = candidate(second, ("v2", second))
    real_place.update(location="角を曲がったところ", kind="problem", sentiment="negative")
    result = Extraction(candidates=[false_place, real_place]).model_dump()

    def respond(url, **_):
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(result)}}]})

    monkeypatch.setattr(httpx, "post", respond)
    conversation = seed_turns(service, [visitor("v1", first), visitor("v2", second)])
    assert service.run_job(service.close(conversation["id"])["processing_job_id"])["state"] == "succeeded"
    held_field, intact_place = service.get_conversation(conversation["id"])["candidates"]
    assert eligible(held_field) and held_field["location"] is None and held_field["summary"] == first
    assert "時点" in held_field["field_evidence_issues"]["location"]
    assert held_field["ai_proposal"]["location"] == timing
    assert [attr["name"] for attr in held_field["attributes"]] == ["time"]
    assert [attr["name"] for attr in held_field["quarantined_attributes"]] == ["location"]
    assert eligible(intact_place) and intact_place["location"] == real_place["location"]
    corrected = service.review(held_field["id"], {"expected_revision": 1, "location": "出口"})
    assert corrected["location"] == "出口" and corrected["ai_proposal"]["location"] == timing


def test_long_extraction_stops_before_any_provider_call(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-contextual-extract")
    monkeypatch.setenv("LLM_EXTRACT_MAX_INPUT_BYTES", "22000")
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    provider = LLMProvider()
    captured = []
    provider.before_request = captured.append

    def forbidden(*args, **kwargs):
        raise AssertionError("oversize extraction must fail before HTTP")

    monkeypatch.setattr(httpx, "post", forbidden)
    service = ready_service(tmp_path, provider)
    messages = [visitor("unsplittable", "展示の説明を見ました。" * 280)]
    conversation = seed_turns(service, messages)
    job_id = service.close(conversation["id"])["processing_job_id"]
    job = service.run_job(job_id)
    assert job["state"] == "failed" and not job["retryable"]
    assert "AIへの送信は行っていません" in job["error"]
    assert not captured
    assert service.get_conversation(conversation["id"])["messages"][1:] == messages


@pytest.mark.parametrize("second_batch_error", [None, "upstream", "evidence_scope"])
def test_long_extraction_preflights_whole_turns_and_publishes_only_completed_batch_set(tmp_path, monkeypatch, second_batch_error):
    monkeypatch.setenv("LLM_API_KEY", "test-contextual-extract")
    monkeypatch.setenv("LLM_EXTRACT_MAX_INPUT_BYTES", "22000")
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    captured = []
    provider = LLMProvider(before_request=captured.append)
    service = ready_service(tmp_path, provider)
    notes = {"early": "模型を動かせて楽しかった。", "late": "写真の説明が読みやすかった。"}
    messages = [visitor("early", notes["early"])]
    messages.extend(visitor(f"filler-{index}", "展示を見ました。" * 36) for index in range(14))
    messages.extend([visitor("late", notes["late"]), visitor("correction", "訂正です。売店の話ではなく展示のことです。")])
    allowed = {message["id"]: message["text"] for message in messages}
    batches = []

    def respond(url, **kwargs):
        body = kwargs["json"]
        assert len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode()) <= 22000
        payload = json.loads(body["messages"][1]["content"])
        visible = {message["id"]: message["text"] for message in payload["messages"]}
        primary = payload["batch"]["primary_visitor_message_ids"]
        assert all(allowed[identifier] == exact_text for identifier, exact_text in visible.items())
        assert visible["correction"] == allowed["correction"] and visible["late"] == notes["late"]
        first_primary = next(index for index, turn in enumerate(messages) if turn["id"] == primary[0])
        if first_primary:
            assert messages[first_primary - 1]["id"] in visible
        batches.append(primary)
        if second_batch_error == "upstream" and len(batches) == 2:
            return httpx.Response(503, request=httpx.Request("POST", url))
        proposals = [candidate(notes[identifier], (identifier, notes[identifier])) for identifier in primary if identifier in notes]
        if second_batch_error == "evidence_scope" and len(batches) == 2:
            proposals = [candidate(notes["late"], ("other-conversation", notes["late"]))]
        output = Extraction(candidates=proposals).model_dump()
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(output)}}]})

    monkeypatch.setattr(httpx, "post", respond)
    conversation = seed_turns(service, messages)
    job_id = service.close(conversation["id"])["processing_job_id"]
    job = service.run_job(job_id)
    assert {event["settings"]["prompt_version"] for event in captured} == {BATCH_VERSION}
    view = service.get_conversation(conversation["id"])
    assert view["messages"][1:] == messages
    if second_batch_error:
        assert len(captured) == 2 and job["state"] == "failed" and job["retryable"]
        assert "再試行すると全体を処理します" in job["error"]
        assert view["candidates"] == []
    else:
        assert 2 <= len(captured) <= 4 and job["state"] == "succeeded"
        assert [identifier for batch in batches for identifier in batch] == list(allowed)
        assert [item["summary"] for item in view["candidates"] if eligible(item)] == list(notes.values())
    service.run_job(job_id)
    assert len(captured) == len(batches)
