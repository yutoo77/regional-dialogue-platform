"""Exercise current OpenAI-compatible transport and real PostgreSQL with no external requests."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.models import DialogueReply, Extraction, FacilityAnswerPlan, SchemaProposal
from backend.app.prompts import DIALOGUE_STYLE_VERSIONS, ENGAGED_PERSONA_CONVERSATION_VERSION, PERSONA_CONVERSATION_VERSION
from backend.app.providers import LLMProvider, OUTPUT_MODELS
from backend.app.usage import RequestAllowance
from backend.tests.test_knowledge_workflow import ok, project, send, start
from backend.tests.test_staff_access import VISITOR, add_staff, browsers, client, login, store


@pytest.fixture
def live_transport(tmp_path, monkeypatch):
    for name in tuple(os.environ):
        if name.startswith("LLM_") or name == "OPENAI_API_KEY":
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-token-for-transport-substitution")
    provider = LLMProvider(config={"model": "gpt-6.1-sol", "max_input_bytes": 32 * 1024})
    provider.allowance = RequestAllowance(tmp_path / "test-only-allowance.sqlite3", 32, 10)
    return provider


def reply(content, finish="stop"):
    return httpx.Response(200, json={
        "model": "gpt-6.1-sol", "usage": {"prompt_tokens": 50, "completion_tokens": 25},
        "choices": [{"finish_reason": finish, "message": {"content": json.dumps(content, ensure_ascii=False)}}],
    }, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))


def test_facility_dialogue_choice_is_pinned_and_uses_shared_budget(postgres_dsn, store, live_transport, monkeypatch):
    from backend.tests.test_facility_guides import GUIDE, draft

    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "integrated")
    monkeypatch.setenv("RDP_GUIDANCE_ANSWER", "sealed")
    monkeypatch.setenv("RDP_JOB_WORKER", "external")
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    add_staff(store, "park-model-test", "park-model-admin")
    add_staff(store, "museum-model-test", "museum-model-admin")
    calls = []

    def post(url, **kwargs):
        body = kwargs["json"]
        name = body["response_format"]["json_schema"]["name"]
        calls.append((name, body["model"], body["reasoning_effort"]))
        if name == "regional_schema":
            value = SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["見学"]).model_dump()
        elif name == "regional_dialogue_turn":
            value = {"route": "hearing", "query": "", "question": "", "intentions": ["experience"], "reason": "展示への感想",
                     "reply": DialogueReply(text="模型が動くのを眺めるのも面白いですね。").model_dump()}
        elif name == "regional_facility_answer":
            payload = json.loads(body["messages"][-1]["content"])
            value = FacilityAnswerPlan(statement_ids=[payload["statements"][0]["id"]]).model_dump()
        else:
            assert name == "regional_extract"
            value = Extraction(candidates=[]).model_dump()
        response = reply(value).json()
        response["model"] = body["model"]
        return httpx.Response(200, json=response, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    app = create_app(database_url=postgres_dsn, ai_mode="llm", provider=live_transport, generation_enabled=True)
    with (browsers(app) as (admin, other, visitor), closing(client(app)) as second, closing(client(app)) as outsider):
        login(admin, "park-model-admin")
        login(other, "museum-model-admin")
        park = project(admin)
        museum = project(other)
        ok(admin.post("/api/knowledge", json={"facility_id": park["facility_id"], "title": "休憩所", "status": "active",
                "source_type": "manual", "effective_from": "2020-01-01", "content": "休憩所は東入口にあります。"}))

        def update(model, effort):
            data = draft(ok(admin.get(GUIDE)))
            return ok(admin.put(GUIDE, json={**data, "dialogue_settings": {"model": model, "reasoning_effort": effort}}))

        update("gpt-6-luna", "none")
        original = ok(visitor.post("/api/visitor/conversations", json={"survey_id": park["id"]}, headers=VISITOR))
        update("gpt-6.2-sol", "high")
        new = ok(second.post("/api/visitor/conversations", json={"survey_id": park["id"]}, headers=VISITOR))
        foreign = ok(outsider.post("/api/visitor/conversations", json={"survey_id": museum["id"]}, headers=VISITOR))
        assert "dialogue_settings" not in original and "provider_info" not in new
        for browser, conversation in ((visitor, original), (second, new), (outsider, foreign)):
            url = f"/api/visitor/conversations/{conversation['id']}/messages"
            saved = ok(browser.post(url, json={"text": "展示で模型を動かせたのが楽しかったです。"}, headers=VISITOR))
            assert saved["messages"][-1]["role"] == "assistant"
        assert calls[-3:] == [("regional_dialogue_turn", "gpt-6-luna", "none"),
                              ("regional_dialogue_turn", "gpt-6.2-sol", "high"),
                              ("regional_dialogue_turn", "gpt-6.1-sol", "low")]
        url = f"/api/visitor/conversations/{original['id']}"
        saved = ok(visitor.post(url + "/messages", json={"text": "休憩所はどこですか？"}, headers=VISITOR))
        assert saved["messages"][-1]["knowledge_references"][0]["excerpt"] == "休憩所は東入口にあります。"
        assert calls[-1] == ("regional_facility_answer", "gpt-6.1-sol", "low")
        ok(visitor.post(url + "/close", json={}, headers=VISITOR))
        session = ok(admin.get(f"/api/conversations/{original['id']}"))
        assert session["provider_info"]["roles"]["dialogue"]["model"] == "gpt-6-luna"
        assert app.state.service.run_job(session["processing_job_id"])["state"] == "succeeded"
        assert calls[-1] == ("regional_extract", "gpt-6.1-sol", "low")
        assert live_transport.role_settings("dialogue")["model"] == "gpt-6.1-sol"
        assert live_transport.allowance.summary()["requests_reserved"] == len(calls)


def test_facility_retrieval_choice_pins_each_visitor_and_executes_scoped_search(postgres_dsn, store, live_transport, monkeypatch):
    from backend.app.models import KnowledgeAssessment
    from backend.app.retrieval import EmbeddingUnavailable, OllamaEmbeddings
    from backend.tests.test_facility_guides import GUIDE, draft

    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "integrated")
    monkeypatch.setenv("RDP_KNOWLEDGE_SEARCH", "hybrid")
    monkeypatch.setenv("RDP_GUIDANCE_ANSWER", "sealed")
    monkeypatch.setenv("RDP_JOB_WORKER", "external")
    add_staff(store, "park", "park-search-admin")
    add_staff(store, "museum", "museum-search-admin")
    calls = []

    def offline_embeddings(*args, **kwargs):
        raise EmbeddingUnavailable("synthetic offline encoder")

    def post(url, **kwargs):
        body = kwargs["json"]
        name = body["response_format"]["json_schema"]["name"]
        payload = json.loads(body["messages"][-1]["content"])
        calls.append(name)
        if name == "regional_schema":
            value = SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["見学"]).model_dump()
        elif name == "regional_knowledge_assess":
            passage, = payload["passages"]
            assert passage["excerpt"] == "休憩所は東入口にあります。"
            value = KnowledgeAssessment(action="sufficient", evidence=[{"chunk_id": passage["chunk_id"], "quote": passage["excerpt"]}],
                                        retry_query="", retry_method="hybrid").model_dump()
        else:
            assert name == "regional_facility_answer"
            value = FacilityAnswerPlan(statement_ids=[payload["statements"][0]["id"]]).model_dump()
        return reply(value)

    monkeypatch.setattr(OllamaEmbeddings, "identity", offline_embeddings)
    monkeypatch.setattr(httpx, "post", post)
    app = create_app(database_url=postgres_dsn, ai_mode="llm", provider=live_transport, generation_enabled=True)
    with (browsers(app) as (admin, other, visitor), closing(client(app)) as agentic,
          closing(client(app)) as hybrid, closing(client(app)) as foreign):
        login(admin, "park-search-admin")
        login(other, "museum-search-admin")
        park, museum = project(admin), project(other)
        for account, facility, location in ((admin, park, "東入口"), (other, museum, "西入口")):
            ok(account.post("/api/knowledge", json={"facility_id": facility["facility_id"], "title": "休憩所", "status": "active", "source_type": "manual",
                "effective_from": "2020-01-01", "content": f"休憩所は{location}にあります。"}))

        def session(browser, survey_id):
            return ok(browser.post("/api/visitor/conversations", json={"survey_id": survey_id}, headers=VISITOR))

        initial = ok(admin.get(GUIDE))
        assert initial["knowledge_search_default"] == "hybrid" and initial["knowledge_search"] is None
        assert admin.put(GUIDE, json={**draft(initial), "knowledge_search": "legacy"}).status_code == 422
        inherited = session(visitor, park["id"])
        version = ok(admin.put(GUIDE, json={**draft(initial), "knowledge_search": "agentic"}))
        selected = session(agentic, park["id"])
        edited = ok(admin.put(GUIDE, json=draft(version, display_name="新しい案内役")))
        assert edited["knowledge_search"] == "agentic"
        latest = ok(admin.put(GUIDE, json={**draft(edited), "knowledge_search": "hybrid"}))
        assert latest["profile"]["version"] == edited["profile"]["version"]
        fresh, outsider = session(hybrid, park["id"]), session(foreign, museum["id"])
        assert ok(other.get(GUIDE))["knowledge_search"] is None

        scenarios = [(visitor, inherited, "hybrid", "東入口"), (agentic, selected, "agentic", "東入口"),
                     (hybrid, fresh, "hybrid", "東入口"), (foreign, outsider, "hybrid", "西入口")]

        def check(scenario):
            browser, conversation, policy, location = scenario
            url = f"/api/visitor/conversations/{conversation['id']}/messages"
            answer = ok(browser.post(url, json={"text": "休憩所はどこですか？"}, headers=VISITOR))
            assert "knowledge_search" not in answer
            saved = answer["messages"][-1]
            assert saved["knowledge_retrieval"]["retrieval_policy"] == policy
            assert saved["knowledge_references"][0]["excerpt"] == f"休憩所は{location}にあります。"

        with ThreadPoolExecutor(max_workers=len(scenarios)) as pool:
            list(pool.map(check, scenarios))
        assert calls.count("regional_knowledge_assess") == 1
        assert calls.count("regional_facility_answer") == 4
        with store.connection() as conn:
            for _, conversation, policy, _ in scenarios:
                snapshot = store.get(conn, "conversation", conversation["id"])
                assert snapshot["knowledge_search"] == policy
                assert snapshot["messages"][-1]["knowledge_retrieval"]["retrieval_policy"] == policy
        assert app.state.service.agentic_rag is False


def test_contextual_routing_keeps_facility_and_citation_boundaries(tmp_path, live_transport, monkeypatch):
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "llm")
    app = create_app(db_path=tmp_path / "routes.sqlite3", ai_mode="llm", provider=live_transport)
    experience = "散策路の景色がきれいでした。"
    mixed = "歩いて気持ちよかったです。いま近くで腰を下ろせるところがあれば寄りたいな。"
    vague = "あの、例のやつの使い方を……"
    explicit = "休憩所はどこですか？"
    decline = "その場所は覚えていません。"
    answers = {
        experience: {"route": "hearing", "query": "", "reason": "体験を伝えています",
                     "intentions": ["experience"], "question": ""},
        mixed: {"route": "guidance", "query": "休憩所 場所", "reason": "体験に続いて休憩場所を探しています",
                "intentions": ["experience", "question"], "question": mixed.split("。", 1)[1]},
        vague: {"route": "clarify", "query": "", "reason": "対象が分かりません",
                "intentions": ["question"], "question": ""},
    }
    classified, answered = [], []
    with TestClient(app) as api:
        def post(url, **kwargs):
            body = kwargs["json"]
            contract = body["response_format"]["json_schema"]
            payload = json.loads(body["messages"][-1]["content"])
            task = contract["name"]
            if task == "regional_schema":
                return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
            if task == "regional_knowledge_route":
                text = payload["text"]
                classified.append(text)
                assert contract["strict"] is True and body["store"] is False
                assert set(payload["survey"]) == {"title", "purpose", "collection_targets"}
                assert "休憩場所" in payload["survey"]["purpose"]
                assert "knowledge_context" not in payload
                assert all(set(message) == {"role", "text"} for message in payload["history"])
                assert ok(api.get(f"/api/conversations/{conversation['id']}"))["messages"][-1]["text"] == text
                if text == mixed:
                    assert {"role": "user", "text": experience} in payload["history"]
                return reply(answers[text])
            text = payload["question"] if task == "regional_facility_answer" else payload["messages"][-1]["text"]
            answered.append(text)
            if text in {answers[mixed]["question"], explicit}:
                assert task == "regional_facility_answer"
                option, = payload["statements"]
                assert option["text"] == local["content"]
                selected = option["id"] if text == answers[mixed]["question"] else foreign["source_id"]
                return reply(FacilityAnswerPlan(statement_ids=[selected]).model_dump())
            assert task == "regional_dialogue"
            assert "knowledge_context" not in payload
            if text == decline:
                assert payload["turn_context"]["action"] == "accept_boundary"
                return reply(DialogueReply(text="もう少し思い出せますか？", interaction="clarify").model_dump())
            return reply(DialogueReply(text="お話を聞かせてくださってありがとうございます。").model_dump())

        monkeypatch.setattr(httpx, "post", post)
        survey, other = project(api), project(api)
        source = {"title": "休憩所", "status": "active", "source_type": "fictional"}
        local = ok(api.post("/api/knowledge", json={**source, "facility_id": survey["facility_id"],
                                                  "content": "休憩所は東入口前です。"}))
        foreign = ok(api.post("/api/knowledge", json={**source, "facility_id": other["facility_id"],
                                                    "content": "休憩所は西入口前です。"}))
        conversation = start(api, survey)
        for index, (text, expected) in enumerate(zip(
            (experience, mixed, vague, explicit, decline), ("hearing", "guidance", "clarify", "guidance", "hearing"),
        )):
            message = send(api, conversation, text, str(index))["messages"][-1]
            assert message["knowledge_route"]["route"] == expected
            if text == mixed:
                assert message["knowledge_route"]["method"] == "llm"
                assert message["knowledge_route"]["intentions"] == ["experience", "question"]
                assert message["text"].startswith("そうだったんですね。")
                assert [row["source_id"] for row in message["knowledge_references"]] == [local["source_id"]]
            if text == explicit:
                assert "確認できませんでした" in message["text"] and message["knowledge_references"] == []
            if text == vague:
                assert message["interaction"] == "clarify"
            if text == decline:
                assert message["interaction"] == "acknowledge"
                assert message["text"] == "わかりました。大丈夫ですよ。"
                assert message["presentation"]["expression"] == "gentle"
    assert classified == [experience, mixed, vague]
    assert answered == [experience, answers[mixed]["question"], explicit, decline]


def test_integrated_turn_combines_reply_and_search_selection(tmp_path, live_transport, monkeypatch):
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "integrated")
    feedback = "模型の影まで動くのが面白かったです。"
    request = "帰る前に腰を落ち着けられる場所があったら寄ってみたいな。"
    decline = "そこについては話したくありません。"
    invented = "別の内容の案内です。"
    calls = []

    def transport(url, **kwargs):
        body = kwargs["json"]
        task = body["response_format"]["json_schema"]["name"]
        payload = json.loads(body["messages"][-1]["content"])
        calls.append(task)
        if task == "regional_schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
        if task == "regional_facility_answer":
            assert payload["question"] == request
            option, = payload["statements"]
            return reply(FacilityAnswerPlan(statement_ids=[option["id"]]).model_dump())
        assert task == "regional_dialogue_turn"
        text = payload["messages"][-1]["text"]
        assert ok(api.get(f"/api/conversations/{conversation['id']}"))["messages"][-1]["text"] == text
        if text == feedback:
            return reply({"route": "hearing", "query": "", "question": "", "reason": "感想", "intentions": ["experience"],
                          "reply": DialogueReply(text="影の動きまで見ていたんですね。").model_dump()})
        return reply({"route": "guidance", "query": "休憩所 場所", "question": request if text == request else "トイレはどこですか？",
                      "reason": "案内依頼", "intentions": ["question"], "reply": None})

    monkeypatch.setattr(httpx, "post", transport)
    with TestClient(create_app(db_path=tmp_path / "integrated.sqlite3", ai_mode="llm", provider=live_transport)) as api:
        survey = project(api)
        source = ok(api.post("/api/knowledge", json={"title": "休憩所", "status": "active", "source_type": "fictional",
            "facility_id": survey["facility_id"], "content": "休憩所は東入口前です。"}))
        conversation = start(api, survey)
        received = send(api, conversation, feedback, "feedback")["messages"][-1]
        assert received["knowledge_route"]["method"] == "integrated"
        assert "影の動き" in received["text"] and calls[-1:] == ["regional_dialogue_turn"]
        received = send(api, conversation, request, "request")["messages"][-1]
        assert received["knowledge_route"]["route"] == "guidance"
        assert [row["source_id"] for row in received["knowledge_references"]] == [source["source_id"]]
        received = send(api, conversation, decline, "decline")["messages"][-1]
        assert received["knowledge_route"]["route"] == "hearing" and received["text"] == "わかりました。大丈夫ですよ。"
        received = send(api, conversation, invented, "invalid-focus")["messages"][-1]
        assert received["role"] == "user" and received["reply_state"] == "failed" and received["text"] == invented
    assert calls == ["regional_schema", "regional_dialogue_turn", "regional_dialogue_turn",
                     "regional_facility_answer", "regional_dialogue_turn", "regional_dialogue_turn"]


def test_integrated_turn_shortcuts_only_unambiguous_social_and_location_turns(tmp_path, live_transport, monkeypatch, caplog):
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "integrated")
    monkeypatch.setenv("RDP_GUIDANCE_ANSWER", "sealed")
    calls = []
    place = "休憩所はどこですか？"
    farewell = "どこで迷ったかは答えたくありません。今日はこれで失礼します。"
    mixed = place + "そろそろ帰ります。"
    using_context = "さっきの場所はどこですか？"

    def transport(url, **kwargs):
        body = kwargs["json"]
        task = body["response_format"]["json_schema"]["name"]
        payload = json.loads(body["messages"][-1]["content"])
        calls.append(task)
        if task == "regional_schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "声"}], categories=["案内"]).model_dump())
        if task == "regional_dialogue_turn":
            utterance = payload["messages"][-1]["text"]
            assert utterance in {mixed, using_context}
            return reply({"route": "guidance", "query": "休憩所 場所", "question": place if utterance == mixed else using_context,
                          "reason": "案内", "intentions": ["question", "closing"] if utterance == mixed else ["question"], "reply": None})
        assert task == "regional_facility_answer"
        return reply(FacilityAnswerPlan(statement_ids=[payload["statements"][0]["id"]]).model_dump())

    monkeypatch.setattr(httpx, "post", transport)
    caplog.set_level("INFO", logger="uvicorn.error.rdp.reply")
    with TestClient(create_app(db_path=tmp_path / "fast.sqlite3", ai_mode="llm", provider=live_transport)) as api:
        survey = project(api)
        content = "休憩所は東入口前です。"
        ok(api.post("/api/knowledge", json={"title": "休憩所", "status": "active", "effective_from": "2020-01-01",
            "facility_id": survey["facility_id"], "content": content}))
        conversation = start(api, survey)
        saved = send(api, conversation, "こんにちは。", "greet")
        assert saved["messages"][-1]["knowledge_route"]["method"] == "local_social"
        assert calls == ["regional_schema"]
        saved = send(api, conversation, place, "place")
        assert saved["messages"][-1]["knowledge_route"]["method"] == "direct_place"
        assert calls[-1:] == ["regional_facility_answer"] and len(calls) == 2
        for key, utterance in [("multi", mixed), ("reference", using_context)]:
            saved = send(api, conversation, utterance, key)
            assert saved["messages"][-1]["knowledge_route"]["method"] == "integrated"
            assert saved["messages"][-1]["knowledge_retrieval"]["answer_status"] == "verified"
            assert calls[-2:] == ["regional_dialogue_turn", "regional_facility_answer"]
        saved = send(api, conversation, farewell, "farewell")
        assert saved["messages"][-2]["text"] == farewell
        assert saved["messages"][-1]["interaction"] == "closing"
        assert saved["messages"][-1]["knowledge_route"]["intentions"] == ["boundary", "closing"]
        assert len(calls) == 6
    traces = [record.getMessage() for record in caplog.records if record.name == "uvicorn.error.rdp.reply"]
    assert len(traces) == 5 and all("decision_ms=" in row and "total_ms=" in row for row in traces)
    assert any("method=direct_place" in row and "guidance_ms=" in row for row in traces)
    assert all(place not in row and farewell not in row and content not in row for row in traces)


@pytest.mark.parametrize("version", [PERSONA_CONVERSATION_VERSION, ENGAGED_PERSONA_CONVERSATION_VERSION])
def test_character_scopes_topic_endings_and_leaves_session_open_until_close(tmp_path, live_transport, monkeypatch, version):
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "integrated")
    monkeypatch.setenv("RDP_DIALOGUE_STYLE", "character")
    monkeypatch.setitem(DIALOGUE_STYLE_VERSIONS, "character", version)
    question = "その表示について、ほかに気づいたことはありますか？"
    # Routing and reply metadata can disagree. A topic dismissal can also match an older sign-off pattern.
    turns = [
        ("出口の表示が気になりました。", ["experience"], "clarify", question, "clarify", ["experience"]),
        ("特にないです。それくらいかな。", ["closing"], "acknowledge", "うん、聞けてよかったです。",
         "acknowledge", []),
        ("その案内板の話はもう結構です。", ["boundary"], "acknowledge", "うん、分かりました。",
         "acknowledge", ["boundary"]),
        ("そうですね。", [], "closing", "ええ。", "acknowledge", []),
        ("では、そろそろおいとまします。", ["closing"], "closing", "お気をつけて。", "closing", ["closing"]),
        ("その前に、星の模型が面白かったです。", ["experience"], "acknowledge", "どんな星座に見えたかな。",
         "acknowledge", ["experience"]),
    ]
    called = []

    def transport(url, **kwargs):
        body = kwargs["json"]
        task = body["response_format"]["json_schema"]["name"]
        if task == "regional_schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "声"}], categories=["案内"]).model_dump())
        if task == "regional_extract":
            return reply(Extraction(candidates=[]).model_dump())
        assert task == "regional_dialogue_turn"
        payload = json.loads(body["messages"][-1]["content"])["messages"]
        text, intentions, interaction, words, _, _ = turns[len(called)]
        assert payload[-1]["text"] == text
        if len(called) == 1:
            assert payload[-2] == {"role": "assistant", "text": question}
        called.append(text)
        return reply({"route": "hearing", "query": "", "question": "", "reason": "会話の流れ",
                      "intentions": intentions, "reply": DialogueReply(text=words, interaction=interaction).model_dump()})

    monkeypatch.setattr(httpx, "post", transport)
    with TestClient(create_app(db_path=tmp_path / "scoped-turns.sqlite3", ai_mode="llm", provider=live_transport)) as api:
        conversation = start(api, project(api))
        for index, (text, _, _, words, interaction, intentions) in enumerate(turns):
            saved = send(api, conversation, text, f"scope-{index}")
            response = saved["messages"][-1]
            assert response["text"] == words and response["interaction"] == interaction
            assert response["knowledge_route"]["intentions"] == intentions
            assert saved["status"] == "active" and not saved.get("processing_job_id")
        closed = ok(api.post(f"/api/conversations/{conversation['id']}/close", json={}))
        assert closed["status"] == "closed" and closed["processing_job_id"]
    assert called == [turn[0] for turn in turns]


@pytest.mark.parametrize("failure", ["disabled", "invalid_route", "empty_query", "invented_question", "timeout"])
def test_router_failure_uses_rules_without_resending(tmp_path, live_transport, monkeypatch, failure):
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "rules" if failure == "disabled" else "llm")
    calls = []

    def post(url, **kwargs):
        task = kwargs["json"]["response_format"]["json_schema"]["name"]
        calls.append(task)
        if task == "regional_schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
        if task == "regional_knowledge_route":
            if failure == "timeout":
                raise httpx.ReadTimeout("synthetic timeout")
            return reply({"route": "invalid" if failure == "invalid_route" else "guidance",
                          "query": " " if failure == "empty_query" else "休憩所 場所",
                          "question": "休憩所はどこですか？", "intentions": ["question"], "reason": "試験"})
        return reply(DialogueReply(text="その景色が印象に残ったんですね。").model_dump())

    monkeypatch.setattr(httpx, "post", post)
    with TestClient(create_app(db_path=tmp_path / "fallback.sqlite3", ai_mode="llm", provider=live_transport)) as api:
        text = "展望台からの景色が気持ちよかったです。"
        conversation = start(api, project(api))
        user, assistant = send(api, conversation, text, "same")["messages"][-2:]
        assert user["text"] == text and user["reply_state"] == "succeeded"
        assert assistant["knowledge_route"]["route"] == "hearing"
        assert assistant["knowledge_route"].get("method") == (None if failure == "disabled" else "rules_fallback")
        assert send(api, conversation, text, "same")["messages"][-1]["id"] == assistant["id"]
    expected = ["regional_schema", "regional_dialogue"]
    if failure != "disabled":
        expected.insert(1, "regional_knowledge_route")
    assert calls == expected


def test_archived_real_results_decode_on_current_transport(live_transport, monkeypatch):
    fixture_path = Path(__file__).resolve().parents[2] / "docs/evaluation/fixtures/archived-provider-outputs.json"
    rows = json.loads(fixture_path.read_text(encoding="utf-8"))
    fixture = iter(rows)

    def post(url, **kwargs):
        row = next(fixture)
        assert url == "https://api.openai.com/v1/chat/completions"
        assert kwargs["json"]["response_format"]["json_schema"]["name"] == f"regional_{row['task']}"
        return reply(row["output"])

    monkeypatch.setattr(httpx, "post", post)
    for row in rows:
        task, original = row["task"], row["output"]
        result = live_transport._json("", {}, OUTPUT_MODELS[task], task)
        for field in OUTPUT_MODELS[task].model_fields:
            if field in original and field not in {"categories", "category_icons"}:
                assert result[field] == original[field]
        if task == "schema":
            # 11/16's return had no appearance data. The compatibility layer
            # accepts it, retaining all prior categories and a fallback.
            assert set(original["categories"]) <= set(result["categories"])
            assert result["categories"].count("その他") == 1
    assert Counter(row["task"] for row in rows) == {"schema": 2, "dialogue": 8, "extract": 4, "summary": 2}
    assert all(item["state"] == "succeeded" for item in live_transport.allowance.executions())


def test_live_http_contract_and_durable_workflow(postgres_dsn, store, live_transport, monkeypatch):
    monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
    add_staff(store, "park", "park-admin")
    add_staff(store, "museum", "museum-admin")
    app = create_app(database_url=postgres_dsn, ai_mode="llm", provider=live_transport, generation_enabled=True)
    turns = [
        "星座模型を自分で動かせたのが面白かったです。でも、2階のエレベーターの場所が分からなくて少し迷いました。",
        "休憩所はどこにありますか？",
        "休憩所の入場料はいくらですか？",
        "そこがどこだったか覚えていません。椅子は数本あったと思います。お答えは控えます。",
    ]
    museum_text = "休憩所は銀色の扉の前にあります。"
    park_text = "休憩所は東入口にあります。"
    calls = []
    conversation_id = None

    def post(url, **kwargs):
        body = kwargs["json"]
        contract = body["response_format"]["json_schema"]
        assert url == "https://api.openai.com/v1/chat/completions"
        assert contract["strict"] is True and body["store"] is False and not kwargs["follow_redirects"]
        task = contract["name"].removeprefix("regional_")
        payload = json.loads(body["messages"][-1]["content"])
        calls.append(task)
        if task == "schema":
            museum_schema = payload["survey"]["purpose"] == "展示と来館時の移動を改善する"
            category = "展示体験" if museum_schema else "園路"
            proposal = SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=[category, "案内"],
                                      category_icons=[{"category": category, "icon": "exhibition" if museum_schema else "wayfinding"}])
            return reply(proposal.model_dump())
        if task == "facility_answer":
            assert payload["question"] == turns[1]
            option, = payload["statements"]
            assert option["text"] == museum_text
            assert park_text not in json.dumps(payload, ensure_ascii=False)
            with store.connection() as conn:
                saved = store.get(conn, "conversation", conversation_id)["messages"][-1]
            assert (saved["text"], saved["reply_state"]) == (payload["question"], "running")
            return reply(FacilityAnswerPlan(statement_ids=[option["id"]]).model_dump())
        if task == "dialogue":
            message = payload["messages"][-1]
            assert message["role"] == "user"
            # This is a separately opened PostgreSQL connection while the
            # provider callback runs. The source already has a durable receipt.
            with store.connection() as conn:
                saved = store.get(conn, "conversation", conversation_id)["messages"][-1]
            assert (saved["id"], saved["text"], saved["reply_state"]) == (message["id"], message["text"], "running")
            if message["text"] == turns[3]:
                return reply({"text": "途中"}, finish="length")
            result = {"text": "お話をありがとうございます。", "interaction": "acknowledge",
                      "presentation": {"expression": "warm", "gesture": "none", "intensity": 0.2},
                      "knowledge_source_ids": []}
            assert "knowledge_context" not in payload
            return reply(result)
        if task == "extract":
            assert all(message["role"] == "user" for message in payload["messages"])
            assert [message["text"] for message in payload["messages"]] == turns
            assert "knowledge_context" not in payload and museum_text not in json.dumps(payload, ensure_ascii=False)
            ids = [msg["id"] for msg in payload["messages"]]
            evidence = {"message_id": ids[3], "quote": "数本"}
            return reply(Extraction(candidates=[
                {"item_id": "voice", "category": "展示体験", "value": "模型", "summary": "星座模型を操作できて面白かった",
                 "kind": "appreciation", "sentiment": "positive", "evidence": [{"message_id": ids[0], "quote": turns[0].split("。")[0]}]},
                {"item_id": "voice", "category": "案内", "value": "エレベーター", "summary": "エレベーターが見つからず迷った",
                 "kind": "problem", "sentiment": "negative", "location": "2階",
                 "evidence": [{"message_id": ids[0], "quote": "2階のエレベーターの場所が分からなくて少し迷いました"}]},
                {"item_id": "voice", "category": "案内", "value": "休憩所", "summary": "休憩所の場所を尋ねた", "kind": "inquiry",
                 "evidence": [{"message_id": ids[1], "quote": turns[1]}]},
                {"item_id": "voice", "category": "その他", "value": "椅子", "summary": "椅子を見たが数は曖昧", "kind": "context",
                 "evidence": [{"message_id": ids[3], "quote": turns[3]}], "attributes": [
                     {"name": "quantity", "label": "椅子の数量", "value": 3, "raw_text": "数本", "unit": "本",
                      "approximate": True, "evidence": [evidence]},
                 ]},
                {"item_id": "voice", "category": "その他", "value": "外部施設", "summary": "架空の根拠なしの抽出",
                 "evidence": [{"message_id": ids[0], "quote": "原文に無い引用"}]},
            ]).model_dump())
        assert task == "summary"
        concerned = next(obs for obs in payload["observations"] if obs["kind"] == "problem")
        assert payload["scope"]["survey_id"] == museum["id"]
        observations = payload["observations"]
        return reply({"claims": [{
            "kind": "overview", "text": "模型の体験が好評な一方、移動時に迷った声があります。休憩所の場所の質問と、椅子の本数が曖昧だという申告もあります。",
            "supporting_observation_ids": [obs["id"] for obs in observations],
            "supporting_evidence": [{"observation_id": obs["id"], **obs["evidence"][0]} for obs in observations],
            "interpretation_type": "direct", "topic_id": None,
        }, {
            "kind": "concern", "text": "架空の根拠なしの要約",
            "supporting_observation_ids": [concerned["id"]],
            "supporting_evidence": [{"observation_id": concerned["id"], "message_id": concerned["evidence"][0]["message_id"],
                                     "quote": "原文に無い引用"}],
            "interpretation_type": "direct", "topic_id": None,
        }], "topic_relations": []})

    def checked(response, expected):
        assert response.status_code == expected, response.json()
        return response.json()

    transport_errors = []

    def checked_post(*args, **kwargs):
        try:
            return post(*args, **kwargs)
        except (AssertionError, KeyError, StopIteration, ValueError) as error:
            transport_errors.append((type(error).__name__, str(error)))
            raise

    monkeypatch.setattr(httpx, "post", checked_post)
    # Keep the worker deterministic here by processing persisted job IDs
    # explicitly. Other integration suites exercise the running worker.
    with browsers(app) as (museum_staff, park_staff, visitor):
        app.state.job_worker.stop()
        try:
            login(museum_staff, "museum-admin")
            login(park_staff, "park-admin")
            museum = checked(museum_staff.post("/api/projects/start", json={"title": "架空展示館", "purpose": "展示と来館時の移動を改善する"}), 201)
            park = checked(park_staff.post("/api/projects/start", json={"title": "架空公園", "purpose": "園路を改善する"}), 201)
            assert museum["active_schema_id"] != park["active_schema_id"]
            for staff, facility, text in ((museum_staff, "museum", museum_text), (park_staff, "park", park_text)):
                checked(staff.post("/api/knowledge", json={
                    "facility_id": facility, "title": "架空休憩所の場所", "content": text,
                    "source_type": "fictional", "status": "active", "effective_from": "2000-01-01",
                }), 201)
            survey_scope = {"survey_id": museum["id"]}
            assert checked(museum_staff.get("/api/results", params=survey_scope), 200)["counts"]["included"] == 0
            initial = checked(visitor.post("/api/visitor/conversations", json=survey_scope, headers=VISITOR), 201)
            conversation_id = initial["id"]
            url = f"/api/visitor/conversations/{conversation_id}"
            for index, text in enumerate(turns):
                submitted = {"text": text, "client_message_id": f"visitor-message-{index}"}
                before = len(calls)
                saved = checked(visitor.post(url + "/messages", json=submitted, headers=VISITOR), 200)
                last = saved["messages"][-1]
                if index == 1:
                    assert last["knowledge_references"][0]["excerpt"] == museum_text
                elif index == 2:
                    assert "確認できません" in last["text"] and not last["knowledge_references"]
                elif index == 3:
                    assert last["text"] == text and last["reply_state"] == "failed"
                assert len(calls) - before == (0 if index == 2 else 1)
                checked(visitor.post(url + "/messages", json=submitted, headers=VISITOR), 200)
                assert len(calls) - before == (0 if index == 2 else 1)
            checked(visitor.post(url + "/close", json={}, headers=VISITOR), 202)
            queued = checked(museum_staff.get("/api/results", params=survey_scope), 200)
            assert queued["counts"]["processing_pending"] == 1 and queued["counts"]["included"] == 0
            service = app.state.service
            closure = service.get_conversation(conversation_id)
            assert service.run_job(closure["processing_job_id"])["state"] == "succeeded"
            after = checked(museum_staff.get("/api/results", params=survey_scope), 200)
            assert after["scope"]["origin"] == "llm" and after["counts"]["included"] == 4
            assert after["counts"]["held"] == 1
            assert {topic["section"] for topic in after["topics"]} == {"positive", "concern", "inquiry", "other"}
            voices = checked(museum_staff.get("/api/candidates", params=survey_scope), 200)
            uncertain = next(item for item in voices if item["kind"] == "context")
            assert not uncertain["attributes"] and uncertain["ai_proposal"]["attributes"][0]["value"] == 3
            assert uncertain["quarantined_attributes"][0]["validation_issues"]
            stored = checked(museum_staff.get(f"/api/conversations/{conversation_id}"), 200)
            originals = {item["id"]: item["text"] for item in stored["messages"] if item["role"] == "user"}
            assert list(originals.values()) == turns
            unsupported = next(item for item in voices if item["summary"] == "架空の根拠なしの抽出")
            assert unsupported["aggregation_status"] == "held" and unsupported["validation_issues"]
            assert all(evidence["quote"] in originals[evidence["message_id"]]
                       for voice in voices if voice != unsupported for evidence in voice["evidence"])
            assert park_staff.get("/api/results", params=survey_scope).status_code == 404
            assert park_staff.get(f"/api/conversations/{conversation_id}").status_code == 404
            assert museum_staff.post("/api/results/generate", json=survey_scope).status_code == 403
            monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "true")
            summary = checked(museum_staff.post("/api/results/generate", json=survey_scope), 202)
            monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
            assert service.run_job(summary["id"])["state"] == "queued"
            assert calls.count("summary") == 0
            monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "true")
            assert service.run_job(summary["id"])["state"] == "succeeded", (calls, transport_errors)
            monkeypatch.setenv("AI_ENRICHMENT_ENABLED", "false")
            insight = checked(museum_staff.get("/api/results", params=survey_scope), 200)["insight"]
            assert insight["state"] == "current"
            assert insight["claims"][0]["review_urls"]
            assert [claim["id"] for claim in insight["claims"]] == [insight["overview_claim_id"]]
            concern = next(item for item in voices if item["kind"] == "problem")
            corrected = checked(museum_staff.patch("/api/candidates/" + concern["id"], json={
                "status": "confirmed", "expected_revision": concern["revision"], "summary": "2階のエレベーターで迷った",
            }), 200)
            assert corrected["evidence"] == concern["evidence"] and corrected["ai_proposal"] == concern["ai_proposal"]
            assert corrected["history"] and corrected["revision"] == concern["revision"] + 1
            stale = checked(museum_staff.get("/api/results", params=survey_scope), 200)["insight"]
            assert stale["state"] == "stale" and not stale["claims"]
            assert Counter(calls) == {"schema": 2, "dialogue": 2, "facility_answer": 1, "extract": 1, "summary": 1}
            counts = Counter(entry["state"] for entry in live_transport.allowance.executions())
            assert counts == {"succeeded": 6, "failed": 1}
        finally:
            if app.state.service is not None:
                app.state.service.store.close()

