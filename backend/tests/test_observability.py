import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from backend.app.fixtures import DEMO_SCHEMA
from backend.app.main import create_app
from backend.app.ops_overview import read_overview, read_trace, read_trace_list
from backend.app.pg_store import PostgresStore
from backend.app.providers import LLMProvider, ProviderError
from backend.app.store import Store
from backend.app.telemetry import Diagnostics, event, metrics, span, subject_id
from backend.app.usage import RequestAllowance
from backend.tests.test_staff_access import PASSWORD, VISITOR, add_staff, browsers, login, survey


def test_provider_faults_and_cost_are_linked_without_content(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "private-synthetic-key")
    monkeypatch.delenv("LLM_USAGE_PATH", raising=False)
    provider = LLMProvider(config={"base_url": "https://api.openai.com/v1", "model": "gpt-6.1-sol", "reasoning_effort": "low"})
    provider.allowance = RequestAllowance(tmp_path / "allowance.sqlite3", 4, 2)
    supplied = iter(["timeout", "rate", "invalid", "valid"])
    requested = []

    def response(url, **kwargs):
        mode = next(supplied)
        requested.append(mode)
        if mode == "timeout":
            raise httpx.ReadTimeout("private exception with embedded credential")
        return httpx.Response(429 if mode == "rate" else 200, request=httpx.Request("POST", url), json={
            "usage": {"prompt_tokens": 30, "completion_tokens": 10, "echo": "private synthetic prompt",
                      "prompt_tokens_details": {"cached_tokens": 12}},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(DEMO_SCHEMA) if mode == "valid" else "bad JSON"}}],
        })

    monkeypatch.setattr(httpx, "post", response)
    ops = Diagnostics(Store(tmp_path / "ops.sqlite3"))
    with span("schema.setup", sink=ops, facility="fiction", text="private synthetic prompt"):
        for _ in range(3):
            with pytest.raises(ProviderError):
                provider.propose_schema({"purpose": "private synthetic prompt"})
        provider.propose_schema({"purpose": "private synthetic prompt"})
        with pytest.raises(ProviderError):
            provider.propose_schema({"purpose": "private synthetic prompt"})
    rows = ops.rows("fiction")
    assert len(requested) == provider.allowance.summary()["requests_reserved"] == 4
    calls = [row for row in rows if row["name"] == "provider.call"]
    assert {row["attributes"].get("reason") for row in calls} == {"timeout", "rate_limit", "output_validation", None}
    assert next(row for row in rows if row["name"] == "provider.denied")["attributes"]["reason"] == "budget_denied"
    group = next(group for group in metrics(rows) if group["name"] == "provider.call")
    assert group["estimate_known"] == 3 and group["cached_tokens"] == 36
    assert group["reservation_known"] == 4 and group["reserved_usd"] == pytest.approx(provider.allowance.summary()["reserved_usd"], abs=.000001)
    overview = read_overview(ops, "fiction", hours=24, survey=None, subject=None, data_mode="llm", worker_mode="external")
    assert overview["usage"]["requests"] == 4 and overview["usage"]["denied"] == 1
    assert overview["usage"]["token_usage_known"] == 3 and overview["usage"]["estimate_known"] == 3
    assert overview["usage"]["billed_usd"] is None
    assert overview["alerts"] == [] and overview["current"]["state"] == "clear"
    assert {item["code"] for item in overview["history"]["incidents"]} == {
        "budget_exhausted", "model_timeout", "model_unavailable", "model_invalid_response",
    }
    assert not any(secret in json.dumps(rows) for secret in (
        "private exception", "private synthetic prompt", '"choices":', '"purpose":', "private-synthetic-key"))


def test_retention_and_write_failure_do_not_touch_business_data(tmp_path, monkeypatch):
    import sqlite3
    import backend.app.telemetry as telemetry
    ops = Diagnostics(Store(tmp_path / "ops.sqlite3"))
    with monkeypatch.context() as clock:
        clock.setattr(telemetry.time, "time", lambda: 1_700_000_000.0)
        with span("turn.reply", sink=ops, facility="fiction"):
            pass
        assert len(ops.rows("fiction")) == 1
    assert ops.rows("fiction") == []
    ops.heartbeat("worker-external")
    with ops.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM rdp_ops_spans").fetchone()[0] == 0
    def unavailable():
        raise sqlite3.OperationalError("do not log the connection detail")
    monkeypatch.setattr(ops, "_write", unavailable)
    with span("turn.reply", sink=ops, facility="fiction"):
        completed = True
    assert completed
    assert ops.last_write_failure("fiction") is not None and ops.last_write_failure("other") is None


