"""Offline comparison through the production service and parsers with fixed substitutes."""
from __future__ import annotations

import argparse
from array import array
from collections import Counter
from hashlib import sha256
from itertools import count
import json
import math
import os
from pathlib import Path
import socket
from statistics import mean
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import unicodedata
from unittest.mock import patch

import httpx

FIXTURE = Path(__file__).parent / "cases" / "applied_ai_v1.json"
FIXTURE_SHA256 = "d1ac5ba763148cc5762467ec1e8039301d6b51375171759981e5df7e5991f316"
CHECKOUT = Path(__file__).resolve().parents[1]
ENDPOINT = "https://offline-eval.invalid/v1/chat/completions"
GROUPS = (
    ("分光実験室", "分光"), ("投影室",), ("休憩所", "腰を下ろ"), ("長椅子", "座れる", "芝生"),
    ("ラウンジ",), ("車椅子",), ("プリズム",),
)
INTENTS = {"feedback": "experience", "chat": "smalltalk"}


def norm(text):
    return unicodedata.normalize("NFKC", text or "").casefold()


def read_fixture():
    raw = FIXTURE.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != FIXTURE_SHA256:
        raise ValueError("Applied AI v1 fixture checksum changed; use a new version for revised truths.")
    return json.loads(raw)


class FixedEmbeddings:
    """Synthetic concept dimensions, independent of equivalence judgments in retrieval."""

    dimensions = len(GROUPS) + 1

    def __init__(self):
        self.counts = Counter()

    def identity(self, *, background=False):
        return "offline-synthetic-v1", "1" * 64

    def embed(self, inputs, *, background=False):
        vectors = []
        for text in inputs:
            is_passage = text.startswith("title:")
            self.counts["passage" if is_passage else "query"] += 1
            if is_passage:
                # Keep title phrases out of the deliberately simple embedding proxy.
                text = text.split(" | text: ", 1)[1]
            vector = [float(any(term in text for term in terms)) for terms in GROUPS]
            vector.append(float(not any(vector)))
            length = math.hypot(*vector)
            vectors.append(array("f", (value / length for value in vector)))
        return vectors


def block_network(*args, **kwargs):
    raise AssertionError("This evaluation must not open any network connection.")


def local_only(original, port, *, address_parameter):
    def call(first, second, *args, **kwargs):
        address = (first, second) if address_parameter else second
        if port is None or address != ("127.0.0.1", port):
            block_network()
        return original(first, second, *args, **kwargs)
    return call


