import os
import threading
from concurrent.futures import ThreadPoolExecutor
from time import time

import psycopg
import pytest

from backend.app.enrichment import InsightService
from backend.app.fixtures import FIXTURES
from backend.app.insights import InsightsService
from backend.app.knowledge import KnowledgeService
from backend.app.models import SummaryOutput
from backend.app.ops_current import current_jobs
from backend.app.pg_store import PostgresStore
from backend.app.providers import DemoProvider
from backend.app.results import ResultsService
from backend.app.service import Service, ServiceError
from backend.app.themes import ThemeService


@pytest.fixture
def pg_store(postgres_dsn):
    store = PostgresStore(postgres_dsn)
    try:
        yield store
    finally:
        store.close()


def project(store, title="架空の展望施設", **settings):
    service = Service(store, DemoProvider())
    survey = service.start_project({"title": title, "purpose": "来訪者の声を聞く", **settings})
    return service, survey


def collected(service, survey, index=0):
    conversation = service.create_conversation(survey["id"])
    for position, text in enumerate(FIXTURES[index]["messages"]):
        conversation = service.add_message(conversation["id"], text, f"fixture-{position}")
    return service.finish(conversation["id"])


def test_parallel_conversations_only_generate_the_current_summary(pg_store, monkeypatch):
    monkeypatch.setenv("RDP_OPS_ENABLED", "true")
    service, survey = project(pg_store, theme_profile="legacy_park")
    summary_inputs = []
    original = service.provider.summarize

    def summarize(payload):
        summary_inputs.append(payload["coverage"]["eligible"])
        return original(payload)

    monkeypatch.setattr(service.provider, "summarize", summarize)

    conversation_ids = []
    for _ in range(6):
        conversation = service.create_conversation(survey["id"])
        service.add_message(conversation["id"], FIXTURES[0]["messages"][0], "fixture")
        conversation_ids.append(conversation["id"])

    with ThreadPoolExecutor(max_workers=6) as visitors:
        extraction_ids = [closed["processing_job_id"] for closed in visitors.map(service.close, conversation_ids)]
    assert set(service.pending_job_ids()) == set(extraction_ids)
    for job_id in service.pending_job_ids():
        assert service.run_job(job_id)["state"] == "succeeded"
    summary_ids = service.pending_job_ids()
    assert len(summary_ids) == 6
    summaries = [service.run_job(job_id) for job_id in summary_ids]
    assert sum(job["state"] == "succeeded" for job in summaries) == 1
    skipped = [job for job in summaries if job.get("skip_reason") == "summary_source_changed"]
    assert len(skipped) == 5 and all(not job["retryable"] for job in skipped)
    assert summary_inputs == [ResultsService(pg_store).summary(survey["id"])["counts"]["included"]]

    facility_id, survey_id, as_of = survey["facility_id"], survey["id"], time()
    with pg_store.connection() as conn:
        traces = conn.execute("""SELECT name, outcome, attributes::jsonb AS attributes FROM rdp_ops_spans
                              WHERE survey_id=%s""", (survey_id,)).fetchall()
        assert sum(row["name"] == "summary.generate" for row in traces) == 1
        assert sum(row["name"] == "worker.job" and row["outcome"] == "skipped"
                   and row["attributes"].get("reason") == "summary_source_changed" for row in traces) == 5
        assert current_jobs(conn, facility_id, as_of, enabled=True, survey=survey_id)["total"] == 0
        queue = service.ops.queue(conn, facility_id, as_of - 60, as_of, survey=survey_id)
        assert {row["state"]: row["count"] for row in queue if row["task"] == "summary"} == {"skipped": 5, "succeeded": 1}


def test_worker_only_abandons_idle_visitor_conversations_without_live_work(pg_store, monkeypatch):
    service, survey = project(pg_store)
    stale = service.create_conversation(survey["id"])
    stale = service.add_message(stale["id"], "展望台から景色が見えました。", "idle-test")
    live_session = service.create_conversation(survey["id"])
    replying = service.create_conversation(survey["id"])
    replying = service.add_message(replying["id"], "売店はどこですか。", "running-test")
    fresh = service.create_conversation(survey["id"])
    with pg_store.transaction() as conn:
        for conversation in (stale, live_session, replying):
            stored = pg_store.get(conn, "conversation", conversation["id"])
            stored["updated_at"] = "2000-01-01T00:00:00+00:00"
            if conversation is replying:
                visitor = next(message for message in stored["messages"] if message["role"] == "user")
                visitor.update(reply_state="running", reply_owner_pid=os.getpid(),
                               reply_lease_expires_at="2099-01-01T00:00:00+00:00")
            pg_store.put(conn, "conversation", stored)
        conn.execute("INSERT INTO visitor_sessions (token_digest, conversation_id, expires_at) "
                     "VALUES (%s, %s, now() + interval '1 hour')", (bytes(32), live_session["id"]))

    def unexpected_write():
        pytest.fail("An idle scheduler must not take the write lock")

    with monkeypatch.context() as patch:
        patch.setattr(pg_store, "transaction", unexpected_write)
        assert service.pending_job_ids() == []
        service.recover_interrupted()

    assert service.expire_idle_visitor_sessions() == 1
    expired = service.get_conversation(stale["id"])
    assert expired["status"] == "abandoned"
    assert expired["processing_status"] == "not_started"
    assert expired["messages"] == stale["messages"]
    assert all(service.get_conversation(row["id"])["status"] == "active" for row in (live_session, replying, fresh))
    assert service.expire_idle_visitor_sessions() == 0
    assert service.jobs() == []