def test_overview_aggregates_all_retained_spans_without_double_counting_duration(tmp_path):
    ops = Diagnostics(Store(tmp_path / "ops.sqlite3"), data_mode="demo")
    stamp = time.time() - 1
    retained = [("fiction", f"{i:032x}", f"{i:032x}", None, None, "turn.request", stamp - i / 100,
                 180, "ok", "{}", None) for i in range(5100)]
    old = ("fiction", "old", "old", None, None, "turn.request", stamp - 25 * 3600, 900, "ok", "{}", None)
    ops.write([*retained, old])
    with span("turn.request", sink=ops, facility="fiction", subject="visitor") as parent:
        parent.mark("held", reason="no_evidence")
        with span("turn.reply") as inner:
            inner.mark("held", reason="no_evidence")
        with span("guidance") as guidance:
            guidance.mark("held", reason="no_evidence")
        event("rag.search", outcome="fallback", reason="query_failed")
        event("provider.call", outcome="error", reason="timeout", reserved_usd=.25)
    result = read_overview(ops, "fiction", hours=24, survey=None, subject=None, data_mode="demo", worker_mode="external")
    assert result["sample_size"] == 5105 and not result["truncated"]
    assert result["traces_truncated"] and len(result["traces"]) == 80
    assert sum(bucket["count"] for bucket in result["trend"]) == 5101
    assert sum(bucket["held"] for bucket in result["trend"]) == 1
    assert sum(bucket["errors"] for bucket in result["trend"]) == 0
    assert result["alerts"] == [] and result["state"] == "observed"
    assert result["usage"]["reserved_usd"] == .25 and result["usage"]["estimate_usd"] is None
    assert result["usage"]["input_tokens"] is None
    assert result["coverage"]["data_modes"] == {"demo": 5, "llm": 0, "unknown": 5100}
    assert next(row for row in result["metrics"] if row["name"] == "turn.request")["p95_ms"] == 180
    assert result["traces"][0]["status"] == "held"
    options = dict(hours=24, survey=None, subject=None, data_mode="demo", worker_mode="external")
    usage = read_overview(ops, "fiction", view="usage", **options)
    current = read_overview(ops, "fiction", view="current", **options)
    assert current["coverage"] == usage["coverage"] == result["coverage"]
    assert "metrics" not in current and "history" not in current and "current" not in usage
    assert usage["response_latency"] == {"name": "turn.request", "count": 5101, "p50_ms": 180, "p95_ms": 180}
    assert {r["data_mode"] for r in usage["metrics"] if r["name"] == "turn.request"} == {"demo", "unknown"}
    assert usage["usage"] == result["usage"]


def test_terminal_failure_remains_in_history_without_claiming_a_current_model_issue(tmp_path):
    ops = Diagnostics(Store(tmp_path / "ops.sqlite3"), data_mode="llm")
    with span("turn.request", sink=ops, facility="fiction", subject="visitor") as trace:
        with span("guidance") as child:
            child.mark("error", reason="invalid_answer")
        trace.mark("error", reason="response_failed")
    result = read_overview(ops, "fiction", hours=1, survey=None, subject=None, data_mode="demo", worker_mode="external")
    assert result["alerts"] == [] and result["current"]["state"] == "clear"
    assert result["coverage"]["data_modes"]["llm"] == 2 and result["data_mode"] == "demo"
    incident, = result["history"]["incidents"]
    assert incident["code"] == "processing_failed" and incident["assessment"] == "unknown"
    assert incident["count"] == incident["trace_count"] == 1
    assert incident["trace_id"] == result["traces"][0]["trace_id"]


