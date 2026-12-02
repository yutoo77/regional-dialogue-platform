"""Facility-scoped RAG checks using synthetic text and substituted transports."""
from array import array
from contextlib import closing
import json
from threading import Event

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app.knowledge import KnowledgeService
from backend.app.main import create_app
from backend.app.models import FacilityAnswerPlan, SchemaProposal
from backend.app.natural_guidance import NaturalFacilityAnswer
from backend.app.pg_store import PostgresStore
from backend.app.retrieval import INDEX_VERSION, EmbeddingUnavailable, HybridRetriever, OllamaEmbeddings, passages_for
from backend.app.store import Store
from backend.tests.test_knowledge_workflow import ok, project, send, start
from backend.tests.test_live_integrated_contract import live_transport, reply


def test_hybrid_paraphrase_freshness_and_cold_index(tmp_path, monkeypatch):
    store = Store(tmp_path / "hybrid.sqlite3")
    with store.transaction() as conn:
        for facility in ("park", "another"):
            store.put(conn, "survey", {"id": facility, "title": facility})
    legacy = KnowledgeService(store)
    active = {"facility_id": "park", "status": "active", "effective_from": "2020-01-01"}
    keyword = legacy.create({**active, "title": "休憩所", "content": "休憩所は東入口です。"})
    semantic_text = "開園中は情報掲示をご覧ください。\n" * 45 + "長椅子はロビーの右手にあります。"
    semantic = legacy.create({**active, "title": "ラウンジ", "content": semantic_text})
    legacy.create({**active, "facility_id": "another", "title": "休憩所", "content": "別施設の資料"})
    legacy.create({**active, "status": "retired", "title": "休憩所", "content": "無効資料"})
    legacy.create({**active, "effective_from": "2099-01-01", "title": "休憩所", "content": "将来の資料"})
    document_call = Event()
    unblock = Event()
    state = {"digest": "a" * 64, "available": True}
    submitted = []

    def ollama(encoder, method, path, timeout, payload=None):
        assert encoder.port == 11434 and path in {"/api/embed", "/api/tags"}
        if not state["available"]:
            raise EmbeddingUnavailable("not running")
        if method == "GET":
            return {"models": [{"model": "embeddinggemma:latest", "digest": state["digest"]}]}
        inputs = payload["input"]
        submitted.extend(inputs)
        if any(text.startswith("title:") for text in inputs):
            document_call.set()
            assert unblock.wait(timeout=2)
        vectors = [([1, 0] if text.startswith("task:") or "長椅子は" in text else
                    [0.8, 0.6] if "休憩所" in text else [0, 1]) + [0] * (encoder.dimensions - 2) for text in inputs]
        return {"embeddings": vectors}

    monkeypatch.setattr(OllamaEmbeddings, "_request", ollama)
    index = HybridRetriever(OllamaEmbeddings("embeddinggemma:latest", 11434, 1))
    manager = KnowledgeService(store, index)
    cold = manager.search("park", "休憩所")
    assert cold["embedding_status"] == "warming" and cold["search_method"] == "bm25"
    assert [hit["source_id"] for hit in cold["results"]] == [keyword["source_id"]]
    assert document_call.wait(timeout=2)
    unblock.set()
    index._warm_thread.join(timeout=2)

    warm = manager.search("park", "休憩所")
    assert warm["embedding_status"] == "ready" and warm["search_method"] == "hybrid_rrf"
    assert [hit["source_id"] for hit in warm["results"]] == [keyword["source_id"], semantic["source_id"]]
    hit = warm["results"][1]
    assert hit["excerpt_start"] > 0 and hit["excerpt"] == semantic_text[hit["excerpt_start"]:hit["excerpt_end"]]
    dense = manager.search("park", "休憩所", method="dense")
    assert dense["search_method"] == "dense_cosine" and dense["results"][0]["source_id"] == semantic["source_id"]
    sparse = manager.search("park", "休憩所", method="keyword")
    assert sparse["search_method"] == "bm25" and sparse["results"][0]["source_id"] == keyword["source_id"]
    assert all(word not in text for text in submitted for word in ("別施設の資料", "無効資料", "将来の資料"))
    assert warm["excluded_counts"]["future"] == 1 and warm["excluded_counts"]["retired"] == 1

    state["digest"] = "b" * 64
    assert manager.search("park", "休憩所")["search_method"] == "bm25"
    index._warm_thread.join(timeout=2)
    updated = manager.update(semantic["source_id"], {"expected_revision": 1, "status": "retired"})
    assert updated["version"] == 2 and not manager.references_current("park", [hit])
    state["available"] = False
    fallback = manager.search("park", "休憩所")
    assert fallback["search_method"] == "bm25"
    assert [hit["document_id"] for hit in fallback["results"]] == [keyword["document_id"]]
    index._warm_thread.join(timeout=2)