def test_postgres_conversation_to_grounded_review_and_case(pg_store, postgres_dsn):
    store = pg_store
    service, survey = project(store, theme_profile="legacy_park")
    result = collected(service, survey)
    assert result["status"] == "completed"
    assert len(result["candidates"]) == 3
    clean = next(candidate for candidate in result["candidates"] if candidate["category"] == "清掃")
    source = next(message for message in result["messages"] if message["role"] == "user")
    assert clean["evidence"][0]["quote"] in source["text"]

    digest = ResultsService(store).summary(survey["id"])
    assert digest["counts"]["opinions"] == 3
    assert digest["counts"]["unreviewed"] == 3
    assert ThemeService(store).refresh(survey["id"])["themes"]
    insight = InsightService(store, service.provider)
    assert insight.run(insight.enqueue(survey["id"])["id"])["state"] == "succeeded"

    issue = InsightsService(store).create_issue({"candidate_ids": [clean["id"]], "title": "展望台の清掃"})
    revision = service.review(clean["id"], {"status": "confirmed", "location": "展望台の東側",
                                           "expected_revision": 1, "note": "表示を具体化"})
    assert revision["revision"] == 2
    assert revision["ai_proposal"]["location"] == clean["location"]
    assert revision["history"][0]["before"]["location"] == clean["location"]

    # Reconstruct from fresh PostgreSQL connections and the normalized rows.
    restarted = PostgresStore(postgres_dsn)
    try:
        restored = Service(restarted, DemoProvider()).get_conversation(result["id"])
        assert restored["messages"] == result["messages"]
        with restarted.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM candidate_evidence WHERE message_id=%s", (source["id"],)).fetchone()["n"] == 3
            assert conn.execute("SELECT COUNT(*) AS n FROM issue_candidates WHERE issue_id=%s", (issue["id"],)).fetchone()["n"] == 1
            assert conn.execute("SELECT COUNT(*) AS n FROM candidate_reviews WHERE candidate_id=%s", (clean["id"],)).fetchone()["n"] == 1
            assert conn.execute("SELECT COUNT(*) AS n FROM summary_sources WHERE candidate_id=%s", (clean["id"],)).fetchone()["n"] >= 1
            assert conn.execute("SELECT current_setting('TimeZone') AS value").fetchone()["value"] == "UTC"
    finally:
        restarted.close()


def test_postgres_writer_races_and_idempotent_replay(pg_store):
    store = pg_store
    service, survey = project(store)
    conversation = service.create_conversation(survey["id"])
    body = FIXTURES[0]["messages"][0]
    wait = threading.Barrier(2)

    def write_same_message():
        wait.wait(timeout=5)
        return service.add_message(conversation["id"], body, "same-request")

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = [workers.submit(write_same_message) for _ in range(2)]
        for result in pending:
            assert result.result(timeout=12)["id"] == conversation["id"]
    with store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM conversation_messages WHERE conversation_id=%s AND role='user'",
                            (conversation["id"],)).fetchone()["n"] == 1

    candidate = service.finish(conversation["id"])["candidates"][0]
    wait = threading.Barrier(2)

    def edit(location):
        wait.wait(timeout=5)
        try:
            return service.review(candidate["id"], {"status": "pending", "location": location, "expected_revision": 1})
        except ServiceError as error:
            return error.status

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(edit, ["北", "南"]))
    assert outcomes.count(409) == 1
    winner = next(outcome for outcome in outcomes if isinstance(outcome, dict))
    with store.connection() as conn:
        saved = store.get(conn, "candidate", candidate["id"])
        assert saved["revision"] == 2
        assert saved["location"] == winner["location"]
        assert len(saved["history"]) == 1

    issues = InsightsService(store)
    issue = issues.create_issue({"candidate_ids": [candidate["id"]], "title": "改善を検討"})
    wait = threading.Barrier(2)

    def edit_issue(change):
        wait.wait(timeout=5)
        try:
            return issues.update_issue(issue["id"], {**change, "expected_revision": 1})
        except ServiceError as error:
            return error.status

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(edit_issue, [{"note": "現地を確認する"}, {"status": "investigating"}]))
    assert outcomes.count(409) == 1
    saved_issue = issues.get_issue(issue["id"])
    winner = next(outcome for outcome in outcomes if isinstance(outcome, dict))
    assert saved_issue["revision"] == 2
    assert saved_issue["status"] == winner["status"]
    assert saved_issue["note"] == winner["note"]
    assert len(saved_issue["history"]) == 2


