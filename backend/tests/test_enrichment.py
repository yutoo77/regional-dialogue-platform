"""Grounded synthesis tests use saved fictional voices and no external model."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.enrichment import InsightService
from backend.app.fixtures import FIXTURES
from backend.app.models import SummaryOutput
from backend.app.providers import DemoProvider, ProviderError
from backend.app.results import ResultsService
from backend.app.service import Service
from backend.app.store import Store
from backend.app.themes import ThemeService


class CountingSummary(DemoProvider):
    def __init__(self):
        self.calls = 0
        self.output = None
        self.failure = False
        self.after_generation = None

    def summarize(self, payload):
        self.calls += 1
        if self.failure:
            raise ProviderError("架空の要約接続失敗")
        result = deepcopy(self.output) if self.output is not None else super().summarize(payload)
        if self.after_generation:
            self.after_generation()
        return result


@pytest.fixture
def saved_voices(tmp_path):
    provider = CountingSummary()
    store = Store(tmp_path / "synthesis.sqlite3")
    service = Service(store, provider)
    survey = service.start_project({"title": "架空観光施設", "purpose": "良かったことと困りごと",
                                    "theme_profile": "legacy_park"})
    fixture = next(f for f in FIXTURES if f["id"] == "scenery_litter_noise")
    conversations = []
    for index in range(2):
        conversation = service.create_conversation(survey["id"])
        service.add_message(conversation["id"], fixture["messages"][0], f"sent-{index}")
        closed = service.close(conversation["id"])
        assert service.run_job(closed["processing_job_id"])["state"] == "succeeded"
        conversations.append(conversation)
    return store, service, provider, survey, conversations


def claim_for(observations, *, text="原文に基づく声が届いています。", kind="concern", interpretation="direct"):
    return {"kind": kind, "text": text, "supporting_observation_ids": [o["id"] for o in observations],
            "supporting_evidence": [{"observation_id": o["id"], **o["evidence"][0]} for o in observations],
            "interpretation_type": interpretation}


def test_summary_is_saved_once_and_reads_or_duplicate_runs_never_generate(saved_voices):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    job = insights.enqueue(survey["id"])
    assert provider.calls == 0
    assert service.run_job(job["id"])["state"] == "succeeded"
    current = insights.view(survey["id"])
    assert current["state"] == "current" and current["claims"]
    assert current["source_revisions"]
    assert all(claim["review_urls"] for claim in current["claims"])
    assert insights.enqueue(survey["id"])["id"] == job["id"]
    assert service.run_job(job["id"])["state"] == "succeeded"
    for _ in range(3):
        assert insights.view(survey["id"]) == current
    reopened = InsightService(Store(store.path), provider)
    assert reopened.view(survey["id"]) == current
    assert provider.calls == 1
    with store.connection() as conn:
        assert len(store.select(conn, "insight_revision", survey_id=survey["id"])) == 1


def test_payload_is_bounded_and_does_not_leak_history_or_reference_inputs(saved_voices):
    store, _, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    source = insights.snapshot(survey["id"])
    source["observations"] = [{"id": f"voice-{i:03}", "revision": 1, "summary": "案内についての声", "history": ["HISTORY_SENTINEL"],
        "ai_proposal": "AI_ORIGINAL_SENTINEL", "reference_material": "QUESTIONNAIRE_SENTINEL",
        "evidence": [{"message_id": "m", "quote": "短い原文"}]} for i in range(100)]
    payload = insights.payload(source)
    assert payload["coverage"] == {"selected": 60, "eligible": 100}
    assert len(payload["observations"]) == 60
    assert not any(key in item for item in payload["observations"] for key in ("history", "ai_proposal", "reference_material"))
    assert source["observations"][0]["history"] == ["HISTORY_SENTINEL"]


def test_validation_quarantines_foreign_ids_quotes_and_wrong_interpretations(saved_voices):
    store, _, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    payload = insights.payload(insights.snapshot(survey["id"]))
    first = next(o for o in payload["observations"] if o["sentiment"] == "negative")
    valid = claim_for([first])
    foreign = deepcopy(valid)
    foreign["supporting_observation_ids"] = ["other-survey-id"]
    bad_quote = deepcopy(valid)
    bad_quote["supporting_evidence"][0]["quote"] = "原文にはない引用"
    bad_message = deepcopy(valid)
    bad_message["supporting_evidence"][0]["message_id"] = "other-conversation-message"
    same_conversation = [o for o in payload["observations"] if o["conversation_id"] == first["conversation_id"]]
    commonality = claim_for(same_conversation[:2], interpretation="commonality")
    suggestion = claim_for([first], kind="suggestion", interpretation="direct")
    negative = next(o for o in payload["observations"] if o["sentiment"] == "negative")
    wrong_positive = claim_for([negative], kind="positive")
    accepted, rejected = insights.validate({"claims": [valid, foreign, bad_quote, bad_message, commonality, suggestion, wrong_positive]}, payload)
    assert len(accepted) == 1 and len(rejected) == 6
    assert all(item["reasons"] for item in rejected)


@pytest.mark.parametrize("text", ["3人が報告しました", "三人の声です", "二件の報告です", "半数が不満です", "大半が迷いました", "全員が評価しました", "ほとんどが不満です", "多くの来訪者が迷いました", "二倍に増えました", "三会話で確認されました", "四意見が届きました"])
def test_program_owned_counts_and_ratios_are_not_model_prose(saved_voices, text):
    store, _, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    payload = insights.payload(insights.snapshot(survey["id"]))
    concern = next(o for o in payload["observations"] if o["sentiment"] == "negative")
    accepted, rejected = insights.validate({"claims": [claim_for([concern], text=text)]}, payload)
    assert not accepted and rejected


def test_commonality_requires_distinct_conversations_not_distinct_opinion_ids(saved_voices):
    store, _, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    payload = insights.payload(insights.snapshot(survey["id"]))
    left = next(o for o in payload["observations"] if o["sentiment"] == "negative")
    right = next(o for o in payload["observations"] if o["conversation_id"] != left["conversation_id"])
    output = SummaryOutput.model_validate({"claims": [claim_for([left, right], interpretation="commonality")], "topic_relations": []}).model_dump()
    accepted, rejected = insights.validate(output, payload)
    assert len(accepted) == 1 and not rejected


def test_provider_failure_preserves_deterministic_results_and_requires_explicit_retry(saved_voices):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    provider.failure = True
    job = insights.enqueue(survey["id"])
    failed = service.run_job(job["id"])
    assert failed["state"] == "failed" and failed["retryable"]
    assert insights.view(survey["id"])["state"] == "failed"
    assert insights.view(survey["id"])["claims"] == []
    assert ResultsService(store).summary(survey["id"])["counts"]["included"] == 6
    assert insights.enqueue(survey["id"])["state"] == "failed"
    service.run_job(job["id"])
    assert provider.calls == 1
    provider.failure = False
    service.retry_job(job["id"])
    assert service.run_job(job["id"])["state"] == "succeeded"
    assert provider.calls == 2


def test_source_change_during_generation_discards_publication_without_auto_retry(saved_voices):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    job = insights.enqueue(survey["id"])

    def edit_source():
        with store.transaction() as conn:
            candidate = store.select(conn, "candidate", survey_id=survey["id"])[0]
            candidate.update(revision=candidate["revision"] + 1, summary="職員が訂正した表示")
            store.put(conn, "candidate", candidate)

    provider.after_generation = edit_source
    failed = service.run_job(job["id"])
    assert failed["state"] == "failed" and not failed["retryable"]
    assert failed["skip_reason"] == "summary_source_changed"
    assert not insights.view(survey["id"])["claims"]
    with store.connection() as conn:
        assert not store.select(conn, "insight", survey_id=survey["id"])
    assert provider.calls == 1
    service.run_job(job["id"])
    assert provider.calls == 1


def test_config_changed_after_enqueue_fails_before_model_call(saved_voices, monkeypatch):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    job = insights.enqueue(survey["id"])
    previous = provider.task_metadata
    monkeypatch.setattr(provider, "task_metadata", lambda task: {**previous(task), "prompt_version": "different-version"})
    failed = service.run_job(job["id"])
    assert failed["state"] == "failed" and "skip_reason" not in failed
    assert provider.calls == 0


def test_legacy_job_without_evidence_fingerprint_keeps_unclassified_failure(saved_voices):
    store, service, provider, survey, _ = saved_voices
    job = InsightService(store, provider).enqueue(survey["id"])
    with store.transaction() as conn:
        job.pop("source_data_fingerprint")
        store.put(conn, "job", job)
        candidate = store.select(conn, "candidate", survey_id=survey["id"])[0]
        candidate["revision"] += 1
        store.put(conn, "candidate", candidate)

    result = service.run_job(job["id"])
    assert result["state"] == "failed" and result["retryable"]
    assert "skip_reason" not in result
    assert provider.calls == 0


def test_fully_quarantined_output_keeps_attempt_but_not_published_claims(saved_voices):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    source = insights.snapshot(survey["id"])
    concern = next(o for o in source["observations"] if o["sentiment"] == "negative")
    provider.output = {"claims": [claim_for([concern], text="全員が満足しています")], "topic_relations": []}
    job = insights.enqueue(survey["id"])
    assert service.run_job(job["id"])["state"] == "failed"
    assert not insights.view(survey["id"])["claims"]
    with store.connection() as conn:
        attempts = store.select(conn, "insight_attempt", survey_id=survey["id"])
    assert len(attempts) == 1 and attempts[0]["initial_output"] == provider.output
    assert attempts[0]["state"] == "quarantined"


def test_excluded_evidence_hides_old_summary_and_preserves_original_and_history(saved_voices):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    job = insights.enqueue(survey["id"])
    assert service.run_job(job["id"])["state"] == "succeeded"
    old = insights.view(survey["id"])
    candidate = service.candidates(survey["id"])[0]
    original = deepcopy(candidate["ai_proposal"])
    changed = service.review(candidate["id"], {"status": "rejected", "expected_revision": candidate["revision"]})
    assert changed["ai_proposal"] == original and changed["history"]
    current = insights.view(survey["id"])
    assert current["state"] != "current" and current["claims"] == []
    assert current["source_fingerprint"] != old["source_fingerprint"]
    assert ResultsService(store).summary(survey["id"])["counts"]["included"] == 5
    assert provider.calls == 1


def test_summary_relations_never_overwrite_a_manual_theme_exclusion(saved_voices):
    store, service, provider, survey, _ = saved_voices
    themes = ThemeService(store)
    collection = themes.refresh(survey["id"])
    original_theme = next(theme for theme in collection["themes"] if len(theme["member_ids"]) >= 2)
    excluded_id = original_theme["member_ids"][0]
    themes.update(original_theme["id"], {"expected_revision": original_theme["revision"], "label": "職員の話題名", "excluded_ids": [excluded_id]})
    insights = InsightService(store, provider)
    source = insights.snapshot(survey["id"])
    concern = next(o for o in source["observations"] if o["sentiment"] == "negative")
    provider.output = {"claims": [claim_for([concern])], "topic_relations": [{
        "label": "関連する声の比較", "observation_ids": original_theme["member_ids"], "reason": "同じ話題に関連します。同じ出来事とは判定しません。"}]}
    job = insights.enqueue(survey["id"])
    assert service.run_job(job["id"])["state"] == "succeeded"
    after = next(theme for theme in themes.view(survey["id"])["themes"] if theme["id"] == original_theme["id"])
    assert after["label"] == "職員の話題名" and excluded_id not in after["member_ids"]
    with store.connection() as conn:
        override = store.get(conn, "theme_override", original_theme["id"])
        assert override["excluded_ids"] == [excluded_id] and len(override["history"]) == 1


def test_interrupted_summary_recovers_without_conversation_id_and_never_rebills(saved_voices):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    job = insights.enqueue(survey["id"])
    with store.transaction() as conn:
        job.update(state="running", attempts=1, owner_pid=-1,
            lease_expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
        store.put(conn, "job", job)
    service.recover_interrupted()
    with store.connection() as conn:
        recovered = store.get(conn, "job", job["id"])
    assert recovered["state"] == "failed" and recovered["retryable"]
    assert "自動再送していません" in recovered["error"]
    assert provider.calls == 0
    reopened_service = Service(Store(store.path), provider)
    reopened_service.recover_interrupted()
    assert reopened_service.run_job(job["id"])["state"] == "failed"
    assert provider.calls == 0


def test_different_origin_scope_does_not_borrow_saved_summary(saved_voices):
    store, service, provider, survey, _ = saved_voices
    insights = InsightService(store, provider)
    job = insights.enqueue(survey["id"])
    service.run_job(job["id"])
    other = insights.view(survey["id"], origin="llm")
    assert other["state"] == "not_requested" and not other["claims"]
    assert provider.calls == 1


def test_added_voice_does_not_recreate_a_manually_adjusted_model_topic(saved_voices):
    store, _, provider, survey, _ = saved_voices
    themes = ThemeService(store)
    source = themes.snapshot(survey["id"])
    ids = [observation["id"] for observation in source["observations"]]
    label = "関連する体験の比較"
    themes.apply_relations(source, [{"label": label, "observation_ids": ids[:2], "reason": "関連する話題として比較"}], provider.task_metadata("summary"))
    collection = themes.refresh(survey["id"])
    first = next(t for t in collection["themes"] if t["method"] == "model_related_subjects")
    themes.update(first["id"], {"expected_revision": first["revision"], "label": "職員が調整した話題", "excluded_ids": ids[:1]})
    # A later input adds a voice to the same proposed subject. The prior manual
    # decision must not be bypassed by creating another group with the same label.
    source = themes.snapshot(survey["id"])
    themes.apply_relations(source, [{"label": label, "observation_ids": ids[:3], "reason": "新しい声を含めて比較"}], provider.task_metadata("summary"))
    collection = themes.refresh(survey["id"])
    current = [t for t in collection["themes"] if t["method"] == "model_related_subjects"]
    assert len(current) == 1
    assert current[0]["id"] == first["id"]
    assert current[0]["label"] == "職員が調整した話題"
    assert ids[0] not in current[0]["member_ids"] and ids[2] in current[0]["member_ids"]
