"""Verify two fictional facilities through the app, with reviewed, bounded paid stages."""
from __future__ import annotations

import argparse
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from threading import Lock
from time import monotonic, sleep

from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.knowledge import route_knowledge
from backend.app.main import create_app
from backend.app.model_policy import MODEL_POLICIES, reservation_estimate
from backend.app.pg_store import PostgresStore
from backend.app.providers import LLMProvider, ProviderError
from backend.app.staff_accounts import StaffAccounts, StaffCreate
from backend.app.usage import RequestAllowance

ORIGIN = "http://127.0.0.1:8000"
BASE = "https://api.openai.com/v1"
ENDPOINT = BASE + "/chat/completions"
MODEL = "gpt-6.1-sol"
INPUT_BYTES = 32 * 1024
OUTPUT = {"schema": 4096, "dialogue": 1200, "extract": 4096, "summary": 4096}
TIMEOUT = 100
BEFORE = 15
EXTRA_REQUESTS = 20
EXTRA_USD = 3.0
STAGES = {"schema": 2, "dialogue": 12, "summary": 2}
SCHEMA_FIELDS = ("fields", "categories", "opening_prompt", "follow_up_policy")


def production_guide(identity, name, description, personality, style, background, memory, opening):
    return {"id": identity, "display_name": name, "character_description": description,
            "personality": personality, "speech_style": style, "fictional_backstory": background,
            "fictional_memories": [memory], "opening_text": opening}


FACILITIES = {
    "mihara-park": {
        "survey": {"title": "【架空】みはらし公園の来訪体験",
                   "purpose": "架空のみはらし公園で、景色や環境の評価と不便な点を把握し、園内の案内・維持管理・設備の改善に役立てる。",
                   "collection_targets": "景色・環境、案内と順路、清掃、休憩設備、安全や不便さ。そのほかの自由な感想。",
                   "reference_material": ""},
        "profile": production_guide("shizuku", "しずくちゃん", "架空の公園の聞き役。",
                     ["穏やか", "親しみやすい", "聞き上手"],
                     "やわらかい丁寧語。短く受け止め、有益な聞き返しだけ一つ。",
                     "物語の中では海辺の小さな案内所で、訪れた人の話を聞くのが日課。",
                     "風の通る窓辺で貝殻を並べた思い出があります。",
                     "こんにちは、しずくです。公園で気づいたことを、よければ聞かせてください。"),
        "presentation": {"voice_mode": "voicevox", "speaker_id": 2, "background": "coastal", "vrm_mode": "guide"},
        "source": "車いすで使える休憩所は東入口すぐの青い屋根の場所です。",
        "turns": (
            ("風が通る広場で気持ちよく座れました。一方、分かれ道でどちらに進むか分からず少し戻りました。",
             "さっき分かれ道と言いましたが、入口を出てすぐの小道でした。ほかの場所は覚えていません。"),
            ("見晴らしのよい所で空を眺められました。園路の曲がり角では進む方向が判断しにくかったです。",
             "車いすで使える休憩所はどこですか？"),
        ),
        "guidance": (1, 1),
    },
    "hoshihama-hall": {
        "survey": {"title": "【架空】星浜展示館の来訪体験",
                   "purpose": "架空の星浜展示館での鑑賞や体験の良かった点と不便な点を把握し、展示の伝え方と見学環境の改善に役立てる。",
                   "collection_targets": "展示や鑑賞体験、解説の分かりやすさ、順路や移動、混雑や設備、スタッフの案内。そのほかの自由な感想。",
                   "reference_material": ""},
        "profile": production_guide("tsumugi", "つむぎ", "架空の星浜展示館で、来訪者の発見を聞く案内係。",
                     ["穏やかな好奇心", "観察好き", "率直"],
                     "すっきりした丁寧語で、感嘆符を重ねない。短い受け止めのあと、聞くとしても一つだけ。",
                     "物語の中では紙の星座模型を作るのが好きな案内係。",
                     "紙の星座模型を窓辺につるし、影の形を見比べたことがあります。",
                     "星浜展示館のつむぎです。今日の展示で心に残ったことがあれば、聞かせてください。"),
        "presentation": {"voice_mode": "browser", "background": "neutral", "vrm_mode": "guide"},
        "source": "車いすで使える休憩所は展示館二階の銀色の扉の前にあります。",
        "turns": (
            ("展示の仕掛けを何度も試せて面白かったです。光の解説カードは言葉が難しくて、途中で読むのをやめました。",
             "解説カードではなく、壁の長い説明パネルのほうでした。年齢については答えたくありません。"),
            ("展示のミニ実験で手を動かせて楽しかったです。壁の説明は用語が難しく、何を見ればよいか迷いました。",
             "つむぎさんは、案内役になる前の架空の思い出を何か覚えていますか？"),
        ),
    },
}


