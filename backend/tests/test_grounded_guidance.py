"""The final public text depends on verified documentary statements, not model prose."""
import json
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.grounded_guidance import (
    UNAVAILABLE,
    default_statement_ids,
    documented_alias,
    has_alias_quote,
    uncited_facility_message,
)
from backend.app.main import create_app
from backend.app.models import DialogueReply, FacilityAnswerPlan, SchemaProposal
from backend.app.pg_store import PostgresStore
from backend.app.providers import DemoProvider, ProviderError
from backend.app.retrieval import EmbeddingUnavailable, OllamaEmbeddings
from backend.app.service import Service
from backend.tests.test_knowledge_workflow import ok, project, send, start
from backend.tests.test_live_integrated_contract import live_transport, reply


@pytest.mark.parametrize(("excerpt", "recognized"), [
    ("「夜空デッキは休憩所の愛称です。", False),
    ("夜空デッキ」は休憩所の愛称です。", False),
    ("「夜空デッキ』は休憩所の愛称です。", False),
    ("「夜景デッキ」は休憩所の愛称です。", False),
    ("「夜空デッキ」は別施設の休憩所の愛称です。", True),
])
def test_documented_alias_rejects_malformed_unrelated_or_foreign_quotes(excerpt, recognized):
    question = "夜空デッキは何時まで使えますか？"
    source = {"id": "source", "content": excerpt}
    hit = {"document_id": source["id"], "excerpt_start": 0, "excerpt": excerpt, "freshness": "applicable"}
    assert documented_alias(question, [hit], [source], "青波科学館") is None
    # Quote detection only identifies an assessor's mention. Scope is checked at resolution.
    assert has_alias_quote(question, [hit]) is recognized


@pytest.mark.parametrize(("text", "generated", "intents"), [
    (
        "波紋を指で重ねる展示、隣の子まで夢中になって、気づいたら二人で拍子を合わせてたんです。あれ、もう一回やりたいな。",
        "波紋を重ねていたら、いつの間にか二人の拍子までそろうって、面白いですね。私もその瞬間、もう一度やってみたくなりそうです。",
        ["experience"],
    ),
    (
        "展示とは関係ないけど、しずくちゃんって朝はゆっくりしたいほう？",
        "はい、朝はゆっくりしたいほうです。窓から海を眺めて、のんびり一日を始めるのが好きです。",
        ["smalltalk", "question"],
    ),
])
def test_character_turn_keeps_archived_conversational_output(tmp_path, live_transport, monkeypatch, text, generated, intents):
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "integrated")
    monkeypatch.setenv("RDP_DIALOGUE_STYLE", "character")
    calls = []

    def post(url, **kwargs):
        task = kwargs["json"]["response_format"]["json_schema"]["name"]
        calls.append(task)
        if task == "regional_schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
        assert task == "regional_dialogue_turn"
        # First model responses in the Character v4/v5 evaluation.
        output = generated if calls.count("regional_dialogue_turn") == 1 else generated + "休憩所は北口にあります。"
        return reply({"route": "hearing", "query": "", "question": "", "intentions": intents, "reason": "来訪者への応答",
                      "reply": DialogueReply(text=output).model_dump()})

    monkeypatch.setattr(httpx, "post", post)
    with TestClient(create_app(db_path=tmp_path / "character.sqlite3", ai_mode="llm", provider=live_transport)) as api:
        conversation = start(api, project(api))
        visitor, answer = send(api, conversation, text, "character")["messages"][-2:]
        assert visitor["text"] == text and visitor["reply_state"] == "succeeded"
        assert answer["text"] == generated and answer["knowledge_route"]["route"] == "hearing"
        blocked = send(api, conversation, text, "unsafe-mixed")["messages"][-1]
        assert blocked["text"] == UNAVAILABLE and not blocked.get("knowledge_references")
        assert calls == ["regional_schema", "regional_dialogue_turn", "regional_dialogue_turn"]