def test_postgres_relationships_reject_bad_scope_and_preserve_quarantine(pg_store):
    store = pg_store
    service, one = project(store)
    _, two = project(store, "別の架空の施設")
    first = collected(service, one)
    second = collected(service, two)
    candidate = first["candidates"][0]
    foreign_message = next(message for message in second["messages"] if message["role"] == "user")
    assistant = first["messages"][0]

    with pytest.raises(psycopg.errors.ForeignKeyViolation), store.transaction() as conn:
        conn.execute("UPDATE conversations SET schema_id=%s WHERE id=%s", (two["active_schema_id"], first["id"]))

    # SQL cannot relink evidence to a different conversation or an assistant.
    for invalid in [foreign_message, assistant]:
        with pytest.raises(psycopg.errors.ForeignKeyViolation), store.transaction() as conn:
            conn.execute("UPDATE candidate_evidence SET message_id=%s, claimed_message_id=%s WHERE candidate_id=%s",
                         (invalid["id"], invalid["id"], candidate["id"]))

    wrong = {"message_id": foreign_message["id"], "quote": "別会話からの引用"}
    candidate.update(evidence=[wrong], aggregation_status="held")
    with store.transaction() as conn:
        store.put(conn, "candidate", candidate)
    with store.connection() as conn:
        row = conn.execute("SELECT message_id FROM candidate_evidence WHERE candidate_id=%s", (candidate["id"],)).fetchone()
        assert row["message_id"] is None
        assert store.get(conn, "candidate", candidate["id"])["evidence"] == [wrong]

    # A failure after writing a valid row rolls back the whole unit.
    with pytest.raises(psycopg.errors.ForeignKeyViolation), store.transaction() as conn:
        store.put(conn, "facility", {"id": "temporary", "title": "未保存の施設"})
        conn.execute("UPDATE surveys SET facility_id='absent' WHERE id=%s", (one["id"],))
    with store.connection() as conn:
        assert store.get(conn, "facility", "temporary") is None
        assert store.get(conn, "survey", one["id"])["facility_id"] == one["facility_id"]


def test_postgres_knowledge_revision_and_search(pg_store):
    store = pg_store
    _, first = project(store)
    _, second = project(store, "別の架空の施設")
    knowledge = KnowledgeService(store)
    values = {"title": "休憩場所の案内", "content": "休憩できるベンチは中央にあります。", "status": "active",
              "effective_from": "2020-01-01", "external_id": "rest", "fictional": True}
    created = knowledge.create({"facility_id": first["facility_id"], **values})
    knowledge.create({"facility_id": second["facility_id"], **values, "content": "休憩できるベンチは南側にあります。"})
    source_id = created["source_id"]
    wait = threading.Barrier(2)

    def edit_source(place):
        wait.wait(timeout=5)
        try:
            return knowledge.update(source_id, {"expected_revision": 1, "content": f"休憩できるベンチは{place}にあります。", "status": "active"})
        except ServiceError as error:
            return error.status

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(edit_source, ["入口", "北棟"]))
    assert outcomes.count(409) == 1
    winner = next(outcome for outcome in outcomes if isinstance(outcome, dict))
    with pytest.raises(ServiceError) as stale:
        knowledge.update(source_id, {"expected_revision": 1, "content": "古い修正"})
    assert stale.value.status == 409
    results = knowledge.search(first["facility_id"], "休憩できる場所はありますか？")["results"]
    assert len(results) == 1
    assert winner["content"] == results[0]["excerpt"]
    assert "南側" not in results[0]["excerpt"]
    assert results[0]["revision"] == 2
    with store.connection() as conn:
        assert [row["version"] for row in store.select(conn, "knowledge_version", source_id=source_id)] == [1, 2]