def test_guidance_retrieval_keeps_a_different_requested_fact_when_one_source_dominates(tmp_path):
    store = Store(tmp_path / "guidance-coverage.sqlite3")
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "hall", "title": "展示館"})
    knowledge = KnowledgeService(store)
    active = {"facility_id": "hall", "status": "active", "effective_from": "2020-01-01"}
    room = knowledge.create({**active, "title": "分光実験室の場所", "content": "分光実験室は西棟の３階にあります。\n\n" * 70})
    hours = knowledge.create({**active, "title": "分光実験室の入室時間", "content": "分光実験室の入室は１６時３０分までです。"})

    class FixtureRank:
        @staticmethod
        def rank(facility, query, documents, method):
            assert facility == "hall" and set(documents) == {room["document_id"], hours["document_id"]}
            location_chunks = passages_for(room["document_id"], room["title"], room["content"])
            hours_chunk, = passages_for(hours["document_id"], hours["title"], hours["content"])
            return [(chunk, 1.0) for chunk in location_chunks[:3]] + [(hours_chunk, 0.5)], "hybrid_rrf", "ready"

    knowledge.retriever = FixtureRank()
    question = "分光実験室はどこですか？何時まで入れますか？"
    result = knowledge.search("hall", "分光実験室 場所 入室時間", limit=2,
                              include_source_snapshot=True, answer_question=question)
    assert {hit["document_id"] for hit in result["results"]} == {room["document_id"], hours["document_id"]}
    options = knowledge.answer_options("hall", result, question)
    assert {hit["document_id"] for hit in options.values()} == {room["document_id"], hours["document_id"]}


class FixtureEmbeddings(OllamaEmbeddings):
    dimensions = 768

    def __init__(self, digest_character="a", before_document_embedding=None):
        super().__init__("embeddinggemma:latest", 11434, 1)
        self.digest = digest_character * 64
        self.document_inputs = []
        self.before_document_embedding = before_document_embedding

    def identity(self, *, background=False):
        return self.model, self.digest

    def stored_identity(self):
        return (*self.identity(), self.dimensions)

    def embed(self, inputs, *, background=False):
        documents = [text for text in inputs if text.startswith("title:")]
        if documents:
            self.document_inputs.extend(documents)
            if self.before_document_embedding:
                self.before_document_embedding()
        return [array("f", [1] + [0] * (self.dimensions - 1)) for _ in inputs]


def _wait_for_warmup(index):
    index._warm_thread.join(timeout=8)
    assert not index._warm_thread.is_alive()


