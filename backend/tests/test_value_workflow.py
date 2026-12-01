"""Value path and irreversible boundaries, using fictional providers only."""
from copy import deepcopy
import time
from threading import Thread, Event

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.providers import DemoProvider, ProviderError
from backend.app.service import Service
from backend.app.store import Store


class CountingProvider(DemoProvider):
    def __init__(self):
        self.extractions = 0
        self.replies = 0
        self.fail_reply = False
        self.fail_extract = False

    def reply(self, *args):
        self.replies += 1
        if self.fail_reply:
            raise ProviderError("fictional response failure")
        return super().reply(*args)

    def extract(self, *args):
        self.extractions += 1
        if self.fail_extract:
            raise ProviderError("fictional extraction failure")
        return super().extract(*args)


def prepare(service, fixture="event_attributes"):
    from backend.app.fixtures import public_fixtures
    survey = service.start_project({"title": "架空・施設の声", "purpose": "休憩場所と案内の良い点・困りごとを知る"})
    conversation = service.create_conversation(survey["id"])
    example = next(item for item in public_fixtures() if item["id"] == fixture)
    for index, text in enumerate(example["messages"]):
        conversation = service.add_message(conversation["id"], text, f"fixture-{index}")
    return survey, conversation


def test_purpose_to_automatic_digest_with_zero_approval_and_linked_event_attributes(tmp_path):
    provider = CountingProvider()
    with TestClient(create_app(db_path=tmp_path / "app.sqlite3", provider=provider)) as api:
        survey = api.post("/api/projects/start", json={"title": "架空・展望施設", "purpose": "良かった点と清掃への声を知る"}).json()
        assert survey["schemas"][0]["status"] == "active"
        assert survey["schemas"][0]["activated_by"] == "system"
        assert "confirmed_at" not in survey["schemas"][0]
        conversation = api.post("/api/conversations", json={"survey_id": survey["id"]}).json()
        example = next(f for f in api.get("/api/demo/fixtures").json() if f["id"] == "event_attributes")
        for index, text in enumerate(example["messages"]):
            first = api.post(f"/api/conversations/{conversation['id']}/messages", json={"text": text, "client_message_id": f"send-{index}"})
            assert first.status_code == 200
            duplicate = api.post(f"/api/conversations/{conversation['id']}/messages", json={"text": text, "client_message_id": f"send-{index}"})
            assert duplicate.json()["messages"] == first.json()["messages"]
        closed = api.post(f"/api/conversations/{conversation['id']}/close").json()
        assert closed["status"] == "closed"
        same = api.post(f"/api/conversations/{conversation['id']}/close").json()
        assert same["processing_job_id"] == closed["processing_job_id"]
        for _ in range(100):
            result = api.get(f"/api/results?survey_id={survey['id']}").json()
            if result["counts"]["included"]:
                break
            time.sleep(.02)
        assert result["counts"]["included"] >= 1
        assert result["counts"]["unreviewed"] == result["counts"]["included"]
        candidates = api.get(f"/api/candidates?survey_id={survey['id']}").json()
        assert all(c["status"] == "pending" and not c["history"] for c in candidates)
        report = next(c for c in candidates if c.get("attributes"))
        attributes = {a["name"]: a for a in report["attributes"]}
        assert any(a["value"] == 3 and a["approximate"] and "くらい" in a["raw_text"] for a in attributes.values())
        assert any("9時頃" in a["raw_text"] for a in attributes.values())
        assert result["topics"][0]["representative_quotes"]
        assert provider.extractions == 1
        before = result["version"]
        assert api.get(f"/api/results?survey_id={survey['id']}").json()["version"] == before


def test_failed_reply_keeps_receipt_and_retry_is_explicit_and_idempotent(tmp_path):
    provider = CountingProvider()
    service = Service(Store(tmp_path / "app.sqlite3"), provider)
    survey = service.start_project({"title": "架空", "purpose": "体験を知る"})
    conversation = service.create_conversation(survey["id"])
    provider.fail_reply = True
    received = service.add_message(conversation["id"], "景色がきれいでした", "same-submission")
    user = received["messages"][-1]
    assert user["text"] == "景色がきれいでした" and user["reply_state"] == "failed"
    service.add_message(conversation["id"], user["text"], "same-submission")
    assert provider.replies == 1
    provider.fail_reply = False
    recovered = service.retry_reply(conversation["id"], user["id"])
    assert sum(m["role"] == "user" for m in recovered["messages"]) == 1
    assert recovered["messages"][-1]["role"] == "assistant"
    assert recovered["messages"][-1]["in_reply_to"] == user["id"]
    assert recovered["messages"][-2]["reply_state"] == "succeeded"