@dataclass(frozen=True)
class Rehearsal:
    facilities: dict
    baseline_count: int
    request_cap: int
    usd_cap: float
    omitted_dialogues: int = 0
    baseline_usd: float | None = None

    @property
    def stages(self):
        return {**STAGES, "dialogue": STAGES["dialogue"] - self.omitted_dialogues}


ORIGINAL = Rehearsal(FACILITIES, BEFORE, EXTRA_REQUESTS, EXTRA_USD)
AUDIT_FACILITIES = deepcopy(FACILITIES)
AUDIT_FACILITIES["mihara-park"]["turns"] = (
    ("分かれ道の案内板が数本あったと思いますが、どちらに進むか迷いました。",
     "さっき分かれ道と言いましたが、入口を出てすぐの小道でした。本数は覚えていません。"),
    ("車いすで使える休憩所はどこですか？",
     "休憩所の椅子が座りやすくて良かったです。"),
)
AUDIT_FACILITIES["mihara-park"]["guidance"] = (1, 0)
AUDIT_FACILITIES["hoshihama-hall"]["turns"] = (
    ("星座模型を自分で動かせたのが面白かったです。でも、2階のエレベーターの場所が分からなくて少し迷いました",
     "エレベーターの案内が見つからなかったのは、2階の展示室の出口付近です。"),
    ("年齢については答えたくありません。壁の説明パネルは言葉が難しかったです。",
     "屋上展望デッキは何時まで利用できますか？"),
)
AUDIT_FACILITIES["hoshihama-hall"]["no_source"] = (1, 1)
INTEGRATED_AUDIT = Rehearsal(AUDIT_FACILITIES, 32, 15, 1.68, omitted_dialogues=1, baseline_usd=1.8785575)
AUDIT_DATABASES = frozenset({"rdp_multi_20261118_audit_dry", "rdp_multi_20261118_audit_live"})