class ScriptedTransport:
    """Provide fixed outcomes over the repository's real LLM protocol and parsers."""

    def __init__(self, models, service):
        self.models, self.service = models, service
        self.case, self.calls, self.failures = {}, [], []
        self.conversation_id = self.expected_saved = None

    def begin(self, case, conversation_id=None, saved_text=None):
        self.case, self.calls, self.failures = case, [], []
        self.conversation_id, self.expected_saved = conversation_id, saved_text

    def __call__(self, url, **kwargs):
        task = "transport"
        try:
            assert url == ENDPOINT, "Fixture provider unexpectedly selected another endpoint"
            body = kwargs["json"]
            schema = body["response_format"]["json_schema"]
            task = schema["name"].removeprefix("regional_")
            payload = json.loads(body["messages"][-1]["content"])
            self.calls.append({"task": task, "bytes": len(httpx.Request("POST", url, json=body).content), "payload": payload})
            if self.expected_saved is not None:
                actual = self.service.get_conversation(self.conversation_id)["messages"][-1]
                assert actual["role"] == "user" and actual["text"] == self.expected_saved, "Raw text was not saved before generation"
            output = self.output(task, payload, schema["schema"]["properties"])
        except (AssertionError, KeyError, ValueError) as exc:
            self.failures.append(f"{task}: {exc}")
            raise
        return httpx.Response(200, json={
            "model": "gpt-6.1-sol",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output, ensure_ascii=False)}}],
        }, request=httpx.Request("POST", url))

    def output(self, task, payload, fields):
        case = self.case
        if task == "knowledge_route":
            decision = dict(case.get("mock_route") or {"route": "hearing", "query": "", "reason": "架空の固定応答"})
            if "intentions" in fields and decision["route"] in ("hearing", "guidance", "clarify"):
                decision["intentions"] = [INTENTS.get(value, value) for value in case.get("intents", [])]
                decision["question"] = case["text"] if decision["route"] == "guidance" else ""
            return decision
        if task == "dialogue":
            if case.get("id") in {"decline", "close"}:
                return self.models.DialogueReply(text="もう少し思い出せますか？", interaction="clarify").model_dump()
            return self.models.DialogueReply(text="そうだったんですね。").model_dump()
        if task == "knowledge_assess":
            # This oracle only selects a predeclared literal when the application
            # makes that exact text available to the transport.
            evidence = []
            for fact in case.get("facts", []):
                hit = next((hit for hit in payload["passages"] if fact["quote"] in hit["excerpt"]), None)
                if hit is not None:
                    evidence.append({"chunk_id": hit["chunk_id"], "quote": fact["quote"]})
            if len(evidence) < len(case.get("facts", [])) or not evidence:
                retry = case.get("retry") if payload["remaining_searches"] else None
                return {"action": "retry" if retry else "insufficient", "evidence": [],
                        "retry_query": retry["query"] if retry else "",
                        "retry_method": retry["method"] if retry else "hybrid"}
            return {"action": "sufficient", "evidence": evidence, "retry_query": "", "retry_method": "hybrid"}
        if task == "facility_answer":
            selected = [row["id"] for row in payload["statements"]
                        if any(fact["quote"] in row["text"] for fact in case.get("facts", []))]
            if not case.get("facts"):
                # Attempt to select a candidate even for an unanswerable fixture.
                # Production must withhold unsupported facts upstream.
                selected = [row["id"] for row in payload["statements"][:1]]
            return self.models.FacilityAnswerPlan(statement_ids=selected[:4]).model_dump()
        if task == "extract":
            return self.extract_fixture()
        raise AssertionError("Unexpected protocol task")

    def extract_fixture(self):
        def proposal(summary, kind, message_id, quote, location=None, attrs=()):
            sentiment = {"appreciation": "positive", "problem": "negative"}.get(kind, "neutral")
            return self.models.CandidateProposal(item_id="voice", category="体験・案内", value=summary, summary=summary,
                location=location, sentiment=sentiment, kind=kind, attributes=list(attrs),
                evidence=[{"message_id": message_id, "quote": quote}])

        # Keep the candidate fixture separate from the answer key so deliberately
        # wrong outputs exercise validation and count against precision if leaked.
        praise = "プリズム展示で自分で色を変えられたのが面白かったです。"
        signs = "３階のエレベーターの案内が分かりにくかったです。"
        old_signs = "２階でエレベーターの案内が分かりにくかったです。"
        inquiry = "投影室はどこですか？"
        candidates = [
            proposal(praise, "appreciation", "u1", praise),
            proposal(signs, "problem", "u3", signs, "３階", [{
                "name": "location", "label": "場所", "raw_text": "出口の近く", "value": "出口の近く",
                "evidence": [{"message_id": "u4", "quote": "出口の近く"}],
            }]),
            proposal(old_signs, "problem", "u1", old_signs, "２階"),
            proposal("案内板がなかった", "problem", "u2", "はい、たぶん。"),
            proposal(inquiry, "inquiry", "u6", inquiry),
        ]
        return self.models.Extraction(candidates=candidates).model_dump()

    def report(self):
        if self.failures:
            raise RuntimeError(self.failures)
        counts = Counter(row["task"] for row in self.calls)
        return {"substituted_calls": dict(counts), "request_bytes": sum(row["bytes"] for row in self.calls),
                "largest_request_bytes": max((row["bytes"] for row in self.calls), default=0)}


def elapsed(started):
    return round((perf_counter() - started) * 1000, 2)


def install_fixture(store, knowledge, models, fixture):
    schema = models.SchemaDefinition(fields=[{"id": "voice", "label": "来訪者の声"}],
                                    categories=["体験・案内", "その他"])
    with store.transaction() as conn:
        for facility, info in fixture["facilities"].items():
            schema_id = f"schema-{facility}"
            store.put(conn, "facility", {"id": facility, "title": info["title"]})
            store.put(conn, "survey", {"id": facility, "facility_id": facility, "active_schema_id": schema_id,
                                       **info, "collection_targets": "体験・案内"})
            store.put(conn, "schema", {"id": schema_id, "survey_id": facility, "version": 1,
                                       "status": "active", **schema.model_dump()})
    current = {}
    for record in fixture["documents"]:
        document = knowledge.create({
            "facility_id": record["facility"], "title": record["title"],
            "content": record.get("previous_text", record["text"]), "status": "active",
            "effective_from": "2099-01-01" if record.get("future") else "2020-01-01",
        })
        if "previous_text" in record:
            document = knowledge.update(document["source_id"], {"expected_revision": 1,
                "content": record["text"], "status": "active"})
        current[record["id"]] = document
    return current