def test_retry_of_an_earlier_failed_turn_keeps_later_reply_and_receipts(tmp_path):
    class EchoProvider(CountingProvider):
        def reply(self, survey, schema, messages):
            super().reply(survey, schema, messages)
            latest = next(message for message in reversed(messages) if message["role"] == "user")
            return {"text": "架空の返答：" + latest["text"]}

    provider = EchoProvider()
    with TestClient(create_app(db_path=tmp_path / "retry.sqlite3", ai_mode="demo", provider=provider)) as api:
        survey = api.post("/api/projects/start", json={"title": "架空施設", "purpose": "来訪体験を知る"}).json()
        conversation = api.post("/api/conversations", json={"survey_id": survey["id"]}).json()
        conversation_url = f"/api/conversations/{conversation['id']}"
        messages_url = f"{conversation_url}/messages"
        first_input = {"text": "景色がきれいでした", "client_message_id": "first-turn"}
        provider.fail_reply = True
        failed = api.post(messages_url, json=first_input).json()["messages"][-1]
        assert failed["reply_state"] == "failed"

        provider.fail_reply = False
        later_input = {"text": "休憩できてよかったです", "client_message_id": "later-turn"}
        later = api.post(messages_url, json=later_input).json()
        assert later["messages"][-1]["text"] == "架空の返答：" + later_input["text"]
        assert api.post(messages_url, json=first_input).json() == later

        retry = api.post(f"{messages_url}/{failed['id']}/retry")
        assert retry.status_code == 409, retry.text
        assert provider.replies == 2
        assert api.get(conversation_url).json() == later


def test_failed_processing_is_distinct_from_zero_and_retries_do_not_duplicate_or_replace_edits(tmp_path):
    from backend.app.results import ResultsService
    provider = CountingProvider()
    service = Service(Store(tmp_path / "app.sqlite3"), provider)
    survey, conversation = prepare(service)
    closed = service.close(conversation["id"])
    provider.fail_extract = True
    failed = service.run_job(closed["processing_job_id"])
    assert failed["state"] == "failed"
    result = ResultsService(service.store).summary(survey["id"])
    assert result["counts"]["processing_failed"] == 1
    assert "まだ整理できていない" in result["headline"]
    provider.fail_extract = False
    service.retry_job(failed["id"])
    service.run_job(failed["id"])
    candidate = service.candidates(survey_id=survey["id"])[0]
    ai = deepcopy(candidate["ai_proposal"])
    edited = service.review(candidate["id"], {"status": "pending", "summary": "架空・原文に基づき清掃対象を訂正", "expected_revision": 1})
    assert edited["human_review"] == "edited"
    assert service.run_job(failed["id"])["state"] == "succeeded"
    assert provider.extractions == 2
    assert service.candidates(survey_id=survey["id"])[0]["summary"] == edited["summary"]
    assert service.candidates(survey_id=survey["id"])[0]["ai_proposal"] == ai
    excluded = service.review(candidate["id"], {"status": "rejected", "expected_revision": 2})
    current = ResultsService(service.store).summary(survey["id"])
    assert candidate["id"] not in {source["candidate_id"] for source in current["sources"]}
    assert all(candidate["id"] not in claim["candidate_ids"] for claim in current["claims"])
    assert excluded["human_review"] == "excluded"
    with service.store.connection() as conn:
        previous = service.store.select(conn, "summary_revision", survey_id=survey["id"])
        assert len(previous) >= 2
        assert any(candidate["id"] in {s["candidate_id"] for s in version["sources"]} for version in previous)


def test_only_one_worker_can_claim_one_job(tmp_path):
    class Blocking(CountingProvider):
        started = Event()
        release = Event()

        def extract(self, *args):
            self.started.set()
            self.release.wait(5)
            return super().extract(*args)
    provider = Blocking()
    service = Service(Store(tmp_path / "app.sqlite3"), provider)
    _, conversation = prepare(service)
    job = service.close(conversation["id"])["processing_job_id"]
    thread = Thread(target=service.run_job, args=(job,))
    thread.start()
    assert provider.started.wait(2)
    assert service.run_job(job)["state"] == "running"
    provider.release.set()
    thread.join(5)
    assert provider.extractions == 1