class VerificationError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def write_new(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def read_ledger(path):
    require(path.is_file(), "The existing approved usage ledger is required.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return {row["call_id"]: dict(row) for row in conn.execute("SELECT * FROM requests ORDER BY call_id")}


def stats(rows):
    return {"requests": len(rows), "reserved_usd": round(sum(row["reserved_usd"] for row in rows.values()), 8)}


def check_baseline(rows, rehearsal):
    baseline = stats(rows)
    require(baseline["requests"] == rehearsal.baseline_count
            and (rehearsal.baseline_usd is None or baseline["reserved_usd"] == rehearsal.baseline_usd),
            "The usage ledger no longer matches the initial reservation baseline.")
    return baseline


def plan(rehearsal=ORIGINAL):
    tasks = ["schema"] * 2 + ["dialogue"] * (8 - rehearsal.omitted_dialogues) + ["extract"] * 4 + ["summary"] * 2
    policy = MODEL_POLICIES[MODEL]
    full_input = (INPUT_BYTES + 1024) * policy["input_usd_per_million"]
    bound = (len(tasks) * full_input + sum(OUTPUT[task] for task in tasks) * policy["output_usd_per_million"]) / 1_000_000
    worst = bound + (rehearsal.request_cap - len(tasks)) * (
        full_input + max(OUTPUT.values()) * policy["output_usd_per_million"]) / 1_000_000
    require(worst <= rehearsal.usd_cap and len(tasks) == sum(rehearsal.stages.values()), "Unexpected plan or reservation bound.")
    for fixture in rehearsal.facilities.values():
        for index, turns in enumerate(fixture["turns"]):
            for turn, text in enumerate(turns):
                expected = "guidance" if (index, turn) in (fixture.get("guidance"), fixture.get("no_source")) else "hearing"
                require(route_knowledge(text, turns[0] if turn else None)["route"] == expected, "A fixture routes unexpectedly.")
    return {"model": MODEL, "reasoning": "low", "endpoint": ENDPOINT, "input_bytes": INPUT_BYTES, "output_limits": OUTPUT,
            "stage_requests": rehearsal.stages, "planned_requests": len(tasks), "planned_reserved_usd_upper": round(bound, 8),
            "approved_count_reserved_usd_upper": round(worst, 8), "extra_cap": rehearsal.usd_cap,
            "task_counts": {task: tasks.count(task) for task in OUTPUT},
            **({"twenty_requests_reserved_usd_upper": round(worst, 8)} if rehearsal is ORIGINAL else {})}



def approval_digest(rehearsal):
    return digest({"plan": plan(rehearsal), "facilities": rehearsal.facilities,
                   "baseline": [rehearsal.baseline_count, rehearsal.baseline_usd],
                   "timeout_seconds": TIMEOUT})


def dsn_config():
    dsn = os.getenv("RDP_DATABASE_URL", "")
    try:
        details = conninfo_to_dict(dsn)
    except Exception:
        raise VerificationError("Invalid dedicated PostgreSQL DSN.") from None
    host, dbname = details.get("host"), details.get("dbname", "")
    require(host in ("127.0.0.1", "localhost") and details.get("hostaddr", host) in (host, "127.0.0.1")
            and re.fullmatch(r"rdp_multi_[a-z0-9_]+", dbname),
            "An explicitly named rdp_multi_* loopback PostgreSQL database is required.")
    os.environ.pop("RDP_PUBLIC_ORIGIN", None)
    return dsn, dbname


def client(app):
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49152))


def checked(response, status, label):
    require(response.status_code == status, f"{label}: HTTP {response.status_code} (expected {status}).")
    return response.json()


def login(app, credentials):
    browser = client(app)
    result = checked(browser.post("/api/auth/login", json=credentials), 200, "Staff login")
    browser.headers["X-RDP-CSRF"] = result["csrf_token"]
    return browser


def prepare(dsn, work, dbname, rehearsal=ORIGINAL):
    require(not (work / "credentials.json").exists(), "Rehearsal directory already initialized.")
    store = PostgresStore(dsn)
    credentials = {facility: {role: {"username": f"{facility}-{role}", "password": secrets.token_urlsafe(24)}
                               for role in ("admin", "editor", "viewer")} for facility in rehearsal.facilities}
    try:
        with store.connection() as conn:
            require(not any(store.all(conn, kind) for kind in ("survey", "facility", "conversation", "job")),
                    "Use a fresh, empty dedicated rehearsal database.")
        accounts = StaffAccounts(store)
        for facility, fixture in rehearsal.facilities.items():
            accounts.bootstrap(facility, fixture["survey"]["title"],
                               StaffCreate(**credentials[facility]["admin"], display_name="検証用管理者", role="admin"))
    finally:
        store.close()
    write_new(work / "credentials.json", credentials)
    app = create_app(database_url=dsn, ai_mode="demo", generation_enabled=False)
    prepared = {}
    with client(app):
        for facility, fixture in rehearsal.facilities.items():
            with closing(login(app, credentials[facility]["admin"])) as admin:
                for role in ("editor", "viewer"):
                    checked(admin.post("/api/staff/accounts", json={
                        **credentials[facility][role], "display_name": "架空検証用 " + role, "role": role,
                    }), 201, "Create scoped staff")
                presentation = fixture["presentation"].copy()
                asset = os.getenv("RDP_REHEARSAL_" + facility.replace("-", "_").upper() + "_VRM")
                if asset:
                    presentation.update(vrm_mode="asset", asset_id=asset)
                guide = checked(admin.put("/api/staff/visitor-guide", json={
                    "expected_revision": 0, "profile": fixture["profile"], "presentation": presentation,
                }), 200, "Save facility guide")
                source = checked(admin.post("/api/knowledge", json={
                    "facility_id": facility, "title": fixture["survey"]["title"] + "・設備案内",
                    "content": fixture["source"], "source_type": "fictional", "status": "active",
                    "effective_from": "2026-01-01",
                }), 201, "Save fictional official guidance")
                prepared[facility] = {"guide": guide, "source": source}
    write_new(work / "prepared.json", {"database": dbname, "facilities": prepared})