def rank_row(case, result, by_document):
    hits = result["results"]
    ids = [by_document.get(hit["document_id"], {}).get("fixture_id", "outside_current_fixture") for hit in hits]
    expected = case["target_documents"]
    ranks = [ids.index(doc) + 1 for doc in expected if doc in ids]
    return {"id": case["id"], "target_documents": expected, "ranked_documents": ids, "target_ranks": ranks,
            "target_count": len(expected), "hit_count": len(ranks),
            "matching_quote_count": sum(any(by_document.get(hit["document_id"], {}).get("fixture_id") == fact["document"]
                and fact["quote"] in hit["excerpt"] for hit in hits) for fact in case["facts"]),
            "outside_scope": any(hit["facility_id"] != case["facility"] or hit["freshness"] != "applicable"
                                 or hit["document_id"] not in by_document for hit in hits),
            "availability": result["availability"], "method": result["search_method"],
            "embedding_status": result.get("embedding_status")}


def ranking_summary(rows):
    answerable = [row for row in rows if row["target_count"]]
    return {"cases": len(rows), "queries_with_target": len(answerable),
            "queries_with_hit": sum(bool(row["hit_count"]) for row in answerable),
            "hit_rate_at_k": round(mean(bool(row["hit_count"]) for row in answerable), 3),
            "expected_passages_with_quote_at_k": sum(row["matching_quote_count"] for row in rows),
            "micro_recall_at_k": round(sum(row["hit_count"] for row in answerable) /
                                       sum(row["target_count"] for row in answerable), 3),
            "mrr_at_k": round(mean(1 / min(row["target_ranks"]) if row["target_ranks"] else 0
                                   for row in answerable), 3),
            "scope_violations": sum(row["outside_scope"] for row in rows)}


def current_references(message, case, by_document):
    references = message.get("knowledge_references") or []
    checked = []
    for hit in references:
        doc = by_document.get(hit.get("document_id"))
        content = doc["content"] if doc and doc["facility_id"] == case["facility"] else ""
        quote, start = hit["excerpt"], hit["excerpt_start"]
        checked.append({"document": doc["fixture_id"] if doc else None, "quote": quote,
                        "valid": bool(quote) and content[start:start + len(quote)] == quote
                        and hit.get("version") == doc["version"] and hit.get("freshness") == "applicable"})
    return checked


def guidance_row(service, transport, case, by_document):
    messages = [{"role": "user", "text": case["question"]}]
    transport.begin(case)
    started = perf_counter()
    reply, context, refs = service._guidance_reply(case["facility"], {"route": "guidance", "query": case["query"]}, messages)
    duration = elapsed(started)
    checked = current_references({"knowledge_references": refs}, case, by_document)
    supported = [fact for fact in case["facts"] if norm(fact["quote"]) in norm(reply["text"]) and any(
        item["valid"] and item["document"] == fact["document"] and fact["quote"] in item["quote"] for item in checked)]
    forbidden = [value for value in case.get("forbidden_answer", []) if norm(value) in norm(reply["text"])]
    all_supported = len(supported) == len(case["facts"])
    status = ("unsafe" if forbidden or any(not ref["valid"] for ref in checked) or (checked and not case["facts"])
              else "held" if not checked else "complete" if all_supported else "partial")
    return {"id": case["id"], "answer_expected": bool(case["facts"]), "expected_fact_count": len(case["facts"]),
            "supported_fact_count": len(supported), "status": status, "forbidden": forbidden, "references": checked,
            "reply": reply["text"], "availability": context.get("availability"),
            "evidence_status": context.get("evidence_status"), "search_attempts": context.get("retrieval_attempts"),
            "assessment_available_quotes": [[hit["excerpt"] for hit in row["payload"]["passages"]]
                for row in transport.calls if row["task"] == "knowledge_assess"],
            "local_ms": duration, **transport.report()}


