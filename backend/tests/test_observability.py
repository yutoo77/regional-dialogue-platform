import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from backend.app.fixtures import DEMO_SCHEMA
from backend.app.main import create_app
from backend.app.ops_overview import read_overview, read_trace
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
    assert [alert["code"] for alert in overview["alerts"]] == ["budget_exhausted"]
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


def test_terminal_failure_remains_actionable_without_claiming_a_model_cause(tmp_path):
    ops = Diagnostics(Store(tmp_path / "ops.sqlite3"), data_mode="llm")
    with span("turn.request", sink=ops, facility="fiction", subject="visitor") as trace:
        trace.mark("error", reason="response_failed")
    result = read_overview(ops, "fiction", hours=1, survey=None, subject=None, data_mode="demo", worker_mode="external")
    assert result["state"] == "attention"
    assert result["coverage"]["data_modes"]["llm"] == 1 and result["data_mode"] == "demo"
    assert result["alerts"] == [{"code": "processing_failed", "severity": "error", "destination": "review", "count": 1,
                                    "trace_id": result["traces"][0]["trace_id"]}]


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
        assert admin.post("/api/knowledge", json={"facility_id": "east", "title": "期限切れの案内", "content": "架空資料です。",
            "status": "active", "effective_from": "2020-01-01", "effective_to": "2020-01-02"}).is_success

        facility = admin.get("/api/ops").json()
        assert facility["data_mode"] == "demo" and facility["state"] == "attention"
        notices = {row["code"]: row for row in facility["alerts"]}
        assert {"documents_expired", "search_unavailable", "worker_unconfirmed", "model_unavailable"} <= notices.keys()
        assert notices["documents_expired"]["destination"] == "knowledge" and notices["worker_unconfirmed"]["destination"] == "review"
        assert facility["worker"]["scope"] == "deployment" and facility["worker"]["state"] == "stale"
        assert facility["coverage"]["unscoped_spans"] == 1
        assert facility["usage"]["reserved_usd"] == .4 and facility["usage"]["estimate_usd"] is None
        selected = admin.get("/api/ops", params={"survey_id": active["id"], "subject": subject_id(started["id"])}).json()
        assert selected["scope"]["survey_id"] == active["id"]
        assert {row["code"] for row in selected["alerts"]} == {"worker_unconfirmed", "model_unavailable"}
        assert all(row["survey_id"] == active["id"] for row in selected["traces"])
        assert any(row["state"] == "queued" and row["overdue_count"] == 1 for row in selected["queue"])
        error_path = "/api/ops/traces/" + notices["model_unavailable"]["trace_id"]
        assert admin.get(error_path, params={"survey_id": active["id"], "subject": subject_id(started["id"])}).is_success
        assert admin.get(error_path, params={"survey_id": secondary["id"]}).status_code == 404
        assert other.get(error_path).status_code == 404
        assert admin.get("/api/ops", params={"survey_id": secondary["id"]}).json()["alerts"] == []

        member = admin.post("/api/staff/accounts", json={"username": "east-reader", "password": PASSWORD,
            "display_name": "架空閲覧担当", "role": "viewer"})
        assert member.is_success
        login(visitor, "east-reader")
        assert visitor.get("/api/ops").status_code == 403
        assert not admin.post("/api/ops", json={}).is_success