def validate_request(context, task, facility, survey_id=None, schema=None, turns=(), source_id=None, *, rehearsal=ORIGINAL):
    fixture = rehearsal.facilities[facility]
    body = context["request"]
    require(context["task"] == task and context["endpoint"] == ENDPOINT and body["model"] == MODEL
            and body["store"] is False and body["service_tier"] == "default" and body["reasoning_effort"] == "low"
            and body["response_format"]["type"] == "json_schema" and body["response_format"]["json_schema"]["strict"] is True
            and body["response_format"]["json_schema"]["name"] == "regional_" + task
            and body["max_completion_tokens"] == OUTPUT[task], "Unexpected endpoint, task, model or limits.")
    input_bound, _, cost = reservation_estimate(body, context["endpoint"])
    require(input_bound <= INPUT_BYTES + 1024, "Input size exceeds the authorization.")
    payload = json.loads(body["messages"][-1]["content"])
    if task == "summary":
        scope = payload["scope"]
        require(scope["survey_id"] == survey_id and scope["origin"] == "llm", "Summary outside its survey.")
        originals = tuple(text for pair in fixture["turns"] for text in pair)
        evidence = [item["quote"] for voice in payload["observations"] for item in voice["evidence"]]
        require(evidence and all(quote and any(quote in original for original in originals) for quote in evidence),
                "Summary contains unexpected original evidence.")
        require("character_profile" not in payload, "Character profile in summary.")
        return cost
    require(payload["survey"] == fixture["survey"], "Unexpected survey or staff-entered input.")
    if task == "schema":
        return cost
    require(all(payload["schema"].get(key) == schema.get(key) for key in ("id", "version", *SCHEMA_FIELDS)),
            "The reviewed schema snapshot changed.")
    messages = payload["messages"]
    require(tuple(m["text"] for m in messages if m["role"] == "user") == turns, "Unexpected visitor text.")
    if task == "extract":
        require(all(m["role"] == "user" for m in messages) and "character_profile" not in payload,
                "Assistant output or fiction in extraction input.")
        return cost
    profile = payload.get("character_profile", {})
    require(profile.get("id") == fixture["profile"]["id"], "Wrong facility character.")
    knowledge = payload.get("knowledge_context")
    if source_id:
        require(knowledge["facility_id"] == facility and knowledge["results"]
                and {source["source_id"] for source in knowledge["results"]} == {source_id}
                and "fictional_memories" not in profile, "Wrong official source or fiction in facility guidance.")
    else:
        require(knowledge is None and profile.get("fictional_memories") == fixture["profile"]["fictional_memories"],
                "Unexpected guidance or wrong fictional memory.")
    return cost


