"""Run the selected model roles through the visitor API and staff workflow."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing, ExitStack
import hashlib
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import socket
from unittest.mock import patch

from evaluation.orchestration import FIXTURES, MODELS, PROFILES, ROOT, Trial, fixture
from evaluation.stage3_live import ENDPOINT, ORIGIN, isolated_db, require
from evaluation.stage4_fixture import save_session, seed


STYLES = {"A": "current", "B": "simple", "C": "context", "D": "character"}
ROLES = ("dialogue", "guidance", "knowledge_assess", "extract", "semantic_group")
DEFAULT_FIXTURE = {"style": "C", "search": "hybrid", "topics": "embedding",
                   "roles": {role: ["sol", "low"] for role in ROLES}}


def selection_config(value):
    require(set(value) == {"style", "search", "topics", "roles"} and value["style"] in STYLES
            and value["search"] in {"hybrid", "agentic"} and value["topics"] in {"embedding", "llm"},
            "Unknown integration condition.")
    roles = value["roles"]
    require(set(roles) == set(ROLES) and all(tuple(condition) in PROFILES for condition in roles.values()),
            "Select an approved model and effort for every integration role.")
    return roles["dialogue"], {role: {"model": MODELS[model], "reasoning_effort": effort}
                               for role, (model, effort) in roles.items()}


def ok(response):
    require(response.is_success, f"Isolated RDP returned HTTP {response.status_code}.")
    return response.json()


def run_sessions(trial, dsn, provider, dialogue, guidance, dry_run, *, password, switch_search=False):
    from fastapi.testclient import TestClient
    from backend.app.pg_store import PostgresStore
    from backend.app.semantic_topics import SemanticTopics
    from backend.app.service import Service

    with patch.dict(os.environ, {"RDP_DATABASE_URL": dsn}):
        from backend.app.main import create_app

    worker_store = PostgresStore(dsn)
    try:
        survey_id = seed(worker_store, guidance, password)
        worker = Service(worker_store, provider, external_worker=True)
        semantic_topics = SemanticTopics.from_environment(worker_store, provider)
        require(semantic_topics is not None, "The semantic topic worker is not configured.")
        if not dry_run:
            probe = semantic_topics.encoder.embed(["実機評価用の検索準備"], background=True)
            require(len(probe[0]) == semantic_topics.encoder.dimensions, "The local vector model is not ready.")
        app = create_app(database_url=dsn, ai_mode="llm", provider=provider, generation_enabled=True, public_origin="")
        with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49152), headers={"Origin": ORIGIN}) as staff:
            require(app.state.job_worker is None, "Extraction must run on the isolated worker connection.")
            first_search = app.state.service.knowledge.search(survey_id, "休憩所はどこですか？")
            if first_search.get("embedding_status") == "warming" and (thread := app.state.service.knowledge.retriever._warm_thread):
                thread.join(60)
            login = ok(staff.post("/api/auth/login", json={"username": "stage4-review-admin", "password": password}))
            staff.headers["X-RDP-CSRF"] = login["csrf_token"]
            sessions = []
            for index, scenario in enumerate(dialogue["conversations"]):
                if switch_search:
                    mode = "hybrid" if index == 0 else "agentic"
                    path = "/api/staff/visitor-guide"
                    guide = ok(staff.get(path))
                    profile = {key: value for key, value in guide["profile"].items() if key != "version"}
                    updated = ok(staff.put(path, json={"expected_revision": guide["revision"], "profile": profile,
                        "presentation": guide["presentation"], "knowledge_search": mode}))
                    require(updated["knowledge_search"] == mode, "The facility search setting was not saved.")
                with closing(TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49155 + index),
                            headers={"Origin": ORIGIN, "X-RDP-Visitor": "1"})) as visitor:
                    visitor.portal = staff.portal
                    session = ok(visitor.post("/api/visitor/conversations", json={"survey_id": survey_id, "consent_accepted": True}))
                    cid = session["id"]
                    endpoint = f"/api/visitor/conversations/{cid}"
                    recorded = {"scenario": scenario["id"], "opening": session["messages"], "turns": []}
                    if switch_search:
                        recorded["search_mode"] = mode
                    sent, interaction = [], None
                    for n, turn in enumerate(scenario["turns"]):
                        alternative = next((item for item in turn.get("alternatives", [])
                                            if item["when_interaction"] == interaction), None)
                        utterance = alternative["text"] if alternative else turn["text"]
                        sent.append(utterance)

                        def send():
                            result = ok(visitor.post(endpoint + "/messages", json={"text": utterance,
                                                                                   "client_message_id": f"trial-{n}"}))
                            originals = [row["text"] for row in result["messages"] if row["role"] == "user"]
                            require(originals == sent, "The original visitor sequence changed.")
                            reply = result["messages"][-1]
                            return {"text": utterance, "branch": alternative and alternative["when_interaction"],
                                    "reply": reply if reply["role"] == "assistant" else None,
                                    "reply_state": result["messages"][-2 if reply["role"] == "assistant" else -1].get("reply_state")}

                        turn_result = trial.run(["integration", scenario["id"], n + 1], send)
                        recorded["turns"].append(turn_result)
                        interaction = (turn_result.get("reply") or {}).get("interaction")

                    closed = ok(visitor.post(endpoint + "/close", json={}))
                    require(closed["processing_status"] == "queued", "The conversation was not queued for the external worker.")
                    details = ok(staff.get(f"/api/conversations/{cid}"))
                    job_id = details["processing_job_id"]
                    require(job_id in worker.pending_job_ids(), "The external worker could not see the queued job.")

                    def extract():
                        job = worker.run_job(job_id)
                        return {"worker_state": job["state"], "attempts": job["attempts"]}

                    recorded["extraction"] = trial.run(["integration", scenario["id"], "extract"], extract)
                    details = ok(staff.get(f"/api/conversations/{cid}"))
                    rows = ok(staff.get("/api/candidates", params={"survey_id": survey_id}))
                    candidates = [row for row in rows if row["conversation_id"] == cid]
                    sources = {row["id"]: row["text"] for row in details["messages"] if row["role"] == "user"}
                    citations = [quote for row in candidates for quote in row["evidence"]]
                    recorded.update(processing_status=details["processing_status"], candidates=candidates,
                                    citations={"total": len(citations), "matched_to_visitor": sum(
                                        item["quote"] in sources.get(item["message_id"], "") for item in citations)})
                    sessions.append(recorded)

            rows = ok(staff.get("/api/candidates", params={"survey_id": survey_id}))
            for index in range(len(rows) + 2):
                result = trial.run(["integration", "semantic_topics", index + 1],
                                   lambda: {"vectors_updated": semantic_topics.step()})
                if not result.get("vectors_updated"):
                    break
            themes = ok(staff.get("/api/themes", params={"survey_id": survey_id, "origin": provider.origin}))
            return {"sessions": sessions, "themes": themes, "staff_candidate_count": len(rows),
                    "states": dict(Counter(row.get("aggregation_status", "unknown") for row in rows))}
    finally:
        worker_store.close()


def mocked_reply(url, **kwargs):
    """Exercise wire contracts with fiction and explicitly labeled fixed outputs."""
    import httpx
    from backend.app.models import CandidateProposal, DialogueReply, DialogueTurnPlan, Extraction, KnowledgeAssessment
    from backend.app.natural_guidance import NaturalFacilityAnswer
    from backend.app.semantic_topic_decision import SemanticTopicDecision

    require(url == ENDPOINT, "Unexpected mock destination.")
    body = kwargs["json"]
    name = body["response_format"]["json_schema"]["name"]
    data = json.loads(body["messages"][-1]["content"])
    if name == "regional_dialogue_turn":
        text = data["messages"][-1]["text"]
        if any(target in text for target in ("休憩所", "星見ラウンジ", "そこ")) and "？" in text:
            result = DialogueTurnPlan(route="guidance", query=text, question=text, intentions=["question"], reason="架空の案内", reply=None)
        else:
            result = DialogueTurnPlan(route="hearing", query="", question="", intentions=["experience"], reason="固定応答",
                                      reply=DialogueReply(text="その展示のどのあたりが心に残りましたか？", interaction="clarify"))
    elif name == "regional_facility_natural_answer":
        statement = data["statements"][0]
        quote = statement["text"]
        result = NaturalFacilityAnswer(statement_ids=[statement["id"]], claims=[{"statement_id": statement["id"],
                                                                                  "quote": quote, "text": quote}])
    elif name == "regional_extract":
        row = next(row for row in data["messages"] if row["role"] == "user" and any(
            phrase in row["text"] for phrase in ("座れる場所", "腰を下ろせる椅子")))
        quote = row["text"].split("。", 1)[0] + "。"
        result = Extraction(candidates=[CandidateProposal(item_id=data["schema"]["fields"][0]["id"], category="休憩設備",
                            evidence=[{"message_id": row["id"], "quote": quote}], summary=quote, value=quote, kind="request")])
    elif name == "regional_knowledge_assess":
        result = KnowledgeAssessment(action="insufficient", evidence=[], retry_method="keyword", retry_query="")
    else:
        require(name == "regional_semantic_group", "Unexpected mock task.")
        result = SemanticTopicDecision(target_id=None, relation="uncertain", label="")
    return httpx.Response(200, json={"model": body["model"], "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        "choices": [{"finish_reason": "stop", "message": {"content": result.model_dump_json()}}]},
        request=httpx.Request("POST", ENDPOINT))


def mocked_embedding(self, method, path, timeout, payload=None):
    if path == "/api/tags":
        return {"models": [{"name": self.model, "digest": "a" * 64}]}
    require(path == "/api/embed", "Unexpected mock embedding path.")
    return {"embeddings": [[1.0] + [0.0] * (self.dimensions - 1) for _ in payload["input"]]}


def serve_staff_review(dsn, listener, session, survey_id, password):
    """Expose only the completed isolated run while its schema is alive."""
    from fastapi.responses import JSONResponse
    import uvicorn
    from backend.app.main import create_app

    for name in tuple(os.environ):
        if name.startswith(("AI_", "LLM_")) or name == "OPENAI_API_KEY":
            del os.environ[name]
    os.environ.update(RDP_JOB_WORKER="disabled", RDP_KNOWLEDGE_SEARCH="legacy")
    app = create_app(database_url=dsn, ai_mode="llm", generation_enabled=False,
                     public_origin="", runtime_mode="archive")

    @app.middleware("http")
    async def review_only(request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path not in (
            "/api/auth/login", "/api/auth/logout",
        ):
            return JSONResponse(status_code=403, content={"detail": "検証結果の参照専用です。"})
        return await call_next(request)

    host, port = listener.getsockname()
    save_session(session, f"http://{host}:{port}", survey_id, password)
    print(f"Staff review: http://{host}:{port}/admin/results?survey_id={survey_id}", flush=True)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, proxy_headers=False, access_log=False, log_level="warning"))
    server.run(sockets=[listener])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--embedding-port", type=int, default=11518)
    parser.add_argument("--review-port", type=int, help="Private loopback port for reviewing completed staff results")
    parser.add_argument("--review-session", type=Path, help="New ignored session file paired with --review-port")
    parser.add_argument("--switch-search", action="store_true", help="Set Hybrid and Agentic before the two sessions")
    parser.add_argument("--focused-guidance", action="store_true", help="Repeat only the two paired facility question paths")
    args = parser.parse_args()
    folder = args.folder.resolve()
    require(folder.is_relative_to(ROOT / ".local") and args.embedding_port == 11518, "Use a private local integration folder and encoder.")
    require(args.dry_run or args.selection is not None and args.approval is not None and os.environ.get("OPENAI_API_KEY"),
            "A selected profile, a recorded approval, and an official API key are required.")
    require(all(path is None or path.resolve().is_relative_to(ROOT / ".local") for path in (args.approval, args.selection)),
            "Use private selection and approval files.")
    require((args.review_port is None) == (args.review_session is None), "Supply both review flags or neither.")
    review_session = args.review_session.resolve() if args.review_session is not None else None
    if review_session is not None:
        require(1024 <= args.review_port <= 65535 and args.review_port not in {8065, 8066, 8067},
                "Use a private loopback review port.")
        require(review_session.is_relative_to(ROOT / ".local") and not review_session.exists()
                and (review_session.parent == folder or review_session.parent.is_dir()), "Use a new private session file.")
        require(review_session.parent != folder or review_session.name == "review-session.json",
                "Use review-session.json inside the integration output folder.")
    selection = json.loads(args.selection.read_text(encoding="utf-8")) if args.selection else DEFAULT_FIXTURE
    (model, effort), roles = selection_config(selection)
    require(not args.switch_search or selection["search"] in {"hybrid", "agentic"}, "Configure modern search before testing the switch.")
    for name in tuple(os.environ):
        if name.startswith(("AI_", "LLM_", "RDP_ACCESS_")) or name.upper() in {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "RDP_GUIDE_ASSET_DIR"}:
            del os.environ[name]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", RDP_JOB_WORKER="external", AI_KNOWLEDGE_ROUTING="integrated",
                      RDP_KNOWLEDGE_SEARCH=selection["search"], RDP_GUIDANCE_ANSWER="natural", RDP_EMBEDDING_MODEL="embeddinggemma:latest",
                      RDP_EMBEDDING_PORT=str(args.embedding_port), RDP_EMBEDDING_QUERY_TIMEOUT_SECONDS="5",
                      RDP_SEMANTIC_TOPICS="true", RDP_SEMANTIC_TOPIC_JUDGE=selection["topics"], RDP_DIALOGUE_STYLE=STYLES[selection["style"]])
    folder.mkdir()
    with ExitStack() as scope:
        if review_session is not None:
            review_listener = scope.enter_context(socket.socket())
            review_listener.bind(("127.0.0.1", args.review_port))
        if args.dry_run:
            from backend.app.retrieval import OllamaEmbeddings
            from backend.app.usage import RequestAllowance

            class OfflineTrial(Trial):
                def __init__(self):
                    self.folder, self.current, self.calls = folder, None, []
                    self.allowance = RequestAllowance(folder / "mock-usage.sqlite3", 100, 10)

            trial = OfflineTrial()
            scope.enter_context(patch.dict(os.environ, {"OPENAI_API_KEY": "mock-transport-only"}))
            scope.enter_context(patch("httpx.post", side_effect=mocked_reply))
            scope.enter_context(patch.object(OllamaEmbeddings, "_request", mocked_embedding))
        else:
            trial = Trial(folder, json.loads(args.approval.read_text(encoding="utf-8")))
        provider = trial.provider(model, effort, roles=roles)
        names = ("conversation_orchestration.json", "orchestration_guidance.json")
        plan = {"mode": "mock" if args.dry_run else "live", "profile": selection,
                "focused_guidance": args.focused_guidance, "switch_search": args.switch_search,
                "fixtures": {name: hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() for name in names}}
        (folder / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        dsn = scope.enter_context(isolated_db(os.environ["RDP_TEST_DATABASE_URL"]))
        dialogue, guidance = (fixture(name) for name in names)
        if args.focused_guidance:
            dialogue["conversations"] = [{**scenario, "turns": scenario["turns"][3:5]}
                                         for scenario in dialogue["conversations"]]
        password = token_urlsafe(24)
        result = run_sessions(trial, dsn, provider, dialogue, guidance, args.dry_run, password=password,
                              switch_search=args.switch_search)
        result.update(mode=plan["mode"], requests=len(trial.calls))
        (folder / "integration.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: result[key] for key in ("mode", "requests", "staff_candidate_count")}), flush=True)
        if review_session is not None:
            serve_staff_review(dsn, review_listener, review_session, guidance["facility"], password)


if __name__ == "__main__":
    main()