def test_history_filters_before_pagination_and_recovery_requires_later_same_path(tmp_path):
    ops = Diagnostics(Store(tmp_path / "ops.sqlite3"))
    now = time.time()

    def record(key, age, name, outcome, *, facility="fiction", survey="main", parent=None, trace=None, **attrs):
        return (facility, trace or f"{key:032x}", f"{key:032x}", parent, None, name, now - age,
                1, outcome, json.dumps(attrs), survey)

    route = {"task": "dialogue", "model": "gpt-6.1-sol", "effort": "low", "prompt_version": "character-v1", "data_mode": "llm"}
    failures = [
        record(1, 4500, "provider.call", "error", parent=f"{14:032x}", reason="timeout", **route),
        record(2, 4400, "provider.denied", "error", reason="ledger_unavailable", **route),
        record(3, 4300, "provider.call", "error", reason="output_validation", **{**route, "task": "extract"}),
        record(4, 4200, "provider.call", "error", reason="connection_or_validation", **route),
        record(5, 4100, "provider.denied", "error", reason="budget_denied", **route),
    ]
    other_successes = [
        record(6, 200, "provider.call", "ok", survey="other", **route),
        record(7, 220, "provider.call", "ok", facility="other", **route),
        record(8, 230, "provider.call", "ok", **{**route, "model": "different"}),
        record(9, 4600, "provider.call", "ok", **route),
    ]
    many_newer = [record(100 + index, 150 - index, "turn.request", "ok") for index in range(90)]
    ops.write([*failures, *other_successes, *many_newer,
               record(14, 4502, "turn.request", "error", trace=f"{1:032x}", reason="response_failed"),
               record(15, 4501, "provider.call", "error", trace=f"{1:032x}", parent=f"{14:032x}", reason="timeout", **route),
               record(11, 200, "guidance", "held", reason="no_evidence"),
               record(10, 300, "worker.job", "error", reason="worker_failure", job_ref=subject_id("job-one"))])

    def overview():
        return read_overview(ops, "fiction", hours=24, survey=None, subject=None, data_mode="llm", worker_mode="external")

    initial = overview()
    filtered_history = read_overview(ops, "fiction", hours=24, survey=None, subject=None, data_mode="llm",
                                     worker_mode="external", view="history")
    assert filtered_history["history"] == initial["history"] and "metrics" not in filtered_history
    assert initial["alerts"] == [] and initial["current"]["state"] == "clear"
    assert all(item["assessment"] == "unknown" for item in initial["history"]["incidents"])
    assert len(initial["traces"]) == 80 and not any(item["has_failure"] for item in initial["traces"])
    args = {"hours": 24, "survey": None, "subject": None, "status": "failed", "page_size": 2}
    old_failures = read_trace_list(ops, "fiction", page=3, **args)
    assert old_failures["total"] == 6 and len(old_failures["traces"]) == 2
    unfiltered = {**args, "status": "all", "page_size": 15}
    page_one = read_trace_list(ops, "fiction", page=1, **unfiltered)
    page_two = read_trace_list(ops, "fiction", page=2, **unfiltered)
    assert page_one["total"] == page_two["total"] == 100
    assert not {r["trace_id"] for r in page_one["traces"]} & {r["trace_id"] for r in page_two["traces"]}
    old = old_failures["traces"][-1]["trace_id"]
    assert old == f"{1:032x}"
    matching = read_trace_list(ops, "fiction", page=1, incident="model_timeout", **args)
    assert matching["total"] == 1 and matching["traces"][0]["trace_id"] == old
    detail = read_trace(ops, "fiction", old, hours=24, status="failed", incident="model_timeout")
    assert {item["code"] for item in detail["incidents"]} == {"model_timeout"}
    assert len(detail["incidents"]) == 2
    with pytest.raises(LookupError):
        read_trace(ops, "fiction", old, hours=1, status="failed")
    with pytest.raises(LookupError):
        read_trace(ops, "fiction", old, hours=24, status="held")
    with pytest.raises(LookupError):
        read_trace(ops, "fiction", old, hours=24, incident="ledger_unavailable")

    ops.write([record(12, 10, "provider.call", "ok", **route),
               record(13, 8, "worker.job", "ok", job_ref=subject_id("job-two"))])
    incidents = {item["code"]: item for item in overview()["history"]["incidents"]}
    assert set(incidents) == {"budget_exhausted", "ledger_unavailable", "model_timeout", "model_invalid_response", "model_unknown", "processing_failed"}
    assert incidents["model_timeout"]["assessment"] == "later_success"
    assert (incidents["model_timeout"]["count"], incidents["model_timeout"]["trace_count"]) == (2, 1)
    assert incidents["model_timeout"]["later_success_at"] > incidents["model_timeout"]["latest_at"]
    assert incidents["model_invalid_response"]["assessment"] == "unknown"
    assert incidents["processing_failed"]["assessment"] == "unknown"
    assert all(item["assessment"] == "later_success" for item in read_trace(
        ops, "fiction", old, hours=24, status="failed", incident="model_timeout")["incidents"])
    ops.write([record(16, 4, "provider.call", "error", survey=None, reason="timeout", **route),
               record(17, 2, "provider.call", "ok", survey=None, **route)])
    latest = next(item for item in overview()["history"]["incidents"] if item["code"] == "model_timeout")
    assert (latest["count"], latest["trace_count"], latest["assessment"]) == (3, 2, "unknown")
    results = read_trace_list(ops, "fiction", page=1, incident="model_timeout", **args)
    assert results["total"] == 2 and {row["trace_id"] for row in results["traces"]} == {old, f"{16:032x}"}
    assert all(item["assessment"] == "later_success" for item in read_trace(
        ops, "fiction", old, hours=24, status="failed", incident="model_timeout")["incidents"])

    for index, field in enumerate(("effort", "prompt_version")):
        partial = {key: value for key, value in route.items() if key != field}
        key = 301 + index * 2
        ops.write([record(key, 100, "provider.call", "error", reason="timeout", **partial),
                   record(key + 1, 20, "provider.call", "ok", **partial)])
        detail = read_trace(ops, "fiction", f"{key:032x}", hours=24)
        assert detail["incidents"][0]["assessment"] == "unknown"
        assert detail["incidents"][0]["later_success_at"] is None