@pytest.mark.parametrize("external_worker", [False, True])
def test_postgres_interrupted_extraction_keeps_original_until_explicit_retry(pg_store, postgres_dsn, external_worker):
    service, survey = project(pg_store)
    existing = collected(service, survey)
    reviewed = existing["candidates"][0]
    source = FIXTURES[0]["messages"][0]
    conversation = service.create_conversation(survey["id"])
    saved = service.add_message(conversation["id"], source, "retry-safe-message")
    job_id = service.close(conversation["id"])["processing_job_id"]
    assert service.close(conversation["id"])["processing_job_id"] == job_id

    with pg_store.transaction() as conn:
        job = pg_store.get(conn, "job", job_id)
        job.update(state="running", attempts=1, owner_pid=-1, lease_expires_at="2099-01-01T00:00:00+00:00")
        pg_store.put(conn, "job", job)

    reopened = PostgresStore(postgres_dsn)
    try:
        worker = Service(reopened, DemoProvider(), external_worker=external_worker)
        if external_worker:
            worker.recover_interrupted()
            with reopened.transaction() as conn:
                job = reopened.get(conn, "job", job_id)
                assert job["state"] == "running"
                job["lease_expires_at"] = "2000-01-01T00:00:00+00:00"
                reopened.put(conn, "job", job)
        worker.recover_interrupted()
        with reopened.connection() as conn:
            assert reopened.get(conn, "job", job_id)["state"] == "failed"
            assert reopened.select(conn, "candidate", conversation_id=conversation["id"]) == []
        restored = worker.get_conversation(conversation["id"])
        assert restored["messages"] == saved["messages"]
        assert restored["processing_status"] == "failed"

        worker.retry_job(job_id)
        corrected = worker.review(reviewed["id"], {
            "status": "confirmed", "expected_revision": reviewed["revision"],
            "summary": "既存の声を職員が訂正", "note": "原文を確認",
        })
        succeeded = worker.run_job(job_id)
        assert succeeded["state"] == "succeeded" and succeeded["attempts"] == 2
        assert worker.run_job(job_id)["candidate_ids"] == succeeded["candidate_ids"]
        assert next(item for item in worker.candidates(survey["id"]) if item["id"] == reviewed["id"]) == corrected
    finally:
        reopened.close()


@pytest.mark.parametrize("task", ["extraction", "summary"])
@pytest.mark.parametrize("late_error", [False, True])
@pytest.mark.parametrize("recover_before_return", [False, True])
def test_postgres_expired_worker_cannot_publish_or_fail_a_job(pg_store, postgres_dsn, task, late_error, recover_before_return):
    class PausedProvider(DemoProvider):
        def __init__(self):
            self.entered = threading.Event()
            self.release = threading.Event()
            self.calls = 0

        def pause_first_call(self):
            self.calls += 1
            if self.calls == 1:
                self.entered.set()
                if not self.release.wait(10):
                    raise RuntimeError("test did not release the provider")
                if late_error:
                    raise ValueError("synthetic late failure")

        def extract(self, *args):
            if task == "extraction":
                self.pause_first_call()
            return super().extract(*args)

        def summarize(self, payload):
            if task == "summary":
                self.pause_first_call()
            return super().summarize(payload)

    provider = PausedProvider()
    primary = Service(pg_store, provider, external_worker=True)
    survey = primary.start_project({"title": "架空の施設", "purpose": "来訪者の声を聞く"})
    conversation = primary.create_conversation(survey["id"])
    for index, line in enumerate(FIXTURES[0]["messages"]):
        primary.add_message(conversation["id"], line, f"lease-{index}")
    original = primary.get_conversation(conversation["id"])["messages"]
    job_id = primary.close(conversation["id"])["processing_job_id"]
    if task == "summary":
        assert primary.run_job(job_id)["state"] == "succeeded"
        job_id = InsightService(pg_store, provider).enqueue(survey["id"])["id"]

    second_store = PostgresStore(postgres_dsn)
    try:
        other = Service(second_store, provider, external_worker=True)

        def recover_and_retry():
            other.recover_interrupted()
            with second_store.connection() as conn:
                assert second_store.get(conn, "job", job_id)["state"] == "failed"
            assert other.retry_job(job_id)["state"] == "queued"

        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(primary.run_job, job_id)
            try:
                assert provider.entered.wait(5)
                assert other.run_job(job_id)["state"] == "running" and provider.calls == 1
                with second_store.transaction() as conn:
                    job = second_store.get(conn, "job", job_id)
                    job["lease_expires_at"] = "2000-01-01T00:00:00+00:00"
                    second_store.put(conn, "job", job)
                if recover_before_return:
                    recover_and_retry()
            finally:
                provider.release.set()
            assert first.result(timeout=8)["state"] == ("queued" if recover_before_return else "running")
        with second_store.connection() as conn:
            if task == "extraction":
                assert not second_store.select(conn, "candidate", conversation_id=conversation["id"])
            else:
                assert second_store.get(conn, "insight_revision", job_id) is None
        if not recover_before_return:
            recover_and_retry()
        saved = other.run_job(job_id)
        assert saved["state"] == "succeeded" and saved["attempts"] == 2
        assert other.run_job(job_id)["state"] == "succeeded" and provider.calls == 2
        assert other.get_conversation(conversation["id"])["messages"] == original
    finally:
        second_store.close()