def test_postgres_hybrid_reuses_passage_vectors_after_restart(postgres_dsn):
    encoder = FixtureEmbeddings()
    with closing(PostgresStore(postgres_dsn)) as store:
        with store.transaction() as conn:
            for facility in ("park", "another"):
                store.put(conn, "facility", {"id": facility, "title": facility})
        knowledge = KnowledgeService(store)
        active = {"title": "休憩所", "status": "active", "effective_from": "2020-01-01"}
        local = knowledge.create({**active, "facility_id": "park", "content": "休憩所は東入口です。"})
        foreign = knowledge.create({**active, "facility_id": "another", "content": "休憩所は西入口です。"})
        index = HybridRetriever(encoder, persistence=store)
        manager = KnowledgeService(store, index)
        for facility in ("park", "another"):
            assert manager.search(facility, "休憩所")["search_method"] == "bm25"
            _wait_for_warmup(index)
        assert len(encoder.document_inputs) == 2

    restarted = FixtureEmbeddings()
    with closing(PostgresStore(postgres_dsn)) as store:
        index = HybridRetriever(restarted, persistence=store)
        manager = KnowledgeService(store, index)
        assert manager.search("park", "休憩所")["search_method"] == "bm25"
        _wait_for_warmup(index)
        result = manager.search("park", "休憩所")
        hit, = result["results"]
        assert result["search_method"] == "hybrid_rrf"
        assert hit["document_id"] == local["document_id"]
        assert hit["excerpt"] == local["content"]
        assert not restarted.document_inputs
        vectors = store.load_knowledge_embeddings(
            "park", [local["document_id"], foreign["document_id"]], INDEX_VERSION, restarted.stored_identity()
        )
        assert set(vectors) == {(local["document_id"], 0, len(local["content"]))}
        assert store.load_knowledge_embeddings("another", [foreign["document_id"]], INDEX_VERSION, restarted.stored_identity())
        assert not store.load_knowledge_embeddings(
            "park", [local["document_id"]], INDEX_VERSION, FixtureEmbeddings("b").stored_identity()
        )
        assert not store.load_knowledge_embeddings(
            "park", [local["document_id"]], INDEX_VERSION, (*restarted.identity(), 384)
        )


def test_postgres_hybrid_does_not_restore_superseded_vectors(postgres_dsn):
    encoding = Event()
    revision_committed = Event()

    def wait_for_revision():
        encoding.set()
        assert revision_committed.wait(timeout=8)

    with closing(PostgresStore(postgres_dsn)) as store:
        with store.transaction() as conn:
            store.put(conn, "facility", {"id": "park", "title": "架空の公園"})
        knowledge = KnowledgeService(store)
        old = knowledge.create({"facility_id": "park", "title": "休憩所", "content": "休憩所は東入口です。",
                                "status": "active", "effective_from": "2020-01-01"})
        old_index = HybridRetriever(FixtureEmbeddings(), persistence=store)
        KnowledgeService(store, old_index).search("park", "休憩所")
        _wait_for_warmup(old_index)
        assert store.load_knowledge_embeddings(
            "park", [old["document_id"]], INDEX_VERSION, old_index.embeddings.stored_identity()
        )

        encoder = FixtureEmbeddings("b", wait_for_revision)
        index = HybridRetriever(encoder, persistence=store)
        manager = KnowledgeService(store, index)
        manager.search("park", "休憩所")
        try:
            assert encoding.wait(timeout=8)
            current = knowledge.update(old["source_id"], {
                "expected_revision": 1, "content": "休憩所は北入口です。", "status": "active",
            })
        finally:
            revision_committed.set()
            _wait_for_warmup(index)
        with store.connection() as conn:
            saved = conn.execute("SELECT document_id FROM knowledge_passage_embeddings WHERE source_id = %s",
                                 (old["source_id"],)).fetchall()
            assert saved == []
            assert store.get(conn, "knowledge_version", old["document_id"])["content"] == old["content"]

        manager.search("park", "休憩所")
        _wait_for_warmup(index)
        result = manager.search("park", "休憩所")
        assert result["search_method"] == "hybrid_rrf"
        hit, = result["results"]
        assert hit["document_id"] == current["document_id"] and hit["excerpt"] == current["content"]
        assert store.load_knowledge_embeddings("park", [current["document_id"]], INDEX_VERSION, encoder.stored_identity())
        knowledge.update(old["source_id"], {"expected_revision": 2, "status": "retired"})
        assert not manager.search("park", "休憩所")["results"]
        assert not store.load_knowledge_embeddings("park", [current["document_id"]], INDEX_VERSION, encoder.stored_identity())