def test_incomplete_trace_keeps_its_root_and_ledger_usage_unknown(tmp_path):
    ops = Diagnostics(Store(tmp_path / "ops.sqlite3"))
    with span("turn.request", sink=ops, facility="fiction", subject="visitor"):
        event("provider.call", reserved_usd=.75)
        for _ in range(601):
            event("turn.measure")
    result = read_overview(ops, "fiction", hours=1, survey=None, subject=None, data_mode="llm", worker_mode="external")
    assert result["sample_size"] == 512 and result["coverage"]["dropped_spans"] == 91
    assert result["traces"][0]["name"] == "turn.request"
    assert result["usage"]["requests"] == 1 and result["usage"]["reserved_usd"] == .75
    assert result["usage"]["input_tokens"] is None and result["usage"]["estimate_usd"] is None
    detail = read_trace(ops, "fiction", result["traces"][0]["trace_id"])
    assert detail["dropped_spans"] == 91 and detail["missing_parents"] == 0


def test_query_embedding_fault_is_visible_and_bm25_survives(tmp_path):
    from backend.app.knowledge import KnowledgeService
    from backend.app.retrieval import EmbeddingUnavailable, HybridRetriever
    from backend.app.service import Service
    from backend.app.providers import DemoProvider
    from evaluation.applied_ai import FixedEmbeddings

    class QueryFailure(FixedEmbeddings):
        def embed(self, inputs, *, background=False):
            if not background:
                raise EmbeddingUnavailable("private model error")
            return super().embed(inputs, background=True)

    store = Store(tmp_path / "fallback.sqlite3")
    service = Service(store, DemoProvider())
    facility = service.start_project({"title": "架空", "purpose": "展示案内"})["facility_id"]
    retriever = HybridRetriever(QueryFailure())
    knowledge = KnowledgeService(store, retriever)
    knowledge.create({"facility_id": facility, "title": "休憩室", "status": "active", "content": "休憩室は東入口にあります。"})
    if retriever._warm_thread:
        retriever._warm_thread.join(timeout=5)
    ops = Diagnostics(store)
    with span("guidance", sink=ops, facility=facility):
        result = knowledge.search(facility, "休憩室", answer_question="休憩室はどこですか？")
    if retriever._warm_thread:
        retriever._warm_thread.join(timeout=5)
    assert result["results"] and result["search_method"] == "bm25" and result["embedding_status"] == "query_failed"
    search = next(row for row in ops.rows(facility) if row["name"] == "rag.search")
    assert search["outcome"] == "fallback" and search["attributes"]["embedding_status"] == "query_failed"


