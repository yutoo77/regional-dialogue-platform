"""The staff overview reflects the current evidence and selected scope."""
from copy import deepcopy

from fastapi.testclient import TestClient
import pytest

from backend.app.main import create_app
from backend.app.providers import DemoProvider
from backend.app.results import ResultsService
from backend.app.store import Store
from backend.tests.test_result_inquiries import saved_candidate


VOICES = {
    "positive": ("景色がきれいでした", "景観", "appreciation", "positive"),
    "concern": ("入口の案内板を増やしてほしいです", "案内", "request", "neutral"),
    "inquiry": ("休憩所はどこですか？", "その他", "inquiry", "neutral"),
}


def seed(store, sections):
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey", "title": "架空施設"})
        store.put(conn, "schema", {"id": "schema", "survey_id": "survey", "version": 1})
        for index, section in enumerate(sections, 1):
            text, category, kind, sentiment = VOICES[section]
            recorded_at = f"2026-11-{index + 3:02}T16:00:00+00:00"
            item = saved_candidate(section, text, kind=kind, sentiment=sentiment)
            item.update(category=category, conversation_id=f"c{index}", created_at=recorded_at)
            store.put(conn, "conversation", {"id": item["conversation_id"], "survey_id": "survey", "schema_id": "schema",
                "origin": "llm", "status": "completed", "created_at": recorded_at,
                "messages": [{"id": "m1", "role": "user", "text": text}]})
            store.put(conn, "candidate", item)


@pytest.mark.parametrize("sections", [("positive",), ("concern",), ("inquiry",), ("positive", "concern", "inquiry")])
def test_overview_only_names_observed_sections_and_keeps_each_item_once(tmp_path, sections):
    store = Store(tmp_path / "scoped.sqlite3")
    seed(store, sections)
    report = ResultsService(store).summary("survey")
    overview = report["overview"]
    assert overview["source"] == "saved_data" and report["headline"] == overview["text"]
    assert sum(overview["counts"].values()) == len(sections)
    assert {item["kind"]: item["candidate_id"] for item in overview["highlights"]} == {section: section for section in sections}
    for section, phrase in {"positive": "良かった体験", "concern": "困りごと・要望", "inquiry": "施設案内への問い合わせ"}.items():
        assert (phrase in overview["text"]) == (section in sections)
        assert overview["counts"][section] == sections.count(section)
    assert {topic["section"] for topic in report["topics"]} == set(sections)
    assert sum(topic["opinions"] for topic in report["topics"]) == len(sections)
    assert [item["candidate_id"] for item in report["sources"]] == list(sections)