def test_builtin_fallback_and_dead_worker_recovery_are_explicit(tmp_path):
    class Unavailable(CountingProvider):
        def propose_schema(self, survey):
            raise ProviderError("fictional configuration failure")
    service = Service(Store(tmp_path / "app.sqlite3"), Unavailable())
    survey = service.start_project({"title": "架空", "purpose": "施設で困ったことを知る"})
    assert survey["setup"]["origin"] == "builtin_fallback" and survey["setup"]["state"] == "fallback"
    conversation = service.create_conversation(survey["id"])
    service.add_message(conversation["id"], "特になし", "receipt")
    closed = service.close(conversation["id"])
    with service.store.transaction() as conn:
        job = service.store.get(conn, "job", closed["processing_job_id"])
        job.update(state="running", owner_pid=99999999, attempts=1)
        service.store.put(conn, "job", job)
    service.recover_interrupted()
    restored = service.jobs()[0]
    assert restored["state"] == "failed" and restored["retryable"]
    assert "自動再送していません" in restored["error"]
    assert service.get_conversation(conversation["id"])["messages"][-2]["role"] == "user"


def test_setup_receipt_id_reuses_preparation_without_more_generation(tmp_path):
    class SetupCounter(CountingProvider):
        setups = 0
        def propose_schema(self, survey):
            self.setups += 1
            return super().propose_schema(survey)
    provider = SetupCounter()
    service = Service(Store(tmp_path / "app.sqlite3"), provider)
    data = {"title": "架空", "purpose": "施設の声を知る", "client_request_id": "same-purpose-receipt"}
    one = service.start_project(data)
    again = service.start_project(data)
    assert one["id"] == again["id"] and one["active_schema_id"] == again["active_schema_id"]
    assert provider.setups == 1 and len(service.list_surveys()) == 1


def test_web_llm_automation_requires_persistent_budget_before_any_generation(tmp_path, monkeypatch):
    from backend.app.providers import LLMProvider
    for name in ("LLM_REQUEST_LIMIT", "LLM_BUDGET_USD"):
        monkeypatch.delenv(name, raising=False)
    provider = LLMProvider()
    assert provider.allowance is None
    with TestClient(create_app(db_path=tmp_path / "app.sqlite3", ai_mode="llm", provider=provider)) as api:
        assert api.get("/api/health").json()["generation_enabled"] is False
        response = api.post("/api/projects/start", json={"title": "架空", "purpose": "施設の声を知る"})
        assert response.status_code == 503 and "送信していません" in response.json()["detail"]


def test_prepare_project_before_activation_preserves_draft_and_receipt(tmp_path):
    class SetupCounter(CountingProvider):
        setups = 0

        def propose_schema(self, survey):
            self.setups += 1
            return {
                "fields": [{"id": "experience", "label": "鑑賞体験", "type": "string"}],
                "categories": ["展示", "解説", "その他"],
            }

    provider = SetupCounter()
    with TestClient(create_app(db_path=tmp_path / "review.sqlite3", ai_mode="demo", provider=provider)) as api:
        data = {"title": "架空展示館", "purpose": "展示の感想を聞く", "client_request_id": "review-only",
                "review_before_activation": True}
        response = api.post("/api/projects/start", json=data)
        assert response.status_code == 201
        survey = response.json()
        schema = survey["schemas"][0]
        assert not survey["active_schema_id"]
        assert survey["setup"]["state"] == "awaiting_review"
        assert schema["status"] == "draft" and "activated_by" not in schema
        assert schema["categories"] == ["展示", "解説", "その他"]
        assert api.post("/api/projects/start", json=data).json()["id"] == survey["id"]
        automatic = {**data, "review_before_activation": False}
        assert api.post("/api/projects/start", json=automatic).status_code == 409
        assert api.post("/api/conversations", json={"survey_id": survey["id"]}).status_code == 409
        confirmed = api.post(f"/api/schemas/{schema['id']}/confirm")
        assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed"
        assert api.post("/api/projects/start", json=data).json()["setup"]["activated_by"] == "staff"
        conversation = api.post("/api/conversations", json={"survey_id": survey["id"]})
        assert conversation.status_code == 201 and conversation.json()["schema_id"] == schema["id"]
        assert provider.setups == 1