def test_postgres_operations_links_workers_and_keeps_facility_boundary(postgres_dsn, monkeypatch):
    monkeypatch.setenv("RDP_OPS_ENABLED", "true")
    monkeypatch.setenv("RDP_JOB_WORKER", "external")
    with_store = PostgresStore(postgres_dsn)
    try:
        add_staff(with_store, "east", "east-admin")
        add_staff(with_store, "west", "west-admin")
    finally:
        with_store.close()
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True, public_origin="")
    with browsers(app) as (admin, visitor, other):
        login(admin, "east-admin")
        login(other, "west-admin")
        project = survey(admin, "架空の科学館")
        start = visitor.post("/api/visitor/conversations", headers=VISITOR, json={"survey_id": project["id"]}).json()
        path = f"/api/visitor/conversations/{start['id']}"
        assert visitor.post(path + "/messages", headers=VISITOR, json={"text": "ここだけの合成本文です"}).status_code == 200
        assert visitor.post(path + "/close", headers=VISITOR, json={}).status_code == 202
        initial = admin.get("/api/ops").json()
        assert initial["worker"]["state"] == "unknown"
        assert any(row["state"] == "queued" and row["oldest_queued_seconds"] is not None for row in initial["queue"])
        queued = next(trace for trace in initial["traces"] if trace["name"] == "conversation.close")
        # A separate store and service model the independent Worker boundary;
        # neither shares Python context with the API thread.
        from backend.app.providers import DemoProvider
        from backend.app.service import Service
        worker_store = PostgresStore(postgres_dsn)
        try:
            worker = Service(worker_store, DemoProvider(), external_worker=True)
            worker.ops.heartbeat("worker-external")
            job = worker.pending_job_ids()[0]
            time.sleep(.02)
            assert worker.run_job(job)["state"] == "succeeded"
        finally:
            worker_store.close()
        assert admin.get("/api/ops").json()["worker"]["state"] == "recent"
        extraction = admin.get(f"/api/ops/traces/{queued['trace_id']}").json()["spans"]
        processing = next(row for row in extraction if row["name"] == "worker.job")
        assert processing["parent_id"] == queued["span_id"] and processing["attributes"]["queue_ms"] >= 0
        request = next(trace for trace in initial["traces"] if trace["name"] == "turn.request")
        turn_spans = admin.get(f"/api/ops/traces/{request['trace_id']}").json()["spans"]
        reply = next(row for row in turn_spans if row["name"] == "turn.reply")
        assert reply["subject"] == subject_id(start["id"])
        assert "ここだけの合成本文です" not in str(turn_spans) and start["id"] not in str(turn_spans)
        assert other.get(f"/api/ops/traces/{request['trace_id']}").status_code == 404
        assert other.get("/api/ops").json()["sample_size"] == 0
        assert visitor.get("/api/ops").status_code == 401