class RequestGate:
    def __init__(self, work, stage, ledger, rows, baseline, rehearsal=ORIGINAL):
        self.work, self.stage, self.ledger = work, stage, ledger
        self.rows, self.baseline = rows, baseline
        self.rehearsal = rehearsal
        self.lock = Lock()
        self.armed, self.denied = None, None
        self.used = {}

    def arm(self, label, **expectation):
        with self.lock:
            require(self.armed is None and self.denied is None, "Previous scheduled request did not pass its gate.")
            self.armed = (label, expectation)

    def check(self, context):
        with self.lock:
            try:
                require(self.armed is not None and self.denied is None and len(self.used) < self.rehearsal.stages[self.stage],
                        "Unscheduled or repeated request.")
                require(read_ledger(self.ledger) == self.rows, "Unexpected concurrent ledger activity.")
                label, expectation = self.armed
                cost = validate_request(context, **expectation, rehearsal=self.rehearsal)
                require(stats(self.rows)["reserved_usd"] + cost <= self.baseline + self.rehearsal.usd_cap,
                        "The incremental reservation ceiling would be exceeded.")
                call_id = context["call_id"]
                write_new(self.work / f"{label}-approved.json", {"call_id": call_id, "task": context["task"],
                                                                "estimated_reservation_usd": round(cost, 8)})
                self.used[call_id], self.armed = label, None
            except (ValueError, KeyError, TypeError, VerificationError, sqlite3.Error, OSError) as error:
                self.denied = str(error) if isinstance(error, VerificationError) else type(error).__name__
                raise ProviderError("承認済みの施設・入力・工程・利用枠に一致しないため要求を遮断しました。") from None

    def record(self, event):
        with self.lock:
            label = self.used[event["call_id"]]
            write_new(self.work / f"{label}-provider-{event['event']}.json", event)
            if event["event"] == "started":
                rows = read_ledger(self.ledger)
                require(set(rows) - set(self.rows) == {event["call_id"]}
                        and all(rows.get(key) == value for key, value in self.rows.items()),
                        "Concurrent reservations occurred before transmit.")
                self.rows = rows

    def completed(self, label):
        require(self.armed is None and self.denied is None and (self.work / f"{label}-provider-completed.json").is_file(),
                f"{label}: planned paid call did not finish through the provider.")


def provider_for(gate):
    require(bool(os.getenv("OPENAI_API_KEY")), "The existing official OpenAI key is needed.")
    require(not any(os.getenv(var) for var in ["LLM_API_KEY", *(f"LLM_{task.upper()}_API_KEY" for task in OUTPUT)]),
            "Only the official OPENAI_API_KEY may take precedence in this rehearsal.")
    roles = {task: {"provider": "openai", "base_url": BASE, "model": MODEL, "reasoning_effort": "low",
                    "response_format": "json_schema", "max_output_tokens": limit, "timeout_seconds": TIMEOUT,
                    "max_input_bytes": INPUT_BYTES} for task, limit in OUTPUT.items()}
    provider = LLMProvider(config={"roles": roles, "provider": "openai", "base_url": BASE, "model": MODEL},
                           before_request=gate.check, recorder=gate.record)
    provider.allowance = RequestAllowance(gate.ledger, gate.rehearsal.baseline_count + gate.rehearsal.request_cap,
                                          round(gate.baseline + gate.rehearsal.usd_cap, 8))
    return provider

def schema_results(work):
    return {facility: read_json(work / f"schema-{facility}-api.json") for facility in FACILITIES}


def stage_schema(app, credentials, gate):
    for facility, fixture in gate.rehearsal.facilities.items():
        with closing(login(app, credentials[facility]["admin"])) as admin:
            label = f"schema-{facility}"
            gate.arm(label, task="schema", facility=facility)
            result = checked(admin.post("/api/projects/start", json={
                **fixture["survey"], "client_request_id": f"multi-review-{facility}",
                "review_before_activation": True,
            }), 201, "Real schema proposal")
            write_new(gate.work / f"{label}-api.json", result)
            gate.completed(label)
            require(result["active_schema_id"] is None and len(result["schemas"]) == 1 and
                    result["schemas"][0]["status"] == "draft" and result["schemas"][0]["origin"] == "llm",
                    "First real schema was not saved as pending review.")


def check_review(work, approval_file):
    require(approval_file is not None, "Review both first schemas and supply --approval.")
    approval = read_json(approval_file)
    first = schema_results(work)
    require(isinstance(approval, dict) and set(approval) == set(FACILITIES) and all(
        approval[key].get("proposal_digest") == digest(result["schemas"][0]) and
        str(approval[key].get("reason", "")).strip() for key, result in first.items()),
        "Approval must match both first schema drafts and give review reasons.")
    return approval


