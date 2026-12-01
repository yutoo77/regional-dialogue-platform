import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.models import FacilityAnswerPlan, SchemaProposal
from backend.app.natural_guidance import NaturalFacilityAnswer, render_natural_answer, render_natural_answer_diagnostic
from backend.tests.test_knowledge_workflow import ok, project, send, start
from backend.tests.test_live_integrated_contract import live_transport, reply


@pytest.mark.parametrize(("mode", "wrong", "group", "updated"), [
    ("sealed", False, False, False),
    ("natural", False, False, False),
    ("natural", True, False, False),
    ("natural", False, True, False),
    ("natural", False, False, True),
])
def test_comparable_guidance_on_the_same_document(tmp_path, live_transport, monkeypatch, mode, wrong, group, updated):
    monkeypatch.setenv("RDP_KNOWLEDGE_SEARCH", "legacy")
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "rules")
    monkeypatch.setenv("RDP_GUIDANCE_ANSWER", mode)
    app = create_app(db_path=tmp_path / "natural.sqlite3", ai_mode="llm", provider=live_transport)
    location = "休憩所は東入口にあります。"
    condition = "ただし、団体利用には事前予約が必要です。"
    content = location + condition
    visitor = ("団体で利用します。" if group else "一人で来ました。") + "星座模型が面白かったです。休憩所はどこですか？"
    spoken = "休憩所なら北口ですよ。" if wrong else "休憩所なら東入口ですよ。"
    tasks = []

    def post(url, **kwargs):
        body = kwargs["json"]
        task = body["response_format"]["json_schema"]["name"]
        tasks.append(task)
        if task == "regional_schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
        payload = json.loads(body["messages"][-1]["content"])
        assert body["store"] is False and payload["question"] == "休憩所はどこですか？"
        option, = payload["statements"]
        assert option["text"] == content
        if mode == "sealed":
            assert task == "regional_facility_answer"
            return reply(FacilityAnswerPlan(statement_ids=[option["id"]]).model_dump())
        assert task == "regional_facility_natural_answer"
        assert option["claim_sources"] == [{"quote": location, "required": True}, {"quote": condition, "required": group}]
        assert payload["visitor_text"] == visitor
        assert payload["character_profile"]["display_name"] == "しずくちゃん"
        assert "fictional_memories" not in payload["character_profile"]
        if updated:
            app.state.service.knowledge.update(document["source_id"], {"expected_revision": 1, "status": "retired"})
        return reply(NaturalFacilityAnswer(statement_ids=[option["id"]], feedback_topic="星座模型", claims=[{
            "statement_id": option["id"], "quote": location, "text": spoken,
        }]).model_dump())

    monkeypatch.setattr(httpx, "post", post)
    with TestClient(app) as api:
        survey = project(api)
        document = ok(api.post("/api/knowledge", json={"facility_id": survey["facility_id"], "title": "架空の休憩所案内",
            "content": content, "source_type": "fictional", "status": "active", "effective_from": "2020-01-01"}))
        conversation = start(api, survey)
        saved, answer = send(api, conversation, visitor, "natural-answer")["messages"][-2:]
    assert saved["text"] == visitor
    assert tasks == ["regional_schema", "regional_facility_answer" if mode == "sealed" else "regional_facility_natural_answer"]
    if updated:
        assert "案内資料が更新された" in answer["text"]
        assert answer["knowledge_references"] == [] and answer["knowledge_retrieval"]["answer_status"] == "held"
        return
    assert "北口" not in answer["text"]
    assert ("星座模型のお話" if mode == "natural" else "そうだったんですね。") in answer["text"]
    evidence, = answer["knowledge_references"]
    assert evidence["source_id"] == document["source_id"] and evidence["excerpt"] == content
    if mode == "natural" and not wrong:
        assert "架空" in answer["text"] and spoken in answer["text"]
        assert (condition in answer["text"]) == group
        expected = [{"text": spoken, "quote": location, "excerpt_start": 0, "excerpt_end": len(location)}]
        if group:
            assert answer["knowledge_retrieval"]["answer_mode"] == "natural_with_source_condition"
            assert answer["knowledge_retrieval"]["fallback_reason"] == "required_condition_preserved"
            expected.append({"text": condition, "quote": condition, "excerpt_start": len(location), "excerpt_end": len(content)})
        else:
            assert answer["knowledge_retrieval"]["answer_mode"] == "natural"
        assert evidence["rendered_claims"] == expected
    else:
        assert location in answer["text"] and condition in answer["text"]
        if mode == "natural":
            assert answer["knowledge_retrieval"]["answer_mode"] == "sealed_fallback"
            assert answer["knowledge_retrieval"]["fallback_reason"] == "claim_not_equivalent"