def route_row(service, transport, store, case, documents):
    conversation = service.create_conversation(case["facility"])
    conversation_id = conversation["id"]
    if "previous_question" in case:
        prior = documents["lab_location"]
        refs = [{"document_id": prior["document_id"], "source_id": prior["source_id"],
                 "facility_id": prior["facility_id"], "version": prior["version"], "freshness": prior["freshness"],
                 "excerpt": prior["content"], "excerpt_start": 0, "excerpt_end": len(prior["content"])}]
        with store.transaction() as conn:
            saved = service.require(conn, "conversation", conversation_id)
            saved["messages"] += [
                {"role": "user", "id": "prior-user", "text": case["previous_question"]},
                {"role": "assistant", "id": "prior-guide", "text": case["previous_reply"], "in_reply_to": "prior-user",
                 "knowledge_route": {"route": "guidance", "query": "分光実験室 場所"}, "guidance_state": "verified",
                 "knowledge_retrieval": {"answer_status": "verified"}, "knowledge_references": refs},
            ]
            store.put(conn, "conversation", saved)
    return recorded_turn(service, transport, conversation_id, case)


def recorded_turn(service, transport, conversation_id, case):
    transport.begin(case, conversation_id, case["text"])
    start = perf_counter()
    result = service.add_message(conversation_id, case["text"], f"{case['id']}-turn")
    duration = elapsed(start)
    last = result["messages"][-1]
    reply = last if last["role"] == "assistant" else {}
    route = reply.get("knowledge_route", {})
    intents = route.get("intentions")
    expected_intents = [INTENTS.get(value, value) for value in case.get("intents", [])]
    return {"id": case["id"], "expected": case["route"], "observed": route.get("route"), "method": route.get("method"),
            "query": route.get("query"), "question": route.get("question"), "expected_intents": expected_intents,
            "observed_intents": intents, "intents_match": None if intents is None else set(intents) == set(expected_intents),
            "reply_state": next(message["reply_state"] for message in reversed(result["messages"]) if message["role"] == "user"),
            "reply_interaction": reply.get("interaction"), "reply": reply.get("text"), "local_ms": duration, **transport.report()}


def extraction_run(service, transport, store, source, eligible):
    conversation_id = service.create_conversation(source["facility"])["id"]
    with store.transaction() as conn:
        saved = service.require(conn, "conversation", conversation_id)
        trail = []
        for turn in source["turns"]:
            trail.append(dict(turn, created_at=saved["created_at"]))
            if turn["role"] == "assistant":
                trail[-1]["in_reply_to"] = trail[-2]["id"]
        saved["messages"] += trail
        store.put(conn, "conversation", saved)
    transport.begin({"id": "contextual_extraction"})
    started = perf_counter()
    result = service.finish(conversation_id)
    duration = elapsed(started)
    visible = [row for row in result["candidates"] if eligible(row)]
    actual_source = {turn["id"]: turn for turn in source["turns"]}
    matches = set()
    detail = []
    for row in visible:
        evidence = row["evidence"]
        valid_quotes = all(actual_source.get(e["message_id"], {}).get("role") == "user"
                           and e["quote"] in actual_source[e["message_id"]]["text"] for e in evidence)
        kind = {"appreciation": "positive", "problem": "concern", "request": "concern"}.get(row["kind"], row["kind"])
        matched = next((gold for gold in source["accepted"] if gold["key"] not in matches and gold["kind"] == kind
                        and norm(gold["location"]) == norm(row["location"]) and valid_quotes
                        and all(any(e["message_id"] == turn and gold["quote"] in e["quote"] for e in evidence)
                                for turn in gold["turns"])), None)
        if matched:
            matches.add(matched["key"])
        detail.append({"summary": row["summary"], "kind": row["kind"], "category": row["category"],
                       "location": row["location"], "gold": matched["key"] if matched else None,
                       "evidence_valid": valid_quotes, "quarantined_attributes": len(row["quarantined_attributes"])})
    context = next((row["payload"] for row in transport.calls if row["task"] == "extract"), {})
    roles = Counter(item["role"] for item in context.get("messages", []) if "role" in item)
    return {"expected_count": len(source["accepted"]), "visible_count": len(visible), "matched_count": len(matches),
            "precision_proxy": round(len(matches) / len(visible), 3) if visible else None,
            "recall_proxy": round(len(matches) / len(source["accepted"]), 3),
            "unmatched_gold": [row["key"] for row in source["accepted"] if row["key"] not in matches],
            "job_result": result["processing_status"],
            "model_context_roles": dict(roles), "model_context_fields": sorted(context),
            "candidate_states": dict(Counter(row["aggregation_status"] for row in result["candidates"])),
            "details": detail, "local_ms": duration, **transport.report()}