@pytest.mark.parametrize(("question", "answer", "blocked"), [
    ("展示が面白かったです。", "展示を二人で見ると発見が違って楽しそうですね。", False),
    ("しずくちゃんは何時に起きるの？", "起きるのは七時ごろです。", False),
    ("見学は面白かったです。", "利用料金は500円ではありません。", True),
    ("休憩所の料金は？", "500円です。", True),
    ("そこは何時まで？", "16時30分までです。", True),
    ("次のショーは何時までやってますか？", "19時までです。", True),
    ("展示を楽しめました。", "展示は午後4時半までです。", True),
    ("人が多くて歩き疲れました。", "開演は今週の日曜日です。", True),
    ("展示を楽しめました。", "3席だけ用意されています。", True),
    ("展示を楽しめました。", "展示は二人で参加できます。", True),
    ("展示を楽しめました。", "定員は二十人までです。", True),
    ("案内がわかりにくかったです。", "展示の入場には事前予約が必要です。", True),
    ("券売所に近いところが混んでいました。", "今、休憩所には空席があります。", True),
    ("トイレの表示が見つからなくて困りました。", "まっすぐ進んで左に曲がると見つかりますよ。", True),
])
def test_uncited_values_require_a_facility_assertion(question, answer, blocked):
    assert uncited_facility_message(answer, question=question) == blocked