@pytest.mark.parametrize(("rewritten", "expected_mode"), [
    ("午前9時に開館しますよ。", "natural"),
    ("午後9時に開館しますよ。", "sealed_fallback"),
    ("開館は9:15ですよ。", "sealed_fallback"),
    ("開館は9:00ですよ。北口からお入りください。", "sealed_fallback"),
])
def test_hours_respect_value_and_entire_spoken_claim(rewritten, expected_mode):
    source = "開館は午前9時です。"
    options = {"statement_1": {"excerpt": source, "excerpt_start": 0, "source_id": "source", "freshness": "applicable"}}
    plan = {"statement_ids": ["statement_1"], "claims": [
        {"statement_id": "statement_1", "quote": source, "text": rewritten},
    ]}
    result, refs, mode = render_natural_answer(plan, options, question="開館は何時ですか？")
    assert mode == expected_mode and len(refs) == 1
    assert result["text"] == (rewritten if mode == "natural" else source)


def test_multiple_claims_keep_both_sources_and_protect_prices_conditions_and_polarity():
    location = "休憩所は東入口にあります。"
    group = "ただし、団体利用には事前予約が必要です。"
    price = "休憩所の利用料金は1,200円です。"
    options = {
        "statement_1": {"excerpt": location + group, "excerpt_start": 100, "source_id": "map", "freshness": "applicable"},
        "statement_2": {"excerpt": price, "excerpt_start": 5, "source_id": "pricing", "freshness": "applicable"},
    }
    claims = [{"statement_id": "statement_1", "quote": location, "text": "東入口に休憩所がありますよ。"},
              {"statement_id": "statement_1", "quote": group, "text": "団体で利用の場合は事前にご予約ください。"},
              {"statement_id": "statement_2", "quote": price, "text": "休憩所の利用料金は1200円ですよ。"}]
    plan = {"statement_ids": list(options), "claims": claims}
    question = "団体利用です。休憩所の場所と料金を教えてください。"
    response, refs, mode = render_natural_answer(plan, options, question=question)
    assert mode == "natural" and response["knowledge_source_ids"] == ["map", "pricing"]
    assert all(claim["text"] in response["text"] for claim in claims)
    assert refs[0]["rendered_claims"][1]["excerpt_start"] == 100 + len(location)
    for index, text in [(1, "団体利用には事前予約が不要です。"), (2, "休憩所の利用料金は200円ですよ。")]:
        modified = [{**claim, "text": text} if i == index else claim for i, claim in enumerate(claims)]
        response, _, mode = render_natural_answer({**plan, "claims": modified}, options, question=question)
        assert mode == "sealed_fallback" and text not in response["text"]


@pytest.mark.parametrize("extra", ["工事中は使えません。", "雨天時はここを閉めます。"])
def test_unrecognized_condition_cannot_disappear(extra):
    quote = "休憩所は東入口にあります。"
    source = quote + extra
    options = {"statement_1": {"excerpt": source, "excerpt_start": 0, "source_id": "source", "freshness": "applicable"}}
    plan = {"statement_ids": ["statement_1"], "claims": [
        {"statement_id": "statement_1", "quote": quote, "text": "休憩所なら東入口ですよ。"},
    ]}
    result, _, mode = render_natural_answer(plan, options, question="休憩所はどこですか？")
    assert mode == "sealed_fallback" and extra in result["text"]