def test_scope_and_correction_refresh_overview_without_regenerating_saved_insight(tmp_path):
    from backend.app.enrichment import InsightService

    class ReadOnlyProvider(DemoProvider):
        origin = "llm"

        def summarize(self, _payload):
            pytest.fail("Reading a summary must never generate")

    store = Store(tmp_path / "archive.sqlite3")
    seed(store, ("positive", "concern", "inquiry"))
    provider = ReadOnlyProvider()
    source = InsightService(store, provider).snapshot("survey", "llm")
    old_claim = {"id": "old-overview", "kind": "overview", "text": "休憩所の問い合わせが届いています。",
                 "interpretation_type": "direct", "supporting_observation_ids": ["inquiry"], "supporting_evidence": []}
    saved = {"id": source["id"], "state": "current", "origin": "llm", "claims": [old_claim],
             "source_data_fingerprint": source["source_data_fingerprint"], "source_fingerprint": "previous-generator-input",
             "generator_version": "grounded-insight-v2", "provider_info": {"prompt_version": "canonical-insight-v2"}}
    with store.transaction() as conn:
        store.put(conn, "insight", saved)
    with TestClient(create_app(db_path=store.path, provider=provider, ai_mode="llm", generation_enabled=False)) as api:
        full = api.get("/api/results", params={"survey_id": "survey"}).json()
        assert full["overview"]["counts"] == {"positive": 1, "concern": 1, "inquiry": 1, "other": 0}
        assert full["insight"]["claims"] == [old_claim] and not full["insight"]["configuration_current"]
        assert "overview_claim_id" not in full["insight"]
        limited = api.get("/api/results", params={"survey_id": "survey", "date_from": "2026-11-05", "date_to": "2026-11-05"}).json()
        assert limited["overview"]["counts"] == {"positive": 1, "concern": 0, "inquiry": 0, "other": 0}
        assert [item["candidate_id"] for item in limited["overview"]["highlights"]] == ["positive"]
        assert limited["insight"]["claims"] == [] and limited["themes"] == []
        with store.transaction() as conn:
            excluded = store.get(conn, "candidate", "concern")
            excluded.update(status="rejected", aggregation_status="excluded", revision=2)
            store.put(conn, "candidate", excluded)
        corrected = api.get("/api/results", params={"survey_id": "survey"}).json()
        assert corrected["overview"]["counts"]["concern"] == 0
        assert all(item["candidate_id"] != "concern" for item in corrected["overview"]["highlights"])
        assert "困りごと・要望" not in corrected["headline"]
        assert corrected["insight"]["state"] == "stale" and corrected["insight"]["claims"] == []
    with store.connection() as conn:
        assert store.get(conn, "insight", saved["id"]) == deepcopy(saved)
        assert store.select(conn, "job", survey_id="survey") == []


def test_only_current_llm_overview_with_intact_original_evidence_is_promoted(tmp_path):
    from backend.app.enrichment import InsightService

    store = Store(tmp_path / "overview.sqlite3")
    seed(store, ("positive", "concern", "inquiry"))
    provider = DemoProvider()
    service = InsightService(store, provider)
    source = service.snapshot("survey", "llm")
    claim = {"id": "saved-overview", "kind": "overview",
        "text": "景色への好評、入口の案内板を増やしてほしいという要望、休憩所の場所への質問が届いています。",
        "interpretation_type": "direct", "supporting_observation_ids": list(VOICES),
        "supporting_evidence": [{"observation_id": key, "message_id": "m1", "quote": entry[0]} for key, entry in VOICES.items()]}
    saved = {"id": source["id"], "state": "current", "origin": "llm", "claims": [claim],
        "source_data_fingerprint": source["source_data_fingerprint"], "source_fingerprint": "saved-source",
        "provider_info": {"provider": "openai_compatible", "model": "test-provenance", "task": "summary"}}

    def put(data):
        with store.transaction() as conn:
            store.put(conn, "insight", data)

    with TestClient(create_app(db_path=store.path, provider=provider, ai_mode="demo", generation_enabled=False)) as api:
        def read(**params):
            response = api.get("/api/results", params={"survey_id": "survey", **params})
            assert response.status_code == 200
            return response.json()["insight"]

        put({**saved, "origin": "demo_fixture", "overview_claim_id": claim["id"]})
        assert "overview_claim_id" not in read()
        put(saved)
        assert read()["overview_claim_id"] == claim["id"]
        assert "overview_claim_id" not in read(date_from="2026-11-05", date_to="2026-11-05")
        bad_claim = {**claim, "supporting_observation_ids": ["inquiry"], "supporting_evidence": claim["supporting_evidence"][-1:]}
        put({**saved, "claims": [bad_claim]})
        assert "overview_claim_id" not in read()
        put(saved)
        with store.transaction() as conn:
            conversation = store.get(conn, "conversation", "c1")
            conversation["messages"][0]["text"] = "別の発言"
            store.put(conn, "conversation", conversation)
        assert "overview_claim_id" not in read()
    with store.connection() as conn:
        assert store.get(conn, "insight", saved["id"]) == saved
        assert store.select(conn, "job", survey_id="survey") == []