def test_operator_scope_and_actions_are_read_only_and_facility_bound(postgres_dsn, monkeypatch):
    monkeypatch.setenv("RDP_OPS_ENABLED", "true")
    monkeypatch.setenv("RDP_JOB_WORKER", "external")
    with_store = PostgresStore(postgres_dsn)
    try:
        add_staff(with_store, "east", "east-admin")
        add_staff(with_store, "west", "west-admin")
    finally:
        with_store.close()
    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=True, public_origin="")
    with browsers(app) as (admin, visitor, other):
        login(admin, "east-admin")
        login(other, "west-admin")
        active = survey(admin, "青い部屋")
        secondary = survey(admin, "緑の部屋")
        unrelated = survey(other, "架空の別施設")
        empty = other.get("/api/ops?subject=" + subject_id("no matching session")).json()
        assert empty["state"] == "unobserved" and empty["usage"]["estimate_usd"] is None
        assert admin.get("/api/ops", params={"survey_id": unrelated["id"]}).status_code == 404

        started = visitor.post("/api/visitor/conversations", headers=VISITOR, json={"survey_id": active["id"]}).json()
        path = f"/api/visitor/conversations/{started['id']}"
        assert visitor.post(path + "/messages", headers=VISITOR, json={"text": "展示が見やすかったです。"}).is_success
        assert visitor.post(path + "/close", headers=VISITOR, json={}).status_code == 202
        ops = app.state.service.ops
        with ops.store.transaction() as conn:
            stamp = datetime.now(timezone.utc) - timedelta(minutes=6)
            conn.execute("UPDATE jobs SET updated_at=%s WHERE survey_id=%s", (stamp, active["id"]))
            conn.execute("INSERT INTO rdp_ops_heartbeat VALUES (%s, %s)", ("worker-external", time.time() - 400))
        with span("turn.request", sink=ops, facility="east", survey=active["id"], subject=started["id"]) as trace:
            event("provider.call", outcome="error", reason="timeout", reserved_usd=.4)
            trace.mark("error", reason="response_failed")
        with span("guidance", sink=ops, facility="east", survey=secondary["id"]) as trace:
            trace.mark("held", reason="no_evidence")
        with span("guidance", sink=ops, facility="east") as trace:
            trace.mark("error", reason="search_failed")
        created = admin.post("/api/knowledge", json={"facility_id": "east", "title": "期限切れの案内", "content": "架空資料です。",
            "status": "active", "effective_from": "2020-01-01", "effective_to": "2020-01-02"})
        assert created.is_success
        source = created.json()

        facility = admin.get("/api/ops").json()
        assert facility["data_mode"] == "demo" and facility["state"] == "attention"
        notices = {row["code"]: row for row in facility["alerts"]}
        assert set(notices) == {"documents_expired", "worker_unconfirmed"}
        history = {item["code"]: item for item in facility["history"]["incidents"]}
        assert set(history) == {"search_unavailable", "model_timeout"}
        expired, = facility["current"]["expired_sources"]["items"]
        assert (expired["source_id"], expired["revision_id"], expired["revision"], expired["version"]) == (source["source_id"], source["document_id"], source["revision"], source["version"])
        doc_page = admin.get("/api/ops/current/documents?hours=1").json()
        assert doc_page["total"] == 1 and doc_page["items"][0] == expired
        assert other.get("/api/ops/current/documents").json()["items"] == []
        assert "架空資料です。" not in str(doc_page)
        assert notices["documents_expired"]["destination"] == "knowledge" and notices["worker_unconfirmed"]["destination"] == "review"
        assert facility["worker"]["scope"] == "deployment" and facility["worker"]["state"] == "stale"
        assert facility["coverage"]["unscoped_spans"] == 1
        assert facility["usage"]["reserved_usd"] == .4 and facility["usage"]["estimate_usd"] is None
        selected = admin.get("/api/ops", params={"survey_id": active["id"], "subject": subject_id(started["id"])}).json()
        assert selected["scope"]["survey_id"] == active["id"]
        assert {row["code"] for row in selected["alerts"]} == {"worker_unconfirmed"}
        assert not selected["current"]["expired_sources"]["applicable"]
        assert all(row["survey_id"] == active["id"] for row in selected["traces"])
        assert any(row["state"] == "queued" and row["overdue_count"] == 1 for row in selected["queue"])
        error_path = "/api/ops/traces/" + history["model_timeout"]["trace_id"]
        assert admin.get(error_path, params={"survey_id": active["id"], "subject": subject_id(started["id"])}).is_success
        assert admin.get(error_path, params={"survey_id": secondary["id"]}).status_code == 404
        assert other.get(error_path).status_code == 404
        assert other.get("/api/ops/traces?status=failed&incident=model_timeout").json()["total"] == 0
        assert admin.get(error_path, params={"incident": "model_timeout", "status": "failed"}).is_success
        assert admin.get(error_path, params={"incident": "ledger_unavailable", "status": "failed"}).status_code == 404
        assert admin.get("/api/ops/traces?incident=wrong_code").status_code == 422
        assert admin.get("/api/ops", params={"survey_id": secondary["id"]}).json()["alerts"] == []

        updated = admin.put(f"/api/knowledge/{source['source_id']}", json={"expected_revision": source["revision"],
            "effective_to": "2020-01-03", "status": "active"})
        assert updated.is_success
        replacement, = admin.get("/api/ops/current/documents").json()["items"]
        assert replacement["revision_id"] != expired["revision_id"]
        assert replacement["revision"] == expired["revision"] + 1 and replacement["effective_to"] == "2020-01-03"

        # Pagination keeps the current inventory independent of the historical
        # time picker, and two jobs with one conversation are two job records.
        with ops.store.transaction() as conn:
            old = datetime.now(timezone.utc) - timedelta(hours=3)
            first = conn.execute("UPDATE jobs SET updated_at=%s WHERE survey_id=%s RETURNING id", (old, active["id"])).fetchone()["id"]
            second = "job_second_fixture"
            conn.execute("""INSERT INTO jobs (id, task, survey_id, schema_id, conversation_id, state, attempts,
                    origin, input_fingerprint, created_at, updated_at, body)
                SELECT %s, task, survey_id, schema_id, conversation_id, 'running', 1, origin,
                    input_fingerprint, created_at, updated_at, body || jsonb_build_object('lease_expires_at', %s::text)
                FROM jobs WHERE id=%s""", (second, old.isoformat(), first))
        filters = {"survey_id": active["id"], "subject": subject_id(started["id"]), "hours": 1, "page_size": 1}
        jobs_one = admin.get("/api/ops/current/jobs", params=filters).json()
        jobs_two = admin.get("/api/ops/current/jobs", params={**filters, "page": 2}).json()
        assert jobs_one["total"] == jobs_two["total"] == 2
        items = jobs_one["items"] + jobs_two["items"]
        assert {row["job_id"] for row in items} == {first, second}
        assert {row["conversation_id"] for row in items} == {started["id"]}
        assert {row["reason"] for row in items} == {"queued_overdue", "lease_expired"}
        assert jobs_one["oldest_waiting_seconds"] == jobs_two["oldest_waiting_seconds"] == pytest.approx(10800, abs=2)
        assert other.get("/api/ops/current/jobs", params=filters).status_code == 404
        assert other.get("/api/ops/current/jobs", params={"subject": subject_id(started["id"])}).json()["total"] == 0
        for view in ("usage", "history", "current"):
            assert other.get("/api/ops", params={"view": view, "survey_id": active["id"]}).status_code == 404
        usage = admin.get("/api/ops", params={"view": "usage", "survey_id": active["id"]}).json()
        assert usage["usage"]["requests"] == 1 and usage["usage"]["reserved_usd"] == .4
        assert usage["response_latency"]["count"] == 2
        assert admin.get("/api/ops", params={"view": "current", **filters}).json()["current"]["jobs"]["total"] == 2
        assert admin.get("/api/ops", params={"view": "history", **filters}).json()["history"]["incidents"][0]["code"] == "model_timeout"
        assert admin.get("/api/ops", params=filters).json()["current"]["jobs"]["total"] == 2
        with ops.store.transaction() as conn:
            conn.execute("UPDATE jobs SET state='succeeded' WHERE survey_id=%s", (active["id"],))
            conn.execute("UPDATE rdp_ops_heartbeat SET seen_at=%s WHERE component='worker-external'", (time.time(),))
        after = admin.get("/api/ops", params=filters).json()
        assert after["current"]["state"] == "clear" and after["current"]["jobs"]["total"] == 0
        assert after["history"]["incidents"][0]["code"] == "model_timeout"

        summary_request = {"survey_id": active["id"]}
        assert other.post("/api/results/generate", json=summary_request).status_code == 404
        assert admin.post("/api/results/generate", json=summary_request).status_code == 202
        (summary_queue,) = (row for row in ops.rows("east", survey=active["id"]) if row["name"] == "summary.queue")
        assert summary_queue["subject"] is None
        summary_path = f"/api/ops/traces/{summary_queue['trace_id']}"
        assert admin.get(summary_path, params=summary_request).is_success
        assert admin.get(summary_path, params={"survey_id": secondary["id"]}).status_code == 404
        assert admin.get(summary_path, params={"subject": subject_id(started["id"])}).status_code == 404
        assert other.get(summary_path).status_code == 404

        member = admin.post("/api/staff/accounts", json={"username": "east-reader", "password": PASSWORD,
            "display_name": "架空閲覧担当", "role": "viewer"})
        assert member.is_success
        login(visitor, "east-reader")
        assert visitor.get("/api/ops").status_code == 403
        assert not admin.post("/api/ops", json={}).is_success