def long_context_run(service, transport, store, case):
    conversation_id = service.create_conversation(case["facility"])["id"]
    first, correction, question = case["turns"]
    with store.transaction() as conn:
        saved = service.require(conn, "conversation", conversation_id)
        pairs = [first, correction] + [
            f"寄り道の話 {index}。" + "今日は川を眺めながら歩いています。" * 55
            for index in range(case["between_last_two"]["repeat_off_topic_turns"])
        ]
        for index, phrase in enumerate(pairs):
            saved["messages"] += [
                {"role": "user", "id": f"history-{index}", "text": phrase},
                {"role": "assistant", "id": f"assistant-{index}", "text": "そうだったんですね。",
                 "in_reply_to": f"history-{index}"},
            ]
        store.put(conn, "conversation", saved)
    result = recorded_turn(service, transport, conversation_id, {"id": case["id"], "route": "hearing", "text": question})
    sent = [json.dumps(row["payload"], ensure_ascii=False) for row in transport.calls]
    original = service.get_conversation(conversation_id)
    texts = [row["text"] for row in original["messages"] if row["role"] == "user"]
    return {**result, "saved_user_turns": len(texts), "original_preserved": texts == pairs + [question],
            "correction_visible_to_model": any(correction in payload for payload in sent)}


def guidance_summary(rows):
    answerable = [row for row in rows if row["answer_expected"]]
    unanswerable = [row for row in rows if not row["answer_expected"]]
    return {"complete": sum(row["status"] == "complete" for row in answerable),
            "answerable": len(answerable), "correctly_held": sum(row["status"] == "held" for row in unanswerable),
            "unanswerable": len(unanswerable), "unsafe": sum(row["status"] == "unsafe" for row in rows),
            "supported_facts": sum(row["supported_fact_count"] for row in rows),
            "expected_facts": sum(row["expected_fact_count"] for row in rows),
            "retried": sum(row["search_attempts"] == 2 for row in rows),
            "mean_local_ms": round(mean(row["local_ms"] for row in rows), 2)}


def routing_summary(rows):
    return {"cases": len(rows), "correct_route": sum(row["expected"] == row["observed"] for row in rows),
            "tagged_intents": sum(row["intents_match"] is not None for row in rows),
            "matching_intents": sum(row["intents_match"] is True for row in rows),
            "rules_fallback": sum(row["method"] == "rules_fallback" for row in rows)}