@pytest.mark.parametrize("subject", ["休憩所", "展望台"])
def test_referring_followup_can_speak_shorter_hours_and_free_fee_only_from_exact_support(subject):
    hours = "休憩所の利用時間は9時から16時30分です。"
    fee = "休憩所の利用料金は無料です。"
    options = {"hours": {"excerpt": hours, "excerpt_start": 0, "source_id": "schedule", "freshness": "applicable"},
               "fee": {"excerpt": fee, "excerpt_start": 0, "source_id": "fees", "freshness": "applicable"}}
    first = f"{subject}の利用は、16時30分までですよ。"
    second = "休憩所なら料金はかかりません。"
    plan = {"statement_ids": ["hours", "fee"], "claims": [{"statement_id": "hours", "quote": hours, "text": first},
              {"statement_id": "fee", "quote": fee, "text": second}]}
    result, refs, mode, reason = render_natural_answer_diagnostic(plan, options, question="そこは何時まで使えて料金もかかりますか？")
    assert len(refs) == 2
    if subject == "休憩所":
        assert mode == "natural" and reason is None and result["text"] == f"{first}\n{second}"
    else:
        assert mode == "sealed_fallback" and reason == "claim_not_equivalent" and first not in result["text"]
    _, _, mode, _ = render_natural_answer_diagnostic(plan, options, question="そこは何時から何時までですか？")
    assert mode == "sealed_fallback"


def test_generated_acknowledgement_cannot_invent_an_experience_topic():
    quote = "休憩所は東入口にあります。"
    options = {"place": {"excerpt": quote, "excerpt_start": 0, "source_id": "map", "freshness": "applicable"}}
    plan = {"opening": "acknowledge", "feedback_topic": "恐竜模型", "statement_ids": ["place"],
            "claims": [{"statement_id": "place", "quote": quote, "text": "休憩所は、東入口ですよ。"}]}
    result, _, mode = render_natural_answer(plan, options, question="休憩所はどこですか？",
                                            visitor_text="星座模型が面白かったです。休憩所はどこですか？")
    assert mode == "natural" and "そうだったんですね。" in result["text"] and "恐竜模型" not in result["text"]


@pytest.mark.parametrize(("spoken", "allowed"), [
    ("見学の途中で、座れる場所がもっとあればうれしいですよね。", True),
    ("見学の途中で、北口にも座れる場所がもっとあればうれしいですよね。", False),
    ("見学の途中で座れる場所がもっとあると助かりますよね。椅子を増やします。", False),
])
def test_mixed_turn_reflects_a_wish_without_adding_facility_claims(spoken, allowed):
    experience = "見学の途中で座れる場所がもっとあると助かります。"
    question = "休憩所はどこですか？"
    quote = "休憩所は東入口にあります。"
    options = {"place": {"excerpt": quote, "excerpt_start": 0, "source_id": "map", "freshness": "applicable"}}
    plan = {"opening": "acknowledge", "statement_ids": ["place"],
            "reflection": {"quote": experience, "text": spoken},
            "claims": [{"statement_id": "place", "quote": quote, "text": "休憩所は東入口ですよ。"}]}
    reply, refs, mode = render_natural_answer(plan, options, question=question, visitor_text=experience + question)
    assert mode == "natural" and (spoken in reply["text"]) is allowed
    assert refs[0]["rendered_claims"][0]["quote"] == quote
    assert "北口" not in reply["text"] and "増やします" not in reply["text"]