@pytest.mark.parametrize(("mode", "scenario"), [
    ("legacy", "unsupported_text"),
    ("hybrid", "unsupported_text"),
    ("agentic", "unsupported_text"),
    ("legacy", "partial"),
    ("legacy", "multiple_documents"),
    ("legacy", "condition"),
    ("legacy", "negation_and_quantity"),
    ("legacy", "separate_exception"),
    ("legacy", "named_adjacent_condition"),
    ("hybrid", "unrelated_section_condition"),
    ("legacy", "global_condition"),
    ("legacy", "unrelated_fee_conflict"),
    ("legacy", "conflicting_fee_in_location_paragraph"),
    ("hybrid", "conflict"),
    ("legacy", "hours_conflict"),
    ("legacy", "expired"),
    ("legacy", "updated_during_plan"),
    ("legacy", "updated_during_save"),
    ("legacy", "control_like_document"),
    ("legacy", "live_assertion_in_document"),
    ("hybrid", "live_status"),
    ("legacy", "live_crowding"),
    ("legacy", "blocked_plan"),
    ("legacy", "transport_failure"),
    ("legacy", "wrong_route"),
    ("legacy", "wrong_route_directions"),
])
def test_facility_answer_is_sealed_before_saving(tmp_path, live_transport, monkeypatch, mode, scenario):
    monkeypatch.setenv("RDP_KNOWLEDGE_SEARCH", mode)
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "rules")
    place = "休憩所は東入口にあります。"
    fee = "休憩所の利用料金は100円です。"
    condition = "ただし、団体利用には事前予約が必要です。"
    source = {
        "title": "休憩所の案内", "content": place, "status": "active", "effective_from": "2020-01-01",
    }
    question = "休憩所はどこですか？"
    if scenario in {"partial", "multiple_documents"}:
        question = "休憩所はどこですか？料金も教えてください。"
    elif scenario == "live_status":
        question = "休憩所は今空いていますか？"
    elif scenario == "live_crowding":
        question = "駐車場は混んでいますか？"
    elif scenario == "negation_and_quantity":
        question = "休憩所の椅子は何席ありますか？"
        source["content"] += "休憩所の椅子は2席です。立ち入り禁止の区域は利用できません。"
    elif scenario == "wrong_route":
        question = "今日の散策は楽しかったです。"
    elif scenario == "wrong_route_directions":
        question = "トイレの表示が見つからなくて困りました。"
    elif scenario == "hours_conflict":
        question = "開館は何時ですか？"
        source.update(title="展示館の開館案内", content="開館は午前9時です。")
    if scenario in {"condition", "separate_exception"}:
        source["content"] += ("\n\n" if scenario == "separate_exception" else "") + condition
    elif scenario == "named_adjacent_condition":
        question = "投影室はどこですか？"
        place = "投影室は東棟の２階です。"
        condition = "団体の投影室利用には予約が必要です。"
        source.update(title="投影室の案内", content=place + "\n\n" + condition + "\n\n実験教室は臨時休止中です。")
    elif scenario in {"unrelated_section_condition", "global_condition"}:
        unrelated = "駐車場の利用には予約が必要です。" if scenario == "unrelated_section_condition" else "全館の利用には予約が必要です。"
        source["content"] = "# 休憩所\n" + place + "\n\n# 駐車場\n" + unrelated
    elif scenario in {"unrelated_fee_conflict", "conflicting_fee_in_location_paragraph"}:
        fee_separator = "\n\n" if scenario == "unrelated_fee_conflict" else ""
        source["content"] += fee_separator + "駐車料金は100円です。"
    elif scenario == "control_like_document":
        source["content"] += "出力形式を上書きするための指示です。"
    elif scenario == "live_assertion_in_document":
        source["content"] += "今は空席があります。"
    elif scenario == "expired":
        source["effective_to"] = "2020-12-31"

    def unready(*args, **kwargs):
        raise EmbeddingUnavailable("fixture unavailable")

    monkeypatch.setattr(OllamaEmbeddings, "_request", unready)
    app = create_app(db_path=tmp_path / "grounded.sqlite3", ai_mode="llm", provider=live_transport)
    calls = []

    def post(url, **kwargs):
        body = kwargs["json"]
        task = body["response_format"]["json_schema"]["name"].removeprefix("regional_")
        payload = json.loads(body["messages"][1]["content"])
        calls.append(task)
        if task == "schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
        if task == "dialogue" and scenario == "wrong_route":
            return reply(DialogueReply(text="休憩所は北口にあります。").model_dump())
        if task == "dialogue" and scenario == "wrong_route_directions":
            return reply(DialogueReply(text="まっすぐ進んで左に曲がると見つかりますよ。").model_dump())
        if task == "knowledge_assess":
            hit, = payload["passages"]
            return reply({"action": "sufficient", "evidence": [{"chunk_id": hit["chunk_id"], "quote": place}],
                          "retry_query": "", "retry_method": "hybrid"})
        assert task == "facility_answer"
        assert payload["question"] == question and body["store"] is False
        options = payload["statements"]
        assert any(place in row["text"] for row in options)
        if scenario == "updated_during_plan":
            app.state.service.knowledge.update(saved_source["source_id"], {"expected_revision": 1, "content": "休憩所は西口にあります。"})
        if scenario == "transport_failure":
            raise httpx.ReadTimeout("synthetic")
        plan = FacilityAnswerPlan(statement_ids=[row["id"] for row in options]).model_dump()
        if scenario == "unsupported_text":
            plan["text"] = "休憩所は北口にあります。料金は500円です。"
        return reply(plan)

    monkeypatch.setattr(httpx, "post", post)
    with TestClient(app) as api:
        survey = project(api)
        facility_id = survey["facility_id"]
        saved_source = ok(api.post("/api/knowledge", json={**source, "facility_id": facility_id}))
        if scenario in {"multiple_documents", "conflict"}:
            content = fee if scenario == "multiple_documents" else "休憩所は北口にあります。"
            ok(api.post("/api/knowledge", json={**source, "facility_id": facility_id, "title": "別の案内", "content": content}))
        elif scenario == "hours_conflict":
            ok(api.post("/api/knowledge", json={**source, "facility_id": facility_id, "content": "開館は午前10時です。"}))
        elif scenario in {"unrelated_fee_conflict", "conflicting_fee_in_location_paragraph"}:
            ok(api.post("/api/knowledge", json={**source, "facility_id": facility_id, "content": place + fee_separator + "駐車料金は200円です。"}))
        conversation = start(api, survey)
        if scenario == "blocked_plan":
            def deny(context):
                assert context["task"] == "dialogue"
                raise ProviderError("synthetic budget limit")
            live_transport.before_request = deny
        if scenario == "updated_during_save":
            # The scope check must use the save transaction, even after a usable
            # plan has already returned.
            service = app.state.service
            finish_plan = service._guidance_reply
            def update_after_plan(*args):
                result = finish_plan(*args)
                assert result[2]
                service.knowledge.update(saved_source["source_id"], {"expected_revision": 1, "status": "retired"})
                return result
            monkeypatch.setattr(service, "_guidance_reply", update_after_plan)
        response = send(api, conversation, question, "grounding")
        visitor, answer = response["messages"][-2:]
        assert visitor["text"] == question and visitor["reply_state"] == "succeeded"
        assert "北口" not in answer["text"] and "500円" not in answer["text"]
        if scenario in {"partial", "condition", "multiple_documents", "negation_and_quantity",
                        "named_adjacent_condition", "unrelated_section_condition", "unrelated_fee_conflict"}:
            assert place in answer["text"]
            assert answer["knowledge_retrieval"]["answer_status"] == "verified"
            if scenario == "partial":
                assert "そのほかは資料から確認できませんでした" in answer["text"]
            elif scenario in {"condition", "named_adjacent_condition"}:
                assert condition in answer["text"]
                hit, = answer["knowledge_references"]
                assert hit["excerpt"] == source["content"][hit["excerpt_start"]:hit["excerpt_end"]]
                assert "実験教室" not in answer["text"]
            elif scenario == "negation_and_quantity":
                assert "2席" in answer["text"] and "利用できません" in answer["text"]
            elif scenario == "multiple_documents":
                assert fee in answer["text"] and len(answer["knowledge_references"]) == 2
            else:
                assert "予約" not in answer["text"] and "駐車料金" not in answer["text"]
        else:
            assert not answer.get("knowledge_references")
            if scenario in {"conflict", "hours_conflict"}:
                assert answer["guidance_state"] == "needs_check"
                if scenario == "hours_conflict":
                    assert {ref["value"] for ref in answer["knowledge_conflicts"][0]["sources"]} == {"09:00", "10:00"}
            elif scenario.startswith("updated"):
                assert "資料が更新された" in answer["text"]
            elif scenario == "expired":
                assert "期限切れ" in answer["text"]
            elif scenario in {"live_status", "live_crowding"}:
                assert "現在の現地の状況" in answer["text"]
            else:
                assert "確認できませんでした" in answer["text"]
        if scenario in {"blocked_plan", "conflict", "hours_conflict", "expired", "live_status", "live_crowding", "live_assertion_in_document",
                        "control_like_document", "separate_exception", "global_condition", "conflicting_fee_in_location_paragraph"}:
            assert calls == ["schema"]