def confirm_schemas(app, credentials, work, approval):
    first = schema_results(work)
    confirmed = {}
    for facility, result in first.items():
        initial = result["schemas"][0]
        with closing(login(app, credentials[facility]["admin"])) as admin:
            latest = checked(admin.get("/api/surveys/" + result["id"]), 200, "Read first stored proposal")
            require(latest["active_schema_id"] is None and latest["schemas"] == [initial], "Draft changed after initial generation.")
            if revised := approval[facility].get("definition"):
                updated = checked(admin.put("/api/schemas/" + initial["id"], json=revised), 200, "Revise pending schema")
                write_new(work / f"schema-{facility}-edited.json", updated)
            schema = checked(admin.post(f"/api/schemas/{initial['id']}/confirm"), 200, "Confirm reviewed schema")
            require(schema["status"] == "confirmed", "The reviewed schema was not confirmed.")
            write_new(work / f"schema-{facility}-confirmed.json", schema)
            confirmed[facility] = schema
    return confirmed


def wait_job(viewer, survey_id, matching, path):
    deadline = monotonic() + TIMEOUT + 25
    while monotonic() < deadline:
        jobs = checked(viewer.get("/api/jobs", params={"survey_id": survey_id}), 200, "Read jobs")
        job = next((item for item in jobs if matching(item)), None)
        if job and job["state"] not in ("running", "queued"):
            write_new(path, job)
            require(job["state"] == "succeeded" and job["attempts"] == 1,
                    f"{path.stem}: job did not complete on its initial attempt ({job['state']}).")
            return
        sleep(0.5)
    raise VerificationError(f"{path.stem}: timed out waiting for the initial job attempt.")


def run_conversation(app, viewer, gate, facility, survey_id, schema, source_id, index, turns):
    fixture = gate.rehearsal.facilities[facility]
    label = f"{facility}-{index + 1}"
    with closing(client(app)) as visitor:
        visitor.headers.update({"X-RDP-Visitor": "1", "Origin": ORIGIN})
        current = checked(visitor.post("/api/visitor/conversations", json={"survey_id": survey_id}), 201, "Start visitor session")
        write_new(gate.work / f"{label}-session.json", current)
        require(current["schema_id"] == schema["id"] and current["character"]["display_name"] == fixture["profile"]["display_name"]
                and current["messages"][0]["text"] == fixture["profile"]["opening_text"], "Wrong approved schema or guide.")
        conversation_id = current["id"]
        path = "/api/visitor/conversations/" + conversation_id
        scope = {"facility": facility, "survey_id": survey_id, "schema": schema}
        for number, turn in enumerate(turns):
            step = f"{label}-turn-{number + 1}"
            guidance = source_id if fixture.get("guidance") == (index, number) else None
            no_source = fixture.get("no_source") == (index, number)
            if not no_source:
                gate.arm(step, task="dialogue", turns=turns[:number + 1], source_id=guidance, **scope)
            current = checked(visitor.post(path + "/messages", json={"text": turn, "client_message_id": step}),
                              200, "Submit visitor turn")
            write_new(gate.work / f"{step}-api.json", current)
            messages = current["messages"]
            if no_source:
                require(gate.denied is None and messages[-1].get("knowledge_availability") == "unavailable"
                        and not messages[-1].get("knowledge_references"),
                        "Missing facility information did not stay local and uncited.")
            else:
                gate.completed(step)
            require(tuple(m["text"] for m in messages if m["role"] == "user") == turns[:number + 1]
                    and sum(m["role"] == "assistant" for m in messages) == number + 2 and messages[-1]["role"] == "assistant",
                    "Original visitor text differs or the real reply was not saved.")
        step = f"{label}-extract"
        gate.arm(step, task="extract", turns=turns, **scope)
        checked(visitor.post(path + "/close", json={}), 202, "Close and enqueue extraction")
        wait_job(viewer, survey_id, lambda job: job.get("conversation_id") == conversation_id, gate.work / f"{step}-job.json")
        gate.completed(step)
        report = checked(viewer.get("/api/conversations/" + conversation_id), 200, "Get extraction evidence")
        write_new(gate.work / f"{step}-api.json", report)
        require(report["processing_status"] == "organized", "Saved conversation is missing extraction completion.")