@pytest.mark.parametrize("scenario", ["sufficient", "retry_then_sufficient", "retry_exhausted", "retry_same_bm25",
                                      "invalid_quote", "foreign_citation", "unverified_answer_text", "clarify"])
def test_agentic_guidance_uses_only_verified_passages(tmp_path, live_transport, monkeypatch, scenario):
    monkeypatch.setenv("RDP_KNOWLEDGE_SEARCH", "agentic")
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "llm")
    question = "たくさん歩いたので、少し腰を下ろせるところに寄りたいな。"
    evidence_text = "休憩所は東入口前の青い建物です。"
    calls = []
    assessments = []
    retry = scenario.startswith("retry")

    def unavailable(*args, **kwargs):
        raise EmbeddingUnavailable("local encoder not running")

    def post(url, **kwargs):
        body = kwargs["json"]
        contract = body["response_format"]["json_schema"]
        task = contract["name"].removeprefix("regional_")
        payload = json.loads(body["messages"][-1]["content"])
        calls.append(task)
        if task == "schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
        if task == "knowledge_route":
            assert payload["text"] == question
            return reply({"route": "guidance", "query": "ラウンジ" if retry else "休憩所", "reason": "施設案内",
                          "intentions": ["question"], "question": question})
        if task == "knowledge_assess":
            assert body["store"] is False and contract["strict"] is True
            assert payload["question"] == question and payload["history"][0]["role"] == "assistant"
            assert "西入口" not in json.dumps(payload, ensure_ascii=False)
            assessments.append((payload["query"], payload["remaining_searches"]))
            result = {"action": "insufficient", "evidence": [], "retry_query": "", "retry_method": "hybrid"}
            if retry and (payload["remaining_searches"] == 1 or scenario == "retry_exhausted"):
                if payload["remaining_searches"] == 1:
                    assert all(evidence_text not in hit["excerpt"] for hit in payload["passages"])
                return reply({**result, "action": "retry",
                              "retry_query": "ラウンジ" if scenario == "retry_same_bm25" else "休憩所 東入口",
                              "retry_method": "keyword"})
            if scenario == "clarify":
                return reply({**result, "action": "clarify"})
            hit = next(hit for hit in payload["passages"] if evidence_text in hit["excerpt"])
            quote = "資料にない出典" if scenario == "invalid_quote" else evidence_text
            return reply({**result, "action": "sufficient", "evidence": [{"chunk_id": hit["chunk_id"], "quote": quote}]})
        assert task == "facility_answer"
        option, = payload["statements"]
        assert evidence_text in option["text"] and "西入口" not in option["text"]
        selected = foreign["source_id"] if scenario == "foreign_citation" else option["id"]
        plan = FacilityAnswerPlan(statement_ids=[selected]).model_dump()
        if scenario == "unverified_answer_text":
            plan["text"] = "休憩所は北口です。"
        return reply(plan)

    monkeypatch.setattr(OllamaEmbeddings, "_request", unavailable)
    monkeypatch.setattr(httpx, "post", post)
    app = create_app(db_path=tmp_path / "agentic.sqlite3", ai_mode="llm", provider=live_transport)
    with TestClient(app) as api:
        survey, other = project(api), project(api)
        active = {"status": "active", "effective_from": "2020-01-01"}
        local = ok(api.post("/api/knowledge", json={**active, "facility_id": survey["facility_id"], "title": "休憩所",
                                                  "content": "現在の案内。\n" + evidence_text}))
        ok(api.post("/api/knowledge", json={**active, "facility_id": survey["facility_id"], "title": "ラウンジ",
                                          "content": "ラウンジの写真展示のお知らせです。"}))
        foreign = ok(api.post("/api/knowledge", json={**active, "facility_id": other["facility_id"], "title": "休憩所",
                                                    "content": "休憩所は西入口です。"}))
        conversation = start(api, survey)
        user, message = send(api, conversation, question, "guide")["messages"][-2:]
        assert user["text"] == question and user["reply_state"] == "succeeded"
        assert message["knowledge_route"]["method"] == "llm"
        assert message["knowledge_retrieval"]["retrieval_attempts"] == (2 if retry and scenario != "retry_same_bm25" else 1)
        if scenario in {"retry_same_bm25", "retry_exhausted", "invalid_quote"}:
            assert message["knowledge_retrieval"]["fallback_reason"] == {
                "retry_same_bm25": "repeat_search", "retry_exhausted": "retry_exhausted", "invalid_quote": "invalid_assessment_quote",
            }[scenario]
        if scenario in {"sufficient", "retry_then_sufficient"}:
            hit, = message["knowledge_references"]
            assert evidence_text in hit["excerpt"] and evidence_text in message["text"]
            assert hit["document_id"] == local["document_id"]
            assert hit["excerpt"] == local["content"][hit["excerpt_start"]:hit["excerpt_end"]]
        else:
            assert message["knowledge_references"] == []
            if scenario == "clarify":
                assert message["interaction"] == "clarify"
            else:
                assert "確認でき" in message["text"]
    assert assessments == ([("ラウンジ", 1)] if scenario == "retry_same_bm25" else
                           [("ラウンジ", 1), ("休憩所 東入口", 0)] if retry else [("休憩所", 1)])
    assert calls.count("facility_answer") == (scenario in {
        "sufficient", "retry_then_sufficient", "foreign_citation", "unverified_answer_text",
    })
    assert live_transport.allowance.summary()["requests_reserved"] == len(calls)