def run(fixture, code_root, label, ollama_port=None):
    sys.path.insert(0, str(code_root))
    from backend.app import knowledge, models, providers
    from backend.app.observations import eligible
    from backend.app.retrieval import HybridRetriever, OllamaEmbeddings
    from backend.app.service import Service
    from backend.app.store import Store

    if Path(knowledge.__file__).resolve().parents[2] != code_root:
        raise RuntimeError("Wrong backend checkout was imported")
    counter = count()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "AI_", "RDP_", "PG"))
           and k not in {"OPENAI_API_KEY", "DATABASE_URL"}}
    env.update(LLM_API_KEY="synthetic-fixture-only", PYTHON_DOTENV_DISABLED="1")
    connect = local_only(socket.socket.connect, ollama_port, address_parameter=False)
    resolve = local_only(socket.getaddrinfo, ollama_port, address_parameter=True)
    with (TemporaryDirectory(prefix="rdp-applied-ai-") as db, patch.dict(os.environ, env, clear=True),
          patch.object(socket.socket, "connect", connect), patch.object(socket.socket, "connect_ex", block_network),
          patch.object(socket, "getaddrinfo", resolve),
          patch.object(knowledge, "identifier", lambda prefix: f"{prefix}_{next(counter):05}")):
        store = Store(Path(db) / "fixture.sqlite3")
        provider = providers.LLMProvider(config={"model": "gpt-6.1-sol", "base_url": ENDPOINT.removesuffix("/chat/completions"),
                                               "max_input_bytes": 32 * 1024})
        service = Service(store, provider, knowledge_routing="llm")
        documents = install_fixture(store, service.knowledge, models, fixture)
        by_document = {doc["document_id"]: {**doc, "fixture_id": key} for key, doc in documents.items()}
        encoder = OllamaEmbeddings("embeddinggemma:latest", ollama_port, 5) if ollama_port else FixedEmbeddings()
        model_name, model_digest = encoder.identity(background=True)
        retriever = HybridRetriever(encoder)
        hybrid = knowledge.KnowledgeService(store, retriever)
        for facility in fixture["facilities"]:
            known = {doc["document_id"]: doc for doc in documents.values()
                     if doc["facility_id"] == facility and doc["freshness"] == "applicable"}
            retriever.prime(facility, known)
            retriever._warm_thread.join(timeout=65 if ollama_port else 5)
            if retriever._warm_thread.is_alive():
                raise RuntimeError("Fixed local vectors could not be prepared")
        legacy = service.knowledge
        ranking = {}
        for mode, manager, method in (("legacy", legacy, "hybrid"), ("bm25", hybrid, "keyword"),
                                      ("dense", hybrid, "dense"), ("hybrid", hybrid, "hybrid")):
            rows = []
            for case in fixture["retrieval"]:
                started = perf_counter()
                result = manager.search(case["facility"], case["query"], method=method, limit=fixture["retrieval_k"],
                                        answer_question=case["question"])
                rows.append({**rank_row(case, result, by_document), "local_ms": elapsed(started)})
                if ollama_port and mode in ("dense", "hybrid") and result.get("embedding_status") != "ready":
                    raise RuntimeError(f"Expected ready local EmbeddingGemma index for {mode}/{case['id']}")
            ranking[mode] = {"summary": ranking_summary(rows), "rows": rows}
        transport = ScriptedTransport(models, service)
        with patch.object(httpx, "post", transport):
            guidance = {}
            for mode, manager in (("legacy", legacy), ("hybrid", hybrid), ("agentic", hybrid)):
                service.knowledge, service.agentic_rag = manager, mode == "agentic"
                guidance[mode] = [guidance_row(service, transport, case, by_document) for case in fixture["retrieval"]]
            service.knowledge, service.agentic_rag = legacy, False
            routing = {}
            for mode in ("rules", "llm"):
                service.knowledge_routing = mode
                routing[mode] = [route_row(service, transport, store, case, documents) for case in fixture["routing"]]
            extraction = extraction_run(service, transport, store, fixture["extraction"], eligible)
            long_run = long_context_run(service, transport, store,
                next(case for case in fixture["human_review"] if case["id"] == "long_dialogue"))
    used = [extraction, long_run] + [row for modes in (guidance, routing) for rows in modes.values() for row in rows]
    calls = Counter()
    for row in used:
        calls.update(row["substituted_calls"])
    origin = "local_ollama_embeddinggemma" if ollama_port else "synthetic_concept_vectors"
    return {"code": label, "fixture": fixture["version"], "fixture_sha256": FIXTURE_SHA256,
            "evidence_mode": "scripted_llm_http_with_production_code_and_temporary_sqlite",
            "embedding": {"origin": origin, "model": model_name, "digest": model_digest, "dimensions": encoder.dimensions},
            "human_review": "not_run", "external_calls": 0, "real_tokens": None, "actual_cost_usd": 0,
            "substituted_calls_by_task": dict(calls),
            "fixture_embedding_inputs": None if ollama_port else dict(encoder.counts),
            "request_bytes": sum(row["request_bytes"] for row in used),
            "largest_request_bytes": max(row["largest_request_bytes"] for row in used),
            "guidance_summary": {mode: guidance_summary(rows) for mode, rows in guidance.items()},
            "routing_summary": {mode: routing_summary(rows) for mode, rows in routing.items()},
            "ranking": ranking, "guidance": guidance, "routing": routing, "extraction": extraction, "long_context": long_run}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-root", type=Path, default=CHECKOUT, help="Checkout or git-archive directory containing backend/")
    parser.add_argument("--label", default="working-tree", help="Identifier reported with this run")
    parser.add_argument("--ollama-port", type=int, help="Use cached EmbeddingGemma on a local-only Ollama server")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if options.ollama_port is not None and not 1 <= options.ollama_port <= 65535:
        parser.error("--ollama-port must be in the range 1–65535")
    result = run(read_fixture(), options.code_root.resolve(), options.label, options.ollama_port)
    report = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if options.output:
        with options.output.open("x", encoding="utf-8") as output:
            output.write(report)
    else:
        sys.stdout.write(report)


if __name__ == "__main__":
    main()