def stage_dialogue(app, credentials, gate, approval):
    schemas = confirm_schemas(app, credentials, gate.work, approval)
    first = schema_results(gate.work)
    setup = read_json(gate.work / "prepared.json")
    for facility, fixture in gate.rehearsal.facilities.items():
        survey_id, schema = first[facility]["id"], schemas[facility]
        source = setup["facilities"][facility]["source"]
        source_id = source.get("source_id", source.get("id"))
        peer_id = next(result["id"] for key, result in first.items() if key != facility)
        with closing(login(app, credentials[facility]["viewer"])) as viewer:
            active = checked(viewer.get("/api/surveys/" + survey_id), 200, "Read approved survey")
            require(active["active_schema_id"] == schema["id"], "Reviewed schema not active.")
            require(viewer.get("/api/surveys/" + peer_id).status_code == 404, "Cross-facility survey was disclosed.")
            for index, turns in enumerate(fixture["turns"]):
                run_conversation(app, viewer, gate, facility, survey_id, schema, source_id, index, turns)


def stage_summary(app, credentials, gate):
    first = schema_results(gate.work)
    for facility, result in first.items():
        survey_id = result["id"]
        peer_id = next(other["id"] for key, other in first.items() if key != facility)
        label = f"{facility}-summary"
        with (closing(login(app, credentials[facility]["editor"])) as editor,
              closing(login(app, credentials[facility]["viewer"])) as viewer):
            scope = {"survey_id": survey_id, "origin": "llm"}
            before = checked(viewer.get("/api/results", params=scope), 200, "Read before synthesis")
            write_new(gate.work / f"{label}-before.json", before)
            require(before["counts"]["included"] > 0, "No eligible voices to summarize.")
            gate.arm(label, task="summary", facility=facility, survey_id=survey_id)
            job = checked(editor.post("/api/results/generate", json=scope), 202, "Queue summary")
            wait_job(viewer, survey_id, lambda item: item["id"] == job["id"], gate.work / f"{label}-job.json")
            gate.completed(label)
            saved = checked(viewer.get("/api/results", params=scope), 200, "Get staff results")
            write_new(gate.work / f"{label}-api.json", saved)
            require(saved["insight"]["state"] == "current" and saved["insight"]["origin"] == "llm", "Current real summary was not saved.")
            require(viewer.get("/api/results", params={**scope, "survey_id": peer_id}).status_code == 404,
                    "Cross-facility staff results were exposed.")

