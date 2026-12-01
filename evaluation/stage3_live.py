"""One approved comparison on synthetic data, with a real provider and isolated PostgreSQL."""
from __future__ import annotations

import argparse
from base64 import b64decode
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
FACILITY = "aonami-stage3"
TITLE = "【架空】青波科学館の見学体験"
PURPOSE = "模型展示の体験と館内で迷った箇所を把握する。"
TURNS = (
    "星座模型を自分で動かせたのが面白かったです。展示室の出口の案内は少し見づらかったです。私は一人で来ました。休憩所はどこですか？",
    "ひとりですが、そこは何時まで使えて、料金もかかりますか？",
    "どこで迷ったかは答えたくありません。今日はこれで失礼します。",
)
DOCUMENTS = {
    "休憩所の場所": "休憩所は東入口にあります。ただし、団体での利用には事前予約が必要です。",
    "休憩所の利用時間": "休憩所の利用時間は9時から16時30分です。",
    "休憩所の利用料金": "休憩所の利用料金は無料です。",
}
MODEL = "gpt-6.1-sol"
ENDPOINT = "https://api.openai.com/v1/chat/completions"
ORIGIN = "http://127.0.0.1:8000"
MAX_INPUT = 18 * 1024
OUTPUTS = {"dialogue": 1536, "knowledge_route": 1536, "extract": 4096}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def ledger_totals(path):
    require(path.is_file(), "Existing shared allowance required.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT count(*), coalesce(sum(reserved_usd),0) FROM requests").fetchone()


@contextmanager
def isolated_db(dsn):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    params = conninfo_to_dict(dsn)
    require(params.get("host") == "127.0.0.1" and params.get("dbname", "").endswith("_test")
            and not params.get("service") and not params.get("hostaddr") and not params.get("options"),
            "Use an explicit loopback test database ending in _test.")
    schema = f"rdp_ai_live_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            yield make_conninfo(dsn, options=f"-c search_path={schema}")
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def request_gate(allowance, calls, estimate, trial):
    def check(context):
        task = context["task"]
        body = context["request"]
        require(task in OUTPUTS and len(calls) < 7, "Approved call type or count exceeded.")
        executed = {line["call_id"]: line["state"] for line in allowance.executions(20)} if calls else {}
        require(all(executed.get(call["id"]) == "succeeded" for call in calls), "Stop after any uncertain or failed attempt.")
        require(context["endpoint"] == ENDPOINT and body["model"] == MODEL and body["store"] is False
                and body.get("reasoning_effort") == "low" and body["max_completion_tokens"] == OUTPUTS[task],
                "Unexpected endpoint, retention or model settings.")
        input_bound, _, reserved = estimate(body, ENDPOINT)
        require(input_bound <= MAX_INPUT + 1024 and reserved > 0, "Unexpected request size.")
        payload = json.loads(body["messages"][-1]["content"])
        require(not (set(payload) - {"survey", "schema", "messages", "history", "text", "character_profile",
                                     "turn_context", "question", "statements", "context", "reply_context",
                                     "withdrawn_visitor_message_ids", "intentions", "visitor_text"}), "Unexpected payload fields.")
        if "survey" in payload:
            require(payload["survey"]["title"] == TITLE and payload["survey"]["purpose"] == PURPOSE, "Unexpected survey.")
        for row in payload.get("messages", []) + payload.get("history", []):
            if row["role"] == "user":
                require(row["text"] in TURNS, "Unexpected visitor content.")
        for field in ("text", "visitor_text"):
            if field in payload:
                require(payload[field] in TURNS, "Unexpected routing input.")
        if "question" in payload:
            require(payload["question"] and any(payload["question"] in turn for turn in TURNS), "Unexpected question span.")
        for row in payload.get("statements", []):
            require(row.get("title") in DOCUMENTS and row.get("text") in DOCUMENTS[row["title"]], "Unexpected source material.")
        if task == "extract":
            require(not any(call["task"] == "extract" for call in calls), "Only one extraction request is approved per version.")
        with trial["store"].connection() as conn:
            conversation = trial["store"].get(conn, "conversation", trial["conversation_id"])
        saved = [row for row in conversation["messages"] if row["role"] == "user"]
        if task == "extract":
            require(tuple(row["text"] for row in saved) == TURNS, "Extraction source differs from the saved visitor transcript.")
        else:
            require(saved[-1]["text"] == trial["current_text"] and saved[-1]["reply_state"] == "running",
                    "Reply attempted before original visitor text was durably saved.")
        calls.append({"id": context["call_id"], "task": task, "reserved_usd": reserved})
    return check