@pytest.mark.parametrize("intervening_change", ["candidate", "topic_catalog", "expired_replay_lease"])
def test_postgres_replay_checks_source_again_before_writing_any_relations(pg_store, monkeypatch, intervening_change):
    class RelatedProvider(DemoProvider):
        proposal = None
        calls = 0

        def summarize(self, payload):
            self.calls += 1
            return {**super().summarize(payload), "topic_relations": [self.proposal]}

    _, survey = project(pg_store)
    provider = RelatedProvider()
    service = Service(pg_store, provider)
    completed = collected(service, survey)
    ids = [candidate["id"] for candidate in completed["candidates"][:2]]
    themes = ThemeService(pg_store)
    old, target = themes.apply_relations(themes.snapshot(survey["id"]), [
        {"label": label, "observation_ids": ids, "reason": "関連を比較"} for label in ("以前の関連候補", "新しい関連候補")
    ], provider.task_metadata("summary"))
    old_id, target_id = old["canonical_topic_id"], target["canonical_topic_id"]
    provider.proposal = {"label": "両方の候補を比較", "observation_ids": ids, "reason": "関連を比較",
                         "canonical_topic_id": target_id, "alias_topic_ids": [old_id]}
    insights = InsightService(pg_store, provider)
    job = insights.enqueue(survey["id"])
    apply = ThemeService.apply_relations

    def unavailable(*args, **kwargs):
        apply(*args, **kwargs)
        raise RuntimeError("synthetic projection failure")

    monkeypatch.setattr(ThemeService, "apply_relations", unavailable)
    assert insights.run(job["id"])["postprocessing_status"] == "failed"
    with pg_store.connection() as conn:
        assert pg_store.get(conn, "theme_alias", old_id) is None
        assert pg_store.get(conn, "theme_relation", target_id)["revision"] == 1
    monkeypatch.setattr(ThemeService, "apply_relations", apply)
    validate = SummaryOutput.model_validate

    def revise_during_validation(value):
        result = validate(value)
        if intervening_change == "candidate":
            service.review(ids[0], {"status": "confirmed", "expected_revision": 1, "note": "原文を再確認"})
        elif intervening_change == "topic_catalog":
            themes.apply_relations(themes.snapshot(survey["id"]), [{
                "label": old["label"], "observation_ids": ids, "canonical_topic_id": old_id,
                "reason": "新しい比較結果",
            }], provider.task_metadata("summary"))
        else:
            with pg_store.transaction() as conn:
                replay = pg_store.get(conn, "job", job["id"])
                replay["postprocessing_lease_expires_at"] = "2000-01-01T00:00:00+00:00"
                pg_store.put(conn, "job", replay)
        return result

    monkeypatch.setattr(SummaryOutput, "model_validate", revise_during_validation)
    expected = "running" if intervening_change == "expired_replay_lease" else "stale"
    if intervening_change == "expired_replay_lease":
        assert insights.replay_relations(job["id"])["postprocessing_status"] == expected
    else:
        with pytest.raises(ServiceError) as stale:
            insights.replay_relations(job["id"])
        assert stale.value.status == 409
    assert provider.calls == 1
    with pg_store.connection() as conn:
        assert pg_store.get(conn, "theme_alias", old_id) is None
        assert pg_store.get(conn, "theme_relation", target_id)["revision"] == 1
        assert pg_store.get(conn, "job", job["id"])["postprocessing_status"] == expected
        assert pg_store.get(conn, "candidate", ids[0])["revision"] == (2 if intervening_change == "candidate" else 1)
        assert pg_store.get(conn, "theme_relation", old_id)["revision"] == (2 if intervening_change == "topic_catalog" else 1)
    if intervening_change == "expired_replay_lease":
        assert insights.view(survey["id"])["postprocessing_status"] == "failed"
        monkeypatch.setattr(SummaryOutput, "model_validate", validate)
        assert insights.replay_relations(job["id"])["postprocessing_status"] == "succeeded"
        assert provider.calls == 1