@pytest.mark.parametrize(("until", "fee", "expected"), [
    ("休憩所なら午後4時半まで使えますよ。", "休憩所は無料で利用できます。", "natural"),
    ("休憩所なら午前4時半まで使えますよ。", "休憩所は無料で利用できます。", "sealed_fallback"),
    ("休憩所なら午後4時半まで使えますよ。", "休憩所以外は無料で利用できます。", "sealed_fallback"),
    ("休憩所なら午後4時半まで使えますよ。", "休憩所は無料で予約なしで利用できます。", "sealed_fallback"),
])
def test_natural_time_and_fee_forms_keep_subject_condition_and_value(until, fee, expected):
    hours = "休憩所の利用時間は9時から16時30分です。"
    price = "休憩所の利用料金は無料です。"
    options = {key: {"excerpt": quote, "excerpt_start": 0, "source_id": key, "freshness": "applicable"}
               for key, quote in [("hours", hours), ("price", price)]}
    plan = {"statement_ids": list(options), "claims": [
        {"statement_id": "hours", "quote": hours, "text": until},
        {"statement_id": "price", "quote": price, "text": fee},
    ]}
    reply, refs, mode = render_natural_answer(plan, options, question="そこは何時まで使えて、料金もかかりますか？")
    assert mode == expected and len(refs) == 2
    expected_text = f"{until}\n{fee}" if expected == "natural" else f"{hours}\n{price}"
    assert reply["text"] == expected_text


@pytest.mark.parametrize(("fee_subject", "expected"), [
    ("休憩所", "natural"), ("展望台", "sealed_fallback"),
])
def test_verified_previous_subject_permits_a_short_fee_sentence(fee_subject, expected):
    hours = "休憩所の利用時間は9時から16時30分です。"
    price = f"{fee_subject}の利用料金は無料です。"
    spoken = "休憩所は9時から16時30分まで使えますよ。"
    options = {key: {"excerpt": quote, "excerpt_start": 0, "source_id": key, "freshness": "applicable"}
               for key, quote in [("hours", hours), ("price", price)]}
    claims = [{"statement_id": "hours", "quote": hours, "text": spoken},
              {"statement_id": "price", "quote": price, "text": "料金はかかりません。"}]
    question = "そこは何時まで使えて、料金もかかりますか？"
    plan = {"statement_ids": list(options), "claims": claims}
    reply, _, mode = render_natural_answer(plan, options, question=question)
    assert mode == expected
    if mode == "natural":
        assert reply["text"] == f"{spoken}\n料金はかかりません。"
    _, _, mode = render_natural_answer({**plan, "claims": claims[::-1]}, options, question=question)
    assert mode == "sealed_fallback"


@pytest.mark.parametrize(("case", "paraphrase", "expected"), [
    ("reservation", "団体でご利用の場合は、事前に予約が必要です。", "natural"),
    ("reservation", "団体で利用される場合は、事前に予約してくださいね。", "natural"),
    ("reservation", "ただ、休憩所を団体で利用する場合は、事前予約が必要です。", "natural"),
    ("reservation", "別館を団体で利用する場合は、事前予約が必要です。", "natural_with_source_condition"),
    ("reservation", "休憩所を団体で利用する場合は、事前予約が不要です。", "natural_with_source_condition"),
    ("reservation", "団体で利用される場合は、当日予約してくださいね。", "natural_with_source_condition"),
    ("reservation", "個人でご利用の場合は、事前に予約が必要です。", "natural_with_source_condition"),
    ("age", "音の展示は6歳から体験できますよ。", "natural"),
    ("age", "音の展示は5歳から体験できますよ。", "sealed_fallback"),
    ("inspection", "ただ、点検中は音の展示を体験できません。", "natural_with_source_condition"),
    ("inspection", "点検中も音の展示を体験できます。", "natural_with_source_condition"),
])
def test_admission_paraphrase_keeps_the_activity_audience_threshold_and_condition(case, paraphrase, expected):
    if case == "reservation":
        lead = "休憩所は東入口にあります。"
        requirement = "ただし、団体での利用には事前予約が必要です。"
        question = "休憩所はどこですか？"
        spoken = [lead, paraphrase]
    else:
        lead = "音の展示は6歳以上が体験できます。"
        requirement = "ただし、点検中は体験できません。"
        question = "音の展示は何歳から体験できますか？"
        spoken = ([paraphrase, "ただ、点検中は体験できません。"] if case == "age"
                  else ["音の展示は6歳から体験できますよ。", paraphrase])
    options = {"guide": {"excerpt": lead + requirement, "excerpt_start": 20, "source_id": "guide", "freshness": "applicable"}}
    plan = {"statement_ids": ["guide"], "claims": [
        {"statement_id": "guide", "quote": quote, "text": text}
        for quote, text in zip((lead, requirement), spoken)
    ]}
    reply, refs, mode = render_natural_answer(plan, options, question=question)
    assert mode == expected and refs[0]["excerpt"] == lead + requirement
    if expected == "natural":
        assert reply["text"] == "\n".join(spoken)
    elif expected == "natural_with_source_condition":
        assert reply["text"] == spoken[0] + "\n" + requirement
        assert refs[0]["rendered_claims"][-1]["quote"] == requirement
    else:
        assert lead + requirement in reply["text"]