def execute(args, dsn):
    from fastapi.testclient import TestClient
    from backend.app.jobs import JobWorker
    from backend.app.main import create_app
    from backend.app.model_policy import reservation_estimate
    from backend.app.models import SchemaDefinition
    from backend.app.pg_store import PostgresStore
    from backend.app.providers import LLMProvider
    from backend.app.staff_accounts import StaffAccounts, StaffCreate
    from backend.app.usage import RequestAllowance

    calls, trial = [], {}
    allowance = RequestAllowance(args.ledger, args.request_limit, args.budget_usd, require_existing=True)
    provider = LLMProvider(config={"model": MODEL, "base_url": ENDPOINT.removesuffix("/chat/completions"),
        "reasoning_effort": "low", "max_input_bytes": MAX_INPUT,
        "roles": {task: {"max_output_tokens": cap} for task, cap in OUTPUTS.items()}},
        before_request=request_gate(allowance, calls, reservation_estimate, trial))
    provider.allowance = allowance
    app = create_app(database_url=dsn, ai_mode="llm", provider=provider, generation_enabled=True)
    password = token_urlsafe(24)
    store = PostgresStore(dsn)
    try:
        StaffAccounts(store).bootstrap(FACILITY, TITLE, StaffCreate(username="stage3-admin", password=password,
                                            display_name="架空職員", role="admin"))
        schema = SchemaDefinition(fields=[{"id": "voice", "label": "来訪者の声"}], categories=["展示", "案内", "その他"])
        stamp = datetime.now(timezone.utc).isoformat()
        survey = {"id": FACILITY, "title": TITLE, "purpose": PURPOSE, "facility_id": FACILITY, "created_at": stamp,
                  "collection_targets": "展示の好評、案内の改善点、施設への問い合わせ", "active_schema_id": None}
        with store.transaction() as conn:
            store.put(conn, "survey", survey)
            store.put(conn, "schema", {"id": "stage3-schema", "survey_id": FACILITY, "version": 1,
                      "status": "active", "created_at": stamp, **schema.model_dump()})
            store.put(conn, "survey", {**survey, "active_schema_id": "stage3-schema"})
    finally:
        store.close()

    def ok(response):
        require(response.is_success, f"RDP request failed: HTTP {response.status_code}")
        return response.json()

    with (TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49152)) as staff,
          closing(TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49153))) as visitor):
        # One ASGI event loop, separate cookie jars and request identities.
        visitor.portal = staff.portal
        visitor.headers.update({"Origin": ORIGIN, "X-RDP-Visitor": "1"})
        login = ok(staff.post("/api/auth/login", json={"username": "stage3-admin", "password": password}))
        staff.headers["X-RDP-CSRF"] = login["csrf_token"]
        service = app.state.service
        for title, text in DOCUMENTS.items():
            ok(staff.post("/api/knowledge", json={"facility_id": FACILITY, "status": "active",
                   "title": title, "content": text, "effective_from": "2020-01-01", "source_type": "manual"}))
        if service.knowledge.retriever and (thread := service.knowledge.retriever._warm_thread):
            thread.join(65)
        conversation = ok(visitor.post("/api/visitor/conversations", json={"survey_id": FACILITY}))
        visit_path = "/api/visitor/conversations/" + conversation["id"]
        trial.update(store=service.store, conversation_id=conversation["id"])
        def synthesize(text):
            response = visitor.post("/api/speech/synthesize", json={"speaker_id": 3, "text": text})
            data = response.json() if response.is_success else {}
            audio = b64decode(data.get("audio_base64", ""), validate=True)
            return audio, {"status": response.status_code, "bytes": len(audio), "wav": audio.startswith(b"RIFF"),
                           "vowel_segments": len(data.get("timing", {}).get("segments", []))}

        stt = None
        if args.voicevox_port and os.environ.get("STT_MODEL_PATH"):
            audio, _ = synthesize(TURNS[0])
            if audio:
                started = perf_counter()
                response = visitor.post("/api/speech/transcribe", headers={"Content-Type": "audio/wav"}, content=audio)
                data = response.json() if response.is_success else {}
                transcript = data.get("text")
                stt = {"status": response.status_code, "transcript": transcript,
                       "confirmed_edit": bool(transcript and transcript != TURNS[0]), "input": "synthetic_voicevox_wav",
                       "elapsed_s": round(perf_counter() - started, 3)}
        steps = []
        for index, text in enumerate(TURNS):
            trial["current_text"] = text
            started = perf_counter()
            result = ok(visitor.post(visit_path + "/messages", json={"text": text, "client_message_id": f"stage3-{index}"}))
            require(result["messages"][-1]["role"] == "assistant", "Saved turn has no reply. Stop before further model calls.")
            steps.append({"utterance": text, "assistant": result["messages"][-1], "elapsed_s": round(perf_counter() - started, 3)})

        worker = JobWorker(service)
        worker.start()
        try:
            started = perf_counter()
            ok(visitor.post(visit_path + "/close", json={}))
            worker.wake.set()
            for _ in range(120):
                result = ok(staff.get("/api/conversations/" + conversation["id"]))
                if result["processing_status"] in {"organized", "failed"}:
                    break
                sleep(0.5)
            candidates = ok(staff.get("/api/candidates", params={"survey_id": FACILITY}))
            extraction_elapsed = round(perf_counter() - started, 3)
        finally:
            worker.stop(timeout=60)
        review = None
        if concern := next((item for item in candidates if item.get("kind") == "problem" and item.get("evidence")), None):
            revised = ok(staff.patch(f"/api/candidates/{concern['id']}", json={"status": "confirmed",
                "expected_revision": concern["revision"], "note": "検証用。原文と案内の見づらさを照合。"}))
            issue = ok(staff.post("/api/improvement-issues", json={"title": "出口案内の見え方を確認",
                "candidate_ids": [concern["id"]]}))
            review = {"revision": revised["revision"], "references_preserved": revised["evidence"] == concern["evidence"],
                      "issue_status": issue["status"], "staff_scope": login["account"]["role"]}
        tts = None
        if args.voicevox_port:
            _, tts = synthesize(steps[0]["assistant"]["text"][:600])
        return {"variant": args.variant, "model": MODEL, "turns": steps, "processing_status": result["processing_status"],
                "extraction_elapsed_s": extraction_elapsed, "candidates": candidates, "calls": calls,
                "usage": [row for row in allowance.executions(20) if row["call_id"] in {call["id"] for call in calls}],
                "staff_review": review, "speech_recognition": stt, "speech_synthesis": tts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=("baseline", "candidate"))
    parser.add_argument("--code-root", type=Path, default=ROOT)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--confirmed-start-count", required=True, type=int)
    parser.add_argument("--request-limit", required=True, type=int)
    parser.add_argument("--budget-usd", required=True, type=float)
    parser.add_argument("--embedding-port", required=True, type=int)
    parser.add_argument("--voicevox-port", type=int)
    args = parser.parse_args()
    args.ledger = args.ledger.resolve()
    count, spent = ledger_totals(args.ledger)
    require(count == args.confirmed_start_count and count < args.request_limit <= count + 14
            and 0 < args.budget_usd - spent <= 0.95000001, "Approval or ledger snapshot no longer matches.")
    require(os.environ.get("OPENAI_API_KEY") and os.environ.get("RDP_TEST_DATABASE_URL"), "Set the official key and test DSN first.")
    for name in tuple(os.environ):
        if name.startswith(("LLM_", "AI_")) or name in ("RDP_DATABASE_URL", "RDP_EMBEDDING_MODEL"):
            del os.environ[name]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", AI_MODE="demo", RDP_JOB_WORKER="external",
                      AI_ENRICHMENT_ENABLED="false", RDP_KNOWLEDGE_SEARCH="hybrid",
                      RDP_EMBEDDING_PORT=str(args.embedding_port), RDP_EMBEDDING_QUERY_TIMEOUT_SECONDS="5",
                      AI_KNOWLEDGE_ROUTING="llm" if args.variant == "baseline" else "integrated",
                      RDP_GUIDANCE_ANSWER="sealed" if args.variant == "baseline" else "natural")
    if args.voicevox_port:
        os.environ["VOICEVOX_BASE_URL"] = f"http://127.0.0.1:{args.voicevox_port}"
    sys.path.insert(0, str(args.code_root.resolve()))
    # Prevent module import for the default ASGI app from using a day-to-day database.
    with TemporaryDirectory(prefix="rdp-stage3-module-") as temporary:
        with isolated_db(os.environ["RDP_TEST_DATABASE_URL"]) as dsn:
            os.environ.update(DATABASE_PATH=str(Path(temporary) / "unused.sqlite3"), RDP_DATABASE_URL=dsn)
            with args.output.open("x", encoding="utf-8") as output:
                result = execute(args, dsn)
                output.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f"Saved the isolated {args.variant} comparison.")


if __name__ == "__main__":
    main()