def run_paid(stage, ledger, work, dsn, dbname, approval_file, rehearsal=ORIGINAL):
    require(dbname.endswith("_live"), "Paid stages require an isolated rdp_multi_*_live database.")
    require(read_json(work / "prepared.json")["database"] == dbname, "Preparation and generation target different databases.")
    before = read_ledger(ledger)
    if stage == "schema":
        check_baseline(before, rehearsal)
    else:
        prior = "schema" if stage == "dialogue" else "dialogue"
        require(read_json(work / f"{prior}-finished.json")["state"] == "completed"
                and read_json(work / f"{prior}-ledger-after.json") == before,
                "An earlier stage is incomplete or the usage ledger changed.")
    approval = check_review(work, approval_file) if stage == "dialogue" else None
    write_new(work / f"{stage}-started.json", {"stage": stage, "before": stats(before), "plan": plan(rehearsal)})
    if stage == "schema":
        write_new(work / "baseline-ledger.json", before)
    baseline = stats(read_json(work / "baseline-ledger.json"))["reserved_usd"]
    gate = RequestGate(work, stage, ledger, before, baseline, rehearsal)
    credentials = read_json(work / "credentials.json")
    error = None
    try:
        os.environ["AI_ENRICHMENT_ENABLED"] = "true" if stage == "summary" else "false"
        provider = provider_for(gate)
        app = create_app(database_url=dsn, ai_mode="llm", provider=provider, generation_enabled=True)
        with client(app):
            if stage == "schema":
                stage_schema(app, credentials, gate)
            elif stage == "dialogue":
                write_new(work / "schema-review.json", approval)
                stage_dialogue(app, credentials, gate, approval)
            else:
                stage_summary(app, credentials, gate)
        require(gate.denied is None and len(gate.used) == rehearsal.stages[stage], "Unexpected request count or rejected phase.")
    except VerificationError as exc:
        error = str(exc)
    except Exception as exc:
        error = type(exc).__name__
    finally:
        after = read_ledger(ledger)
        write_new(work / f"{stage}-ledger-after.json", after)
        new = {key: row for key, row in after.items() if key not in before}
        preserved = all(after.get(key) == row for key, row in before.items())
        if not error and (not preserved or set(new) != set(gate.used)):
            error = "Unexpected durable usage ledger changes."
        result = {"state": "incomplete" if error else "completed", "error": error, "denied": gate.denied,
                  "before": stats(before), "after": stats(after), "new": stats(new), "previous_rows_preserved": preserved}
        write_new(work / f"{stage}-finished.json", result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    require(not error, "Stage left incomplete. Inspect the sealed report. This stage cannot resend.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("preflight", "prepare", "schema", "review-template", "dialogue", "summary"))
    parser.add_argument("--ledger", type=Path, required=True, help="Existing approved SQLite usage ledger.")
    parser.add_argument("--work", type=Path, required=True, help="Private ignored directory for credentials and sealed evidence.")
    parser.add_argument("--approval", type=Path, help="Completed JSON from review-template (review reasons required).")
    parser.add_argument("--execute-authorized", action="store_true", help="Enable this single paid stage after preflight.")
    parser.add_argument("--integrated-audit", action="store_true", help="Use the November 18 integrated evaluation plan.")
    parser.add_argument("--authorized-plan", help="After approval, provide the SHA-256 returned by integrated preflight.")
    args = parser.parse_args()
    rehearsal = INTEGRATED_AUDIT if args.integrated_audit else ORIGINAL
    work, ledger = args.work.resolve(), args.ledger.resolve()
    require((ROOT / ".local").resolve() in work.parents, "Use a new directory under the repository's ignored .local/.")
    configured = os.getenv("LLM_USAGE_PATH")
    require(not configured or (ROOT / configured).resolve() == ledger, "--ledger differs from the configured LLM_USAGE_PATH.")
    if args.stage == "preflight":
        rows = read_ledger(ledger)
        baseline = check_baseline(rows, rehearsal)
        report = plan(rehearsal)
        print(json.dumps({**report, "ledger": baseline, "official_key_present": bool(os.getenv("OPENAI_API_KEY")),
                          "approval_digest": approval_digest(rehearsal), "paid_requests_sent": 0}, ensure_ascii=False, indent=2))
        return
    if args.stage == "review-template":
        print(json.dumps({facility: {"proposal_digest": digest(result["schemas"][0]), "reason": ""}
                          for facility, result in schema_results(work).items()}, ensure_ascii=False, indent=2))
        return
    dsn, dbname = dsn_config()
    if args.integrated_audit:
        from urllib.parse import urlsplit
        require(dbname in AUDIT_DATABASES and urlsplit(dsn).port == 55435,
                "Use the dedicated November 18 audit database on the loopback cluster.")
    else:
        require(dbname not in AUDIT_DATABASES, "The integrated audit databases require the matching plan.")
    if args.stage == "prepare":
        rows = read_ledger(ledger)
        if not dbname.endswith("_dry"):
            require(dbname.endswith("_live"), "Use a dedicated rehearsal database.")
            check_baseline(rows, rehearsal)
        work.mkdir(parents=True, exist_ok=True)
        prepare(dsn, work, dbname, rehearsal)
        print("Prepared the dedicated database and wrote ignored local credentials. Paid requests: 0.")
        return
    require(args.execute_authorized, "Paid stages require --execute-authorized.")
    if args.integrated_audit:
        require(args.authorized_plan == approval_digest(rehearsal), "Supply the explicitly approved plan digest.")
        require((work / "prepared.json").is_file(), "Prepare the dedicated audit environment first.")
    run_paid(args.stage, ledger, work, dsn, dbname, args.approval, rehearsal)


if __name__ == "__main__":
    try:
        main()
    except (VerificationError, OSError, sqlite3.Error, ValueError) as error:
        message = str(error) if isinstance(error, VerificationError) else type(error).__name__
        print(f"Stopped: {message}", file=sys.stderr)
        raise SystemExit(1) from None
