"""Run one authorized synthetic rehearsal on a new, loopback PostgreSQL test schema."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

from evaluation.stage3_live import ENDPOINT, MAX_INPUT, MODEL, ledger_totals, require
from evaluation.stage4_fixture import ROOT, read_case, save_session, seed


CAPS = {"dialogue": 1536, "extract": 4096}
FINAL_CAPS = {**CAPS, "knowledge_assess": 1024}
FINAL_CASE = Path(__file__).with_name("cases") / "release_product.json"
FINAL_MODEL = "gpt-6.2-sol"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def trial_case(state):
    if not state.get("final"):
        return read_case()
    case = load(FINAL_CASE)
    if state.get("focus"):
        return {**case, "conversations": [case["focused_checks"]], "retrieval": ["agentic"]}
    return case


def save(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def append(path, value):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")


def read_calls(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def dsn(schema=None):
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    params = conninfo_to_dict(os.environ["RDP_TEST_DATABASE_URL"])
    require(params.get("host") == "127.0.0.1" and params.get("dbname", "").endswith("_test")
            and not any(params.get(key) for key in ("hostaddr", "options", "service")), "Use an explicit loopback test database.")
    return make_conninfo(**params, **({"options": "-c search_path=" + schema} if schema else {}))


def provider(folder, state, store):
    from backend.app.grounded_guidance import _ALIAS_STATEMENT
    from backend.app.knowledge import _normal
    from backend.app.model_policy import reservation_estimate
    from backend.app.providers import LLMProvider, ProviderError
    from backend.app.usage import RequestAllowance

    final = state.get("final", False)
    case = trial_case(state)
    model, caps = (FINAL_MODEL, FINAL_CAPS) if final else (MODEL, CAPS)
    allowance = RequestAllowance(state["ledger"], state["request_limit"], state["budget_usd"], require_existing=True)
    call_path, lock_path = folder / "calls.jsonl", folder / "permit.lock"
    sources = {row["title"]: row["content"] for row in case["documents"]}

    def gate(context):
        # One API turn or extraction at a time across both subprocesses.
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise ProviderError("Another trial request is checking its allowance.") from None
        try:
            task, body = context["task"], context["request"]
            require(task in caps and body["model"] == model and body.get("store") is False
                    and body.get("reasoning_effort") == "low" and context["endpoint"] == ENDPOINT
                    and body["max_completion_tokens"] == caps[task], "Unexpected model request settings.")
            payload = json.loads(body["messages"][-1]["content"])
            require(not (set(payload) - {"survey", "schema", "messages", "history", "text", "character_profile",
                "turn_context", "question", "statements", "context", "reply_context", "withdrawn_visitor_message_ids",
                "intentions", "visitor_text", "query", "method", "embedding_status", "remaining_searches", "passages"}),
                "Unexpected request fields.")
            input_size, _, reservation = reservation_estimate(body, ENDPOINT)
            require(input_size <= MAX_INPUT + 1024, "Unapproved input length.")
            permit = load(folder / "permit.json")
            assess_allowed = (final and task == "knowledge_assess" and permit["task"] == "dialogue"
                              and case["retrieval"][permit["session"]] == "agentic")
            require(permit["task"] == task or assess_allowed, "This pipeline phase has no permit.")
            turns = case["conversations"][permit["session"]][:permit["turn"] + 1]
            previous = read_calls(call_path)
            executions = {row["call_id"]: row for row in allowance.executions(150)}
            require(len(previous) < state["request_limit"] - state["start_count"]
                    and all(executions.get(row["call_id"], {}).get("state") == "succeeded" for row in previous),
                    "A previous call was incomplete or the authorized count is exhausted.")
            used = [row for row in previous if row["session"] == permit["session"]
                    and row["turn"] == permit["turn"] and row["task"] == task]
            require(len(used) < (1 if task == "extract" else 2), "No repeated execution is authorized.")
            require(not payload.get("survey") or (payload["survey"]["title"] == case["title"]
                    and payload["survey"]["purpose"] == case["purpose"]), "Unexpected survey.")
            for entry in payload.get("messages", []) + payload.get("history", []):
                if entry["role"] == "user":
                    require(entry["text"] in turns, "Unknown visitor text.")
            for key in ("text", "visitor_text"):
                if key in payload:
                    require(payload[key] in turns, "Unknown visitor message.")
            if "question" in payload:
                require(payload["question"] and payload["question"] in turns[-1], "Unknown question span.")
            for row in payload.get("statements", []):
                require(row.get("title") in sources and row.get("text")
                        and row["text"] in sources[row["title"]], "Unknown source statement.")
            if "statements" in payload and "context" in payload:
                alias_context = payload["context"]
                require(set(alias_context) == {"alias_statement", "resolved_question"}, "Unexpected alias context.")
                statement = alias_context["alias_statement"]
                require(set(statement) == {"title", "text"} and statement["title"] in sources
                        and statement["text"] in sources[statement["title"]], "Unknown alias statement.")
                alias = _ALIAS_STATEMENT.fullmatch(_normal(statement["text"]))
                require(alias is not None and alias["alias"] in _normal(payload["question"])
                        and alias_context["resolved_question"] == _normal(payload["question"]).replace(alias["alias"], alias["subject"]),
                        "Unexpected resolved question.")
            for row in payload.get("passages", []):
                require(row.get("title") in sources and row.get("excerpt")
                        and row["excerpt"] in sources[row["title"]], "Unknown source passage.")
            with store.connection() as conn:
                convo = store.get(conn, "conversation", permit["conversation"])
            originals = [row for row in convo["messages"] if row["role"] == "user"]
            require(convo["survey_id"] == case["facility"] and [row["text"] for row in originals] == turns,
                    "The recorded conversation does not match the approved source.")
            if task == "extract":
                require(convo["status"] == "closed", "Extraction can only follow a closed conversation.")
            else:
                require(originals[-1]["reply_state"] == "running", "The original text was not saved first.")
            append(call_path, {**permit, "task": task, "call_id": context["call_id"], "reservation_usd": reservation,
                               "input_bound": input_size, "prompt_version": context["settings"]["prompt_version"]})
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError) as error:
            append(folder / "denials.jsonl", {"task": context.get("task"), "reason": str(error)})
            raise ProviderError("The trial scope check rejected this request.") from None
        finally:
            os.close(descriptor)
            lock_path.unlink()

    def record_candidate(event):
        if event["event"] != "completed" or event["task"] not in {"dialogue", "knowledge_assess"}:
            return
        # Only this synthetic runner opts in. Production does not record rejected drafts.
        append(folder / "synthetic-candidates.jsonl", {key: event[key] for key in ("call_id", "task", "result")})

    result = LLMProvider(config={"model": model, "base_url": ENDPOINT.removesuffix("/chat/completions"),
                         "reasoning_effort": "low", "max_input_bytes": MAX_INPUT,
                         "roles": {task: {"max_output_tokens": size} for task, size in caps.items()}},
                         before_request=gate, recorder=record_candidate if final else None)
    result.allowance = allowance
    return result


def configure(state, folder, role):
    for key in tuple(os.environ):
        if key.startswith(("AI_", "LLM_", "RDP_ACCESS_")) or key.upper() in {
            "RDP_DATABASE_URL", "RDP_GUIDE_ASSET_DIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        }:
            del os.environ[key]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", AI_MODE="llm", AI_GENERATION_ENABLED="false",
                      AI_ENRICHMENT_ENABLED="false", AI_KNOWLEDGE_ROUTING="integrated",
                      RDP_JOB_WORKER="external",
                      RDP_KNOWLEDGE_SEARCH="agentic" if role == "agentic" or state.get("focus") else "hybrid",
                      RDP_GUIDANCE_ANSWER="natural",
                      RDP_PUBLIC_ORIGIN="", RDP_EMBEDDING_PORT=str(state["embedding_port"]),
                      RDP_EMBEDDING_MODEL="embeddinggemma:latest", RDP_EMBEDDING_QUERY_TIMEOUT_SECONDS="5",
                      RDP_SEMANTIC_TOPICS="true", RDP_DATABASE_URL=dsn(state["schema"]),
                      DATABASE_PATH=str(folder / "unused.sqlite3"))


def child(role, folder, state):
    configure(state, folder, role)
    from backend.app.pg_store import PostgresStore

    store = PostgresStore(os.environ["RDP_DATABASE_URL"])
    try:
        selected = provider(folder, state, store)
        if role == "worker":
            from backend.app.jobs import JobWorker
            from backend.app.service import Service
            JobWorker(Service(store, selected, generation_enabled=True, external_worker=True)).run()
        else:
            import uvicorn
            from backend.app.main import create_app
            app = create_app(database_url=os.environ["RDP_DATABASE_URL"], ai_mode="llm", provider=selected,
                             generation_enabled=role != "review", public_origin="")
            port = state["port"] + (role == "agentic")
            uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, log_level="info")
    finally:
        store.close()


def perform(folder, state, password):
    import httpx
    from backend.app.usage import RequestAllowance

    case = trial_case(state)
    url = f"http://127.0.0.1:{state['port']}"
    allowance = RequestAllowance(state["ledger"], state["request_limit"], state["budget_usd"], require_existing=True)
    steps = {"model": FINAL_MODEL if state.get("final") else MODEL, "case": case, "sessions": [], "status": "running"}
    result_path = folder / "result.json"

    def call_status():
        actual = {entry["call_id"]: entry for entry in allowance.executions(150)}
        return [{**row, "execution": actual.get(row["call_id"])} for row in read_calls(folder / "calls.jsonl")]

    def update():
        steps["calls"] = call_status()
        save(result_path, steps)

    def check_calls():
        require(not (folder / "denials.jsonl").exists(), "Trial stopped at a scope check.")
        require(all(row["execution"] and row["execution"]["state"] == "succeeded" for row in call_status()),
                "An external result failed validation or completion. Stop.")

    def ok(response):
        require(response.is_success, f"RDP returned HTTP {response.status_code}.")
        return response.json()

    def ready(base_url):
        deadline = time.monotonic() + 60
        with httpx.Client(base_url=base_url, timeout=3, trust_env=False) as probe:
            while time.monotonic() < deadline:
                try:
                    if probe.get("/api/health").is_success:
                        return
                except httpx.TransportError:
                    pass
                time.sleep(.25)
        raise RuntimeError("Isolated API health check failed.")

    ready(url)
    if state.get("final") and not state.get("focus"):
        ready(f"http://127.0.0.1:{state['port'] + 1}")
    with httpx.Client(base_url=url, headers={"Origin": url}, timeout=120, trust_env=False) as staff:
        ok(staff.post("/api/auth/login", json={"username": "stage4-review-admin", "password": password}))
        try:
            for n, turns in enumerate(case["conversations"]):
                retrieval = case.get("retrieval", ["hybrid"] * len(case["conversations"]))[n]
                origin = f"http://127.0.0.1:{state['port'] + 1}" if retrieval == "agentic" and not state.get("focus") else url
                with httpx.Client(base_url=origin, headers={"Origin": origin, "X-RDP-Visitor": "1"}, timeout=105, trust_env=False) as visitor:
                    conversation = ok(visitor.post("/api/visitor/conversations", json={"survey_id": case["facility"]}))
                    cid = conversation["id"]
                    path = "/api/visitor/conversations/" + cid
                    current = {"id": cid, "retrieval": retrieval, "opening": conversation["messages"], "turns": []}
                    steps["sessions"].append(current)
                    for i, utterance in enumerate(turns):
                        save(folder / "permit.json", {"task": "dialogue", "session": n, "turn": i, "conversation": cid})
                        started = time.perf_counter()
                        conversation = ok(visitor.post(path + "/messages", json={"text": utterance,
                                               "client_message_id": f"trial-{n}-{i}"}))
                        reply = conversation["messages"][-1]
                        current["turns"].append({"utterance": utterance, "reply": reply, "index": i,
                                                 "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)})
                        update()
                        require(reply["role"] == "assistant", "The visitor turn has no assistant reply.")
                        check_calls()
                    if state.get("focus"):
                        continue
                    started = time.perf_counter()
                    save(folder / "permit.json", {"task": "extract", "session": n, "turn": len(turns)-1, "conversation": cid})
                    ok(visitor.post(path + "/close", json={}))
                    for _ in range(220):
                        closed = ok(staff.get("/api/conversations/" + cid))
                        current["processing_status"] = closed["processing_status"]
                        if closed["processing_status"] in {"organized", "failed"}:
                            break
                        time.sleep(.4)
                    current["extraction_ms"] = round((time.perf_counter() - started) * 1000, 1)
                    current["candidates"] = [row for row in ok(staff.get("/api/candidates", params={"survey_id": case["facility"]}))
                                             if row["conversation_id"] == cid]
                    update()
                    require(current["processing_status"] == "organized", "The independent Worker did not complete extraction.")
                    check_calls()
            if state.get("final") and not state.get("focus"):
                from backend.app.observations import eligible
                from backend.app.pg_store import PostgresStore
                from backend.app.semantic_topics import INDEX_VERSION

                store = PostgresStore(dsn(state["schema"]))
                try:
                    deadline = time.monotonic() + 115
                    while True:
                        with store.connection() as conn:
                            steps["semantic_embeddings"] = conn.execute(
                                "SELECT count(*) AS count FROM observation_topic_vectors WHERE index_version = %s AND embedding IS NOT NULL",
                                (INDEX_VERSION,),
                            ).fetchone()["count"]
                        steps["themes"] = ok(staff.get("/api/themes", params={"survey_id": case["facility"]}))
                        update()
                        if steps["semantic_embeddings"] >= sum(
                            eligible(row) for session in steps["sessions"] for row in session["candidates"]
                        ) or time.monotonic() >= deadline:
                            break
                        time.sleep(2)
                finally:
                    store.close()
            steps["status"] = "completed"
        except Exception as error:
            steps["status"], steps["failure"] = "stopped", str(error)
            raise
        finally:
            save(folder / "permit.json", {"task": "disabled"})
            update()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("run", "api", "agentic", "worker", "review"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    require(folder.is_relative_to(ROOT / ".local"), "This trial requires a private local output directory.")
    if args.role != "run":
        child(args.role, folder, load(folder / "run.json"))
        return
    require(args.approval is not None and os.environ.get("OPENAI_API_KEY"), "Approval and official API key required.")
    state = load(args.approval)
    final = state.get("final", False)
    request_cap, budget_cap = (22, 1.70) if final else (16, 1.08)
    count, amount = ledger_totals(Path(state["ledger"]))
    require(count == state["start_count"] and abs(amount - state["start_usd"]) < .000001
            and 0 < state["request_limit"] - count <= request_cap and 0 < state["budget_usd"] - amount <= budget_cap + .000001,
            "Approved ledger baseline changed or approval limits are invalid.")
    final_port = 18106 if state.get("focus") else 18096
    require((state["port"], state["embedding_port"]) == ((final_port, 11518) if final else (18092, 11515)),
            "Unexpected local trial ports.")
    state["schema"] = "rdp_ai_followup_" + uuid4().hex
    folder.mkdir()
    save(folder / "run.json", state)
    save(folder / "permit.json", {"task": "disabled"})
    import psycopg
    from psycopg import sql
    with psycopg.connect(dsn(), autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(state["schema"])))
    from backend.app.pg_store import PostgresStore

    password = token_urlsafe(24)
    store = PostgresStore(dsn(state["schema"]))
    try:
        survey = seed(store, trial_case(state), password)
    finally:
        store.close()
    save_session(folder / "session.json", f"http://127.0.0.1:{state['port']}", survey, password)
    children = []
    try:
        roles = ("api",) if state.get("focus") else ("api", "agentic", "worker") if final else ("api", "worker")
        for role in roles:
            with (folder / (role + ".log")).open("x", encoding="utf-8") as stream:
                children.append(subprocess.Popen([sys.executable, "-B", "-u", "-m", "evaluation.stage4_live_trial", role,
                                                  "--folder", str(folder)], cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT))
        perform(folder, state, password)
    finally:
        for process in children:
            process.terminate()
            process.wait(timeout=20)
    print("The isolated first-pass trial is recorded.")


if __name__ == "__main__":
    main()
