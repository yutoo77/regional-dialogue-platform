"""Run one authorized, synthetic dialogue → extraction → summary against OpenAI."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import sqlite3
import sys
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.knowledge import route_knowledge
from backend.app.main import create_app
from backend.app.model_policy import reservation_estimate
from backend.app.pg_store import PostgresStore
from backend.app.providers import LLMProvider, ProviderError
from backend.app.staff_accounts import StaffAccounts, StaffCreate
from backend.app.usage import RequestAllowance

ORIGIN = "http://127.0.0.1:8000"
FACILITY = "nov16-live"
TITLE = "【架空】星浜展示館の来訪体験"
PURPOSE = "架空の展示館での見学体験と、出口案内の改善点を把握する。"
UTTERANCE = "夜の展示室は光がやさしくて作品をゆっくり見られました。出口の手前で床の案内が途切れて、エレベーターを見つけるまで二度引き返しました。"
TASKS = ("dialogue", "extract", "summary")
MODEL = "gpt-6.1-sol"
ENDPOINT = "https://api.openai.com/v1/chat/completions"
MAX_INPUT_BYTES = 16 * 1024
MAX_OUTPUT = {"dialogue": 1200, "extract": 4096, "summary": 4096}
BEFORE_LIMIT = 12
AFTER_LIMIT = 15
BUDGET = 1.0


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read_ledger(ledger):
    require(ledger.is_file(), "The original allowance database is required.")
    with sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True) as db:
        return db.execute("SELECT count(*), coalesce(sum(reserved_usd), 0) FROM requests").fetchone()


def preflight(ledger, completed=0):
    count, used = read_ledger(ledger)
    maximum = (len(TASKS) * (MAX_INPUT_BYTES + 1024) * 2.50 + sum(MAX_OUTPUT.values()) * 10) / 1_000_000
    remaining = TASKS[completed:]
    remaining_maximum = (len(remaining) * (MAX_INPUT_BYTES + 1024) * 2.50
                         + sum(MAX_OUTPUT[task] for task in remaining) * 10) / 1_000_000
    require(count == BEFORE_LIMIT + completed and used + remaining_maximum <= BUDGET, "The original shared allowance has changed.")
    require(bool(os.getenv("OPENAI_API_KEY")), "The official OpenAI key is not configured.")
    require(route_knowledge(UTTERANCE)["route"] == "hearing", "The rehearsal would not take the dialogue path.")
    return {"existing_requests": count, "existing_reserved_usd": round(used, 8), "additional_upper_bound_usd": maximum}


def request_gate(survey_id, sent, completed=0):
    lock = Lock()

    def check(context):
        body = context["request"]
        task = context["task"]
        try:
            payload = json.loads(body["messages"][-1]["content"])
            if task == "summary":
                require(payload["scope"]["survey_id"] == survey_id, "Summary outside the isolated survey.")
                evidence = [item["quote"] for voice in payload["observations"] for item in voice["evidence"]]
                require(bool(evidence) and all(quote and quote in UTTERANCE for quote in evidence), "Unapproved summary evidence.")
                require("character_profile" not in payload, "Character profile entered the summary.")
            else:
                require(payload["survey"]["title"] == TITLE and payload["survey"]["purpose"] == PURPOSE, "Unapproved survey.")
                require([item["text"] for item in payload["messages"] if item["role"] == "user"] == [UTTERANCE], "Unapproved visitor text.")
                if task == "dialogue":
                    require(payload.get("character_profile", {}).get("id") == "shizuku", "Missing Shizuku profile.")
                else:
                    require(all(item["role"] == "user" for item in payload["messages"]) and "character_profile" not in payload,
                            "Unexpected extraction input.")
            require(context["endpoint"] == ENDPOINT and body["model"] == MODEL and body["store"] is False, "Unexpected API settings.")
            require(body["reasoning_effort"] == "low" and body["max_completion_tokens"] == MAX_OUTPUT[task], "Unexpected model limits.")
            input_bound, _, cost = reservation_estimate(body, context["endpoint"])
            require(input_bound <= MAX_INPUT_BYTES + 1024, "Unexpected input length.")
            with lock:
                index = len(sent) + completed
                require(index < len(TASKS) and task == TASKS[index], "Unexpected phase or repeated request.")
                sent.append({"task": task, "call_id": context["call_id"], "estimated_usd": round(cost, 8)})
        except (KeyError, TypeError, ValueError, RuntimeError):
            raise ProviderError("承認した架空データ・工程・利用枠に一致しないため送信していません。") from None

    return check


def client(app):
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49152))


def login(browser, credentials):
    result = browser.post("/api/auth/login", json=credentials)
    require(result.status_code == 200, f"Staff login failed ({result.status_code}).")
    browser.headers["X-RDP-CSRF"] = result.json()["csrf_token"]


def seed(dsn, credentials):
    store = PostgresStore(dsn)
    try:
        with store.connection() as conn:
            require(not store.all(conn, "survey") and not store.all(conn, "facility"), "Use the empty live rehearsal database.")
        accounts = StaffAccounts(store)
        accounts.bootstrap(FACILITY, "架空・星浜展示館",
                           StaffCreate(**credentials["admin"], display_name="検証用管理者", role="admin"))
    finally:
        store.close()
    # Survey setup is explicitly local and does not spend a fourth request.
    with client(create_app(database_url=dsn, ai_mode="demo", generation_enabled=True)) as staff:
        login(staff, credentials["admin"])
        for role in ("editor", "viewer"):
            member = staff.post("/api/staff/accounts", json={**credentials[role], "display_name": "検証用" + role, "role": role})
            require(member.status_code == 201, f"Local account setup failed ({member.status_code}).")
        project = staff.post("/api/projects/start", json={"title": TITLE, "purpose": PURPOSE})
        require(project.status_code == 201, f"Local survey setup failed ({project.status_code}).")
        return project.json()["id"]


def workflow(dsn, credentials, survey_id, provider, evidence, resume=None):
    app = create_app(database_url=dsn, ai_mode="llm", provider=provider, generation_enabled=True)
    completed = resume is not None
    with client(app) as staff, closing(client(app)) as visitor:
        login(staff, credentials["admin"] if completed else credentials["viewer"])
        if completed:
            conversation_id = resume["conversation_id"]
            path = "/api/conversations/" + conversation_id
            saved = staff.get(path)
            require(saved.status_code == 200, "The original conversation is unavailable.")
            conversation = saved.json()
            require(conversation["survey_id"] == survey_id and conversation["status"] == "active", "The original dialogue is not open.")
            messages = [{"role": item["role"], "text": item["text"]} for item in conversation["messages"]]
            require(messages == resume["messages"], "The saved dialogue changed since the initial verification.")
            evidence.update(conversation_id=conversation_id, messages=messages, close_route="staff_authenticated_recovery")
            response = staff.post(path + "/close", json={})
        else:
            visitor.headers.update({"X-RDP-Visitor": "1", "Origin": ORIGIN})
            response = visitor.post("/api/visitor/conversations", json={"survey_id": survey_id})
            require(response.status_code == 201, f"Visitor creation failed ({response.status_code}).")
            conversation = response.json()
            evidence["conversation_id"] = conversation["id"]
            path = "/api/visitor/conversations/" + conversation["id"]
            response = visitor.post(path + "/messages", json={"text": UTTERANCE, "client_message_id": "nov16-first"})
            require(response.status_code == 200, f"Dialogue request failed ({response.status_code}).")
            messages = response.json()["messages"]
            evidence["messages"] = [{"role": item["role"], "text": item["text"]} for item in messages]
            require([item["text"] for item in messages if item["role"] == "user"] == [UTTERANCE], "Saved original differs from the submitted text.")
            require(len([item for item in messages if item["role"] == "assistant"]) == 2, "The original was saved but no model reply arrived.")
            evidence["close_route"] = "visitor"
            response = visitor.post(path + "/close", json={})
        require(response.status_code == 202, f"Extraction could not be queued ({response.status_code}).")
        if completed:
            login(staff, credentials["viewer"])
        deadline = monotonic() + 155
        while monotonic() < deadline:
            response = staff.get("/api/jobs", params={"survey_id": survey_id})
            require(response.status_code == 200, f"Job status failed ({response.status_code}).")
            jobs = {item["task"]: item["state"] for item in response.json()}
            evidence["jobs"] = jobs
            if "failed" in jobs.values() or "summary" in jobs and not {"queued", "running"}.intersection(jobs.values()):
                break
            sleep(1)
        response = staff.get("/api/results", params={"survey_id": survey_id, "origin": "llm"})
        require(response.status_code == 200, f"Staff results failed ({response.status_code}).")
        results = response.json()
        evidence["result"] = {key: results[key] for key in ("counts", "overview", "topics", "insight")}
        require(evidence["jobs"].get("extraction") == "succeeded", "Extraction did not complete.")
        require(evidence["jobs"].get("summary") == "succeeded", "Summary did not complete.")
        require(results["counts"]["included"] > 0, "No eligible extracted voice appeared.")
        require(results["insight"]["state"] == "current" and results["insight"]["origin"] == "llm", "No current LLM synthesis appeared.")
        evidence["staff_ai_overview_available"] = bool(results["insight"].get("overview_claim_id"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--credentials", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--execute-authorized", action="store_true", help="Consumes at most the three separately authorized requests.")
    parser.add_argument("--resume-after-dialogue", type=Path, help="Continue the same saved synthetic dialogue through the staff close route; never resend dialogue.")
    args = parser.parse_args()
    ledger_path = args.ledger.resolve()
    resume = json.loads(args.resume_after_dialogue.read_text(encoding="utf-8")) if args.resume_after_dialogue else None
    completed = int(resume is not None)
    info = preflight(ledger_path, completed)
    if resume:
        require(resume.get("state") == "incomplete" and resume.get("input") == UTTERANCE,
                "Resume requires the original interrupted rehearsal.")
        outcome = resume.get("outcomes", [])
        require(len(outcome) == 1 and outcome[0].get("task") == "dialogue" and outcome[0].get("state") == "succeeded",
                "Resume requires one successful dialogue and no downstream requests.")
        with sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True) as db:
            last = db.execute("SELECT call_id, task, state FROM executions ORDER BY created_at DESC LIMIT 1").fetchone()
        require(last == (outcome[0]["call_id"], "dialogue", "succeeded"), "The recorded execution does not match the original ledger.")
    if not args.execute_authorized:
        print(json.dumps(info, ensure_ascii=False))
        return 0
    require(args.output and args.credentials, "Set the isolated credentials file and a new evidence path.")
    require(not args.output.exists(), "Use a new evidence file. Do not rerun the approved phases.")
    dsn = os.environ["RDP_DATABASE_URL"]
    connection = conninfo_to_dict(dsn)
    require(connection.get("host") in ("127.0.0.1", "::1") and connection.get("dbname", "").endswith("_live")
            and not (connection.keys() & {"hostaddr", "service", "options"}), "Use the designated empty loopback rehearsal DB.")
    require(not os.getenv("RDP_PUBLIC_ORIGIN"), "Live verification is loopback-only.")
    require(not any(os.getenv(name) for name in ("LLM_API_KEY", *(f"LLM_{task.upper()}_API_KEY" for task in TASKS))),
            "This rehearsal uses OPENAI_API_KEY only.")
    credentials = json.loads(args.credentials.read_text(encoding="utf-8-sig"))
    evidence = {"scenario": "fictional", "model": MODEL, "input": UTTERANCE, "before": info}
    sent = []
    allowance = RequestAllowance(ledger_path, AFTER_LIMIT, BUDGET)
    try:
        evidence["survey_id"] = resume["survey_id"] if resume else seed(dsn, credentials)
        roles = {task: {"base_url": "https://api.openai.com/v1", "model": MODEL, "provider": "openai_compatible",
                        "reasoning_effort": "low", "response_format": "json_schema", "timeout_seconds": 75,
                        "max_input_bytes": MAX_INPUT_BYTES, "max_output_tokens": limit}
                 for task, limit in MAX_OUTPUT.items()}
        provider = LLMProvider(config={"base_url": "https://api.openai.com/v1", "model": MODEL, "roles": roles},
                               before_request=request_gate(evidence["survey_id"], sent, completed))
        provider.allowance = allowance
        os.environ["AI_ENRICHMENT_ENABLED"] = "true"
        workflow(dsn, credentials, evidence["survey_id"], provider, evidence, resume)
        evidence["state"] = "succeeded"
    except RuntimeError as error:
        evidence["state"] = "incomplete"
        evidence["reason"] = str(error) if type(error) is RuntimeError else type(error).__name__
    finally:
        ids = {item["call_id"] for item in sent}
        evidence["ledger"] = allowance.summary()
        evidence["attempts"] = sent
        evidence["outcomes"] = [item for item in reversed(allowance.executions(50)) if item["call_id"] in ids]
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(evidence, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key: evidence.get(key) for key in ("state", "reason", "jobs", "staff_ai_overview_available", "ledger")}, ensure_ascii=False))
    return 0 if evidence["state"] == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