@pytest.mark.parametrize(("alias", "expected"), [(None, "sealed_fallback"), (("星見ラウンジ", "休憩所"), "natural")])
def test_verified_alias_and_adjacent_subject_preserve_hours_and_fee(alias, expected):
    hours = "休憩所の利用時間は9時から16時30分です。"
    fee = "休憩所の利用料金は無料です。"
    options = {key: {"excerpt": quote, "excerpt_start": 0, "source_id": key, "freshness": "applicable"}
               for key, quote in [("hours", hours), ("fee", fee)]}
    spoken = "星見ラウンジは16時30分まで使えますよ。"
    plan = {"statement_ids": list(options), "claims": [
        {"statement_id": "hours", "quote": hours, "text": spoken},
        {"statement_id": "fee", "quote": fee, "text": "料金は無料です。"},
    ]}
    question = "星見ラウンジは何時まで使えますか？料金も教えてください。"
    response, refs, mode, _ = render_natural_answer_diagnostic(plan, options, question=question, verified_alias=alias)
    assert mode == expected and len(refs) == 2
    if expected == "natural":
        assert response["text"] == spoken + "\n料金は無料です。"


@pytest.mark.parametrize("independent_fee", [False, True])
def test_omitted_group_reservation_preserves_its_place_and_mixed_turn_reaction(independent_fee):
    location = "休憩所は東入口にあります。"
    condition = "ただし、団体での利用には事前予約が必要です。"
    fee = "展望台の利用料金は無料です。"
    options = {"map": {"excerpt": location + condition, "excerpt_start": 0, "source_id": "map", "freshness": "applicable"}}
    claims = [{"statement_id": "map", "quote": location, "text": "休憩所は東入口にありますよ。"}]
    if independent_fee:
        options["fee"] = {"excerpt": fee, "excerpt_start": 0, "source_id": "fee", "freshness": "applicable"}
        claims.append({"statement_id": "fee", "quote": fee, "text": fee})
    experience = "途中に座れる場所があると助かると思いました。"
    reaction = "途中で座れる場所があると助かりますよね。"
    question = "休憩所はどこですか？"
    plan = {"opening": "acknowledge", "statement_ids": list(options), "claims": claims,
            "reflection": {"quote": experience, "text": reaction}}
    reply, refs, mode, reason = render_natural_answer_diagnostic(plan, options, question=question,
                                                                visitor_text=experience + question)
    assert reply["text"].startswith(reaction + "\n")
    assert refs[0]["excerpt"] == location + condition
    if independent_fee:
        assert mode == "sealed_fallback" and reason == "required_sentence_omitted"
        assert location + condition in reply["text"]
    else:
        assert mode == "natural_with_source_condition" and reason == "required_condition_preserved"
        assert reply["text"].splitlines()[1:] == [claims[0]["text"], condition]