@pytest.mark.parametrize("alias_status", [
    "supported", "natural", "quoted", "location", "empty_plan", "ambiguous", "foreign", "expired",
])
def test_agentic_alias_requires_current_unambiguous_local_bridge(tmp_path, live_transport, monkeypatch, alias_status):
    monkeypatch.setenv("RDP_KNOWLEDGE_SEARCH", "agentic")
    monkeypatch.setenv("AI_KNOWLEDGE_ROUTING", "integrated")
    natural = alias_status in {"natural", "quoted", "empty_plan"}
    monkeypatch.setenv("RDP_GUIDANCE_ANSWER", "natural" if natural else "sealed")
    alias_name = "夜空デッキ" if alias_status == "quoted" else "星見ラウンジ"
    bridge_title = f"{alias_name}の案内"
    alias = f"{alias_name}は青波科学館の休憩所の愛称です。"
    hours = "休憩所の利用時間は9時から16時30分です。"
    question = f"{alias_name}は何時まで使えますか？"
    visitor_text = question
    query = f"青波科学館の{alias_name}は何時まで利用できるか"
    resolved = "休憩所は何時まで使えますか?"
    if alias_status == "quoted":
        alias = "「夜空デッキ」は休憩所の愛称です。"
        visitor_text = "友達が夜空デッキって呼んでました。夜空デッキは何時まで使えますか？"
    if alias_status == "location":
        hours = "休憩所は東入口にあります。ただし、団体での利用には事前予約が必要です。"
        question = "星見ラウンジって、北口にあるんでしたっけ？"
        visitor_text = question
        query = "星見ラウンジ 休憩所 場所"
        resolved = "休憩所って、北口にあるんでしたっけ?"

    def unavailable(*args, **kwargs):
        raise EmbeddingUnavailable("synthetic cold encoder")

    def transport(url, **kwargs):
        body = kwargs["json"]
        task = body["response_format"]["json_schema"]["name"]
        payload = json.loads(body["messages"][-1]["content"])
        if task == "regional_schema":
            return reply(SchemaProposal(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["案内"]).model_dump())
        if task == "regional_dialogue_turn":
            return reply({"route": "guidance", "query": query, "question": question,
                          "reason": "利用時間", "intentions": ["question"], "reply": None})
        if task == "regional_knowledge_assess":
            excerpts = {row["excerpt"]: row["chunk_id"] for row in payload["passages"]}
            assert "星見ラウンジは他館の展望台の愛称です。" not in excerpts
            votes = [{"chunk_id": excerpts[quote], "quote": quote} for quote in (alias, hours) if quote in excerpts]
            return reply({"action": "sufficient" if votes else "insufficient", "evidence": votes,
                          "retry_query": "", "retry_method": "hybrid"})
        assert alias_status in {"supported", "natural", "quoted", "location", "empty_plan"}
        assert task == ("regional_facility_natural_answer" if natural else "regional_facility_answer")
        # Replay the trial model's abstention when it only sees the literal
        # alias and canonical excerpts, without the verified relationship.
        if natural and ("context" not in payload or alias_status == "empty_plan"):
            return reply(NaturalFacilityAnswer(statement_ids=[], claims=[], unanswered=True).model_dump())
        assert payload["question"] == question
        assert payload["context"] == {"resolved_question": resolved,
                                      "alias_statement": {"title": bridge_title, "text": alias}}
        option, = payload["statements"]
        assert option["text"] == hours
        if natural:
            return reply(NaturalFacilityAnswer(statement_ids=[option["id"]], claims=[{
                "statement_id": option["id"], "quote": hours, "text": "休憩所なら午後4時半まで使えますよ。",
            }]).model_dump())
        return reply(FacilityAnswerPlan(statement_ids=[option["id"]]).model_dump())

    monkeypatch.setattr(OllamaEmbeddings, "_request", unavailable)
    monkeypatch.setattr(httpx, "post", transport)
    with TestClient(create_app(db_path=tmp_path / "alias.sqlite3", ai_mode="llm", provider=live_transport)) as api:
        survey = ok(api.post("/api/projects/start", json={"title": "【架空】青波科学館の見学体験", "purpose": "体験の調査"}))
        foreign = project(api)
        common = {"facility_id": survey["facility_id"], "status": "active", "effective_from": "2020-01-01"}
        local = ok(api.post("/api/knowledge", json={**common, "title": "利用時間", "content": hours}))
        bridge = ok(api.post("/api/knowledge", json={**common, "title": bridge_title, "content": alias,
                        **({"facility_id": foreign["facility_id"]} if alias_status == "foreign" else {}),
                        **({"effective_to": "2021-01-01"} if alias_status == "expired" else {})}))
        if alias_status == "ambiguous":
            ok(api.post("/api/knowledge", json={**common, "title": "星見ラウンジの別資料",
                                               "content": "星見ラウンジは青波科学館の展望台の愛称です。"}))
        else:
            ok(api.post("/api/knowledge", json={**common, "facility_id": foreign["facility_id"], "title": "星見ラウンジ",
                                               "content": "星見ラウンジは他館の展望台の愛称です。"}))
        conversation = start(api, survey)
        saved = send(api, conversation, visitor_text, "alias")["messages"][-1]
    if alias_status in {"supported", "natural", "quoted", "location"}:
        spoken = "休憩所なら午後4時半まで使えますよ。" if natural else hours
        assert saved["knowledge_route"]["question"] == question
        if alias_status == "location":
            assert saved["text"].startswith("星見ラウンジは休憩所のことです。\n"), saved.get("knowledge_retrieval")
            assert spoken in saved["text"] and "北口" not in saved["text"]
        else:
            assert saved["text"] == f"{alias_name}は休憩所のことです。\n{spoken}"
        assert saved["knowledge_source_ids"] == [bridge["source_id"], local["source_id"]]
        assert [row["excerpt"] for row in saved["knowledge_references"]] == [alias, hours]
    else:
        assert saved["knowledge_references"] == [] and "確認できませんでした" in saved["text"]