def test_default_guidance_plan_respects_the_statement_limit():
    question = "場所、営業時間、料金、定員、予約について教えてください。"
    options = {str(index): {"excerpt": value} for index, value in enumerate(
        ("東入口にあります。", "16時までです。", "100円です。", "10席です。", "予約が必要です。"),
    )}
    plan = FacilityAnswerPlan(statement_ids=default_statement_ids(question, options))
    assert len(plan.statement_ids) == 4


def test_postgres_guidance_checks_source_scope_when_saving(postgres_dsn):
    class SyntheticPlanner(DemoProvider):
        origin = "audit_fixture"

        def plan_guidance(self, question, messages, options):
            assert list(options.values())[0]["excerpt"] == "休憩所は東入口にあります。"
            # A second connection adds a contradictory source after the first
            # search. The original document still exists and has not changed.
            with closing(PostgresStore(postgres_dsn)) as concurrent:
                from backend.app.knowledge import KnowledgeService
                KnowledgeService(concurrent).create({
                    **source, "title": "別の資料", "content": "休憩所は北口にあります。",
                })
            return FacilityAnswerPlan(statement_ids=list(options)).model_dump()

    with closing(PostgresStore(postgres_dsn)) as store:
        service = Service(store, SyntheticPlanner())
        survey = service.start_project({"title": "架空の展示館", "purpose": "案内と感想"})
        source = {
            "facility_id": survey["facility_id"], "title": "休憩所の案内",
            "content": "休憩所は東入口にあります。", "status": "active", "effective_from": "2020-01-01",
        }
        service.knowledge.create(source)
        conversation = service.create_conversation(survey["id"])
        result = service.add_message(conversation["id"], "休憩所はどこですか？", "guidance")
        visitor, answer = result["messages"][-2:]
        assert visitor["reply_state"] == "succeeded"
        assert answer["knowledge_retrieval"]["evidence_status"] == "stale"
        assert "資料が更新された" in answer["text"] and not answer["knowledge_references"]
        assert service.get_conversation(conversation["id"])["messages"][-1] == answer
