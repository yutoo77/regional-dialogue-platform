"""Value-first boundaries: migration, traceability, eligibility and fresh digests."""
from copy import deepcopy
import csv
import io
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.app.observations import classify_observation, deduplicate_observations, observation_view
from backend.app.main import create_app
from backend.app.results import ResultsService
from backend.app.store import Store


SCHEMA = {"id": "schema1", "survey_id": "survey1", "version": 1,
          "fields": [{"id": "opinion", "label": "体験", "type": "string", "options": [], "required": False}],
          "categories": ["景観", "清掃", "その他"]}
TEXT = "景色は良かった。展望台のベンチに朝9時頃、ペットボトルが3本くらい落ちていました。"
MESSAGES = [{"id": "m1", "role": "user", "text": TEXT}]


def proposal(**changes):
    return {"item_id": "opinion", "category": "清掃", "value": "ペットボトルが落ちていた", "summary": "展望台のベンチにペットボトルが落ちていた",
            "location": "展望台のベンチ", "sentiment": "negative", "evidence": [{"message_id": "m1", "quote": TEXT}],
            "needs_confirmation": True, "confirmation_points": [], "attributes": [], **changes}


def test_v1_migration_preserves_canonical_bytes_and_reopening_is_idempotent(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    old_body = '{ "id":"old", "survey_id":"s", "history":[{"before":"未確認", "after":"確認済み"}] }'
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE documents(kind TEXT NOT NULL,id TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(kind,id))")
        conn.execute("INSERT INTO documents VALUES(?,?,?)", ("candidate", "old", old_body))
        conn.execute("PRAGMA user_version=1")
    store = Store(path)
    backup = tmp_path / "legacy.sqlite3.pre-value-v2.sqlite3"
    assert backup.exists()
    with store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == Store.VERSION
        assert conn.execute("SELECT body FROM documents").fetchone()[0] == old_body
        assert store.select(conn, "candidate", survey_id="s")[0]["id"] == "old"
        assert store.select(conn, "candidate", survey_id="another") == []
        assert any("documents_conversation" in row[3] for row in conn.execute("EXPLAIN QUERY PLAN SELECT body FROM documents WHERE kind='candidate' AND conversation_id='c'"))
    original_backup = backup.read_bytes()
    Store(path)
    assert backup.read_bytes() == original_backup
    with sqlite3.connect(backup) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("SELECT body FROM documents").fetchone()[0] == old_body


def test_failed_migration_rolls_back_schema_and_version(tmp_path):
    path = tmp_path / "broken.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE documents(kind TEXT,id TEXT,body TEXT,PRIMARY KEY(kind,id))")
        conn.execute("INSERT INTO documents VALUES('candidate','bad','{invalid')")
        conn.execute("PRAGMA user_version=1")
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert [row[1] for row in conn.execute("PRAGMA table_xinfo(documents)")] == ["kind", "id", "body"]
        assert conn.execute("SELECT body FROM documents").fetchone()[0] == "{invalid"


def test_normal_unknown_and_declined_are_usable_without_human_approval():
    p = proposal(location=None, confirmation_points=[{"kind": "location", "question": "不明のまま残す", "audience": "reviewer", "resolution": "unknown", "evidence": [{"message_id": "m1", "quote": "景色は良かった"}]}])
    original = deepcopy(p)
    result = classify_observation(p, SCHEMA, MESSAGES)
    assert result["aggregation_status"] == "included"
    assert result["human_review"] == "unreviewed"
    assert result["needs_confirmation"] is False
    assert result["review_reasons"] == []
    assert p == original
    p["confirmation_points"][0]["resolution"] = "declined"
    assert classify_observation(p, SCHEMA, MESSAGES)["needs_confirmation"] is False


def test_event_attributes_keep_raw_approximation_and_isolate_only_bad_details():
    attrs = [
        {"name": "time", "label": "時刻表現", "value": "朝9時頃", "raw_text": "朝9時頃", "unit": None, "approximate": True, "evidence": [{"message_id": "m1", "quote": TEXT}]},
        {"name": "quantity", "label": "数量", "value": 3, "raw_text": "3本くらい", "unit": "本", "approximate": True, "evidence": [{"message_id": "m1", "quote": TEXT}]},
        {"name": "invented", "label": "日付", "value": "2026-11-09", "raw_text": "2026-11-09", "unit": None, "approximate": False, "evidence": [{"message_id": "m1", "quote": TEXT}]},
    ]
    result = classify_observation(proposal(attributes=attrs), SCHEMA, MESSAGES)
    assert result["aggregation_status"] == "partial"
    assert result["attributes"] == attrs[:2]
    assert result["quarantined_attributes"][0]["name"] == "invented"
    bad_number = deepcopy(attrs[1]); bad_number["value"] = 30
    assert classify_observation(proposal(attributes=[bad_number]), SCHEMA, MESSAGES)["attributes"] == []
    no_approx = deepcopy(attrs[1]); no_approx["approximate"] = False
    assert classify_observation(proposal(attributes=[no_approx]), SCHEMA, MESSAGES)["attributes"] == []
    bad_claim = proposal(evidence=[{"message_id": "missing", "quote": "事故があった"}])
    assert classify_observation(bad_claim, SCHEMA, MESSAGES)["aggregation_status"] == "held"


@pytest.mark.parametrize(("expression", "value", "supported"), [
    ("数本くらい", 3, False),
    ("三本くらい", 3, True),
    ("二十三本くらい", 23, True),
    ("３本くらい", 3, True),
    ("三本くらい", 30, False),
    ("1,000本くらい", 1, False),
    ("1,000本くらい", 1000, True),
    ("2階の近くに数本くらい", 2, False),
    ("2階の近くに3本くらい", 3, True),
])
def test_numeric_attributes_need_a_supported_number(expression, value, supported):
    source = TEXT.replace("3本くらい", expression)
    evidence = [{"message_id": "m1", "quote": source}]
    attribute = {"name": "quantity", "label": "数量", "value": value, "raw_text": expression,
                 "unit": "本", "approximate": True, "evidence": evidence}
    result = classify_observation(
        proposal(evidence=evidence, attributes=[attribute]), SCHEMA, [{"id": "m1", "role": "user", "text": source}],
    )
    assert result["aggregation_status"] == ("included" if supported else "partial")
    assert result["attributes"] == ([attribute] if supported else [])
    assert len(result["quarantined_attributes"]) == (0 if supported else 1)


def test_checked_projection_reuses_historical_source_and_preserves_staff_edits(tmp_path):
    path = tmp_path / "checked.sqlite3"
    store = Store(path)
    number_schema = {**SCHEMA, "fields": [{**SCHEMA["fields"][0], "type": "number"}]}
    text = "北口ではなく南口です。ベンチのそばに3本ではなく5本のボトルが落ちていました。"
    messages = [{"id": "m1", "role": "user", "text": text, "created_at": "2026-11-09T02:00:00+00:00"}]
    evidence = [{"message_id": "m1", "quote": text}]
    quantity = {"name": "quantity", "label": "本数", "value": 3, "unit": "本",
                "raw_text": "3本", "approximate": False, "evidence": [{"message_id": "m1", "quote": "3本"}]}
    draft = proposal(location="北口", value=3, summary="ベンチのそばにボトルが落ちていました", evidence=evidence,
                     attributes=[quantity])
    raw = {"id": "c1", "survey_id": "survey1", "schema_id": "schema1", "schema_version": 1,
           "conversation_id": "conv1", "origin": "llm", "status": "pending", "revision": 1,
           "created_at": messages[0]["created_at"], "updated_at": messages[0]["created_at"],
           "aggregation_status": "included", "ai_proposal": deepcopy(draft), "history": [], **draft}
    bad_summary = "ベンチに42本のボトルが落ちていました"
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey1", "title": "架空の調査"})
        store.put(conn, "schema", number_schema)
        store.put(conn, "conversation", {"id": "conv1", "survey_id": "survey1", "schema_id": "schema1",
            "origin": "llm", "status": "completed", "created_at": messages[0]["created_at"], "messages": messages})
        store.put(conn, "candidate", raw)
        store.put(conn, "candidate", {**raw, "id": "c2", "category": "景観", "summary": bad_summary,
                                      "ai_proposal": {**draft, "category": "景観", "summary": bad_summary}})

    with TestClient(create_app(db_path=path, ai_mode="demo", generation_enabled=False)) as client:
        scope = {"survey_id": "survey1"}
        by_id = {item["id"]: item for item in client.get("/api/candidates", params=scope).json()}
        checked = by_id["c1"]
        assert checked["location"] is checked["value"] is None
        assert checked["attributes"] == [] and checked["quarantined_attributes"][0]["value"] == 3
        assert checked["aggregation_status"] == "partial"
        assert set(checked["field_evidence_issues"]) == {"location", "value"}
        assert checked["ai_proposal"] == draft and checked["evidence"] == evidence
        assert by_id["c2"]["aggregation_status"] == "held"
        assert client.get("/api/candidates", params={**scope, "location": "北口"}).json() == []
        result = client.get("/api/results", params=scope).json()
        assert result["counts"]["included"] == 1 and result["counts"]["held"] == 1
        assert result["topics"][0]["location"] is None
        assert result["topics"][0]["representative_quotes"][0]["quote"] == text
        trends = client.get("/api/insights", params=scope).json()
        assert trends["summary"]["opinions"] == 1
        assert client.get("/api/conversations/conv1").json()["candidates"] == list(by_id.values())
        stats = client.get("/api/stats", params=scope).json()
        assert stats["by_category"] == [{"label": "清掃", "count": 1}]
        assert stats["by_location"] == [{"label": "場所未確認", "count": 1}]
        csv_rows = list(csv.DictReader(io.StringIO(client.get("/api/export.csv", params=scope).content.decode("utf-8-sig"))))
        assert csv_rows[0]["location"] == csv_rows[0]["value"] == ""

        category_only = client.patch("/api/candidates/c1", json={"status": "pending", "expected_revision": 1,
                                                                  "category": "その他", "location": None, "attributes": []})
        assert category_only.status_code == 200
        assert category_only.json()["value"] is category_only.json()["location"] is None
        assert category_only.json()["quarantined_attributes"][0]["value"] == 3
        with store.connection() as conn:
            history = store.get(conn, "candidate", "c1")
            assert (history["value"], history["location"]) == (3, "北口")

        new_place = "南側展示室（職員表記）"
        edited = client.patch("/api/candidates/c1", json={"status": "pending", "expected_revision": 2,
                                                          "location": new_place, "value": 5})
        assert edited.status_code == 200
        assert edited.json()["checked_field_sources"] == {"location": "staff_edit", "value": "staff_edit"}
        assert edited.json()["location"] == new_place and edited.json()["value"] == 5
        assert edited.json()["ai_proposal"] == draft
        assert edited.json()["history"][-1]["after"]["location"] == new_place
        assert edited.json()["evidence"] == evidence


@pytest.mark.parametrize("text,clip,location,value,projected", [
    ("北口ではなく南口です。3本ではなく5本です。", "北口ではなく南口です。3本", "北口", 3, (None, None)),
    ("北口ではなく南口です。3本ではなく5本です。", "南口です。3本ではなく5本", "南口", 5, ("南口", 5)),
    ("ベンチのそばに約3本です。", "ベンチのそばに約3本", "ベンチのそば", 3, ("ベンチのそば", None)),
    ("2階で場所は分かりませんでした。", "2", None, 2, (None, None)),
])
def test_location_and_count_respect_original_context(text, clip, location, value, projected):
    quote = [{"message_id": "m1", "quote": clip}]
    original = proposal(location=location, value=value, evidence=quote, summary="展示の体験")
    candidate = {**original, "ai_proposal": deepcopy(original), "aggregation_status": "included"}
    number_schema = {**SCHEMA, "fields": [{**SCHEMA["fields"][0], "type": "number"}]}
    checked = observation_view(candidate, number_schema, [{"id": "m1", "role": "user", "text": text}])
    assert (checked["location"], checked["value"]) == projected
    assert checked["ai_proposal"] == original


def test_summary_date_does_not_invent_year():
    text = "11月20日に展示を見ました。"
    evidence = [{"message_id": "m1", "quote": text}]
    messages = [{"id": "m1", "role": "user", "text": text}]
    assert classify_observation(proposal(summary="11月20日に展示を見た", evidence=evidence), SCHEMA, messages)["aggregation_status"] == "included"
    assert classify_observation(proposal(summary="2026-11-20に展示を見た", evidence=evidence), SCHEMA, messages)["aggregation_status"] == "held"


@pytest.mark.parametrize("text,clip,summary,location,state", [
    ("ベンチにごみがいくつかありました。", "ベンチにごみがいくつかありました", "西口にごみがあった", "西口", "held"),
    ("ベンチにごみがいくつかありました。", "ベンチにごみがいくつかありました", "ベンチにごみがあった", "西口", "partial"),
    ("2階にいた後、ベンチにごみがいくつかありました。", "ベンチにごみがいくつかありました",
     "2階のベンチにごみがあった", None, "held"),
    ("12階のベンチにごみがありました。", "2階のベンチにごみがありました", "2階のベンチにごみがあった", None, "held"),
    ("ベンチにごみがいくつかありました。", "ベンチにごみがいくつかありました", "ベンチにごみが9本くらいあった", None, "held"),
    ("ベンチにごみが9本くらいありました。", "ベンチにごみが9本くらいありました", "ベンチにごみが9本ほどあった", None, "included"),
    ("西口ではなく東口にごみがありました。", "東口にごみがありました", "西口ではなく東口にごみがあった", "西口", "partial"),
])
def test_summary_must_keep_place_and_approximation_grounded(text, clip, summary, location, state):
    evidence = [{"message_id": "m1", "quote": clip}]
    raw = proposal(evidence=evidence, summary=summary, location=location)
    view = observation_view({**raw, "aggregation_status": "included", "ai_proposal": raw}, SCHEMA,
                            [{"id": "m1", "role": "user", "text": text}])
    assert view["aggregation_status"] == state
    assert view["ai_proposal"] == raw and view["evidence"] == evidence


def test_deduplication_does_not_merge_matched_summaries_for_questions_and_requests():
    common = {"summary": "休憩所について", "category": "その他", "value": "休憩所について",
              "location": None, "sentiment": "neutral"}
    question = proposal(**common, kind="inquiry", evidence=[{"message_id": "m1", "quote": "休憩所はどこですか？"}])
    request = proposal(**common, kind="request", evidence=[{"message_id": "m2", "quote": "休憩所の案内板を増やしてほしいです。"}])
    repeated_question = {**question, "evidence": [{"message_id": "m3", "quote": "休憩所はどこですか？"}]}

    result = deduplicate_observations([question, request, repeated_question])

    assert [candidate["kind"] for candidate in result] == ["inquiry", "request"]
    assert result[0]["evidence"] == question["evidence"] + repeated_question["evidence"]
    assert result[1]["evidence"] == request["evidence"]


def test_serious_report_is_highlighted_without_becoming_verified():
    text = "展望台で転倒しました。"
    result = classify_observation(proposal(summary=text, evidence=[{"message_id": "serious", "quote": text}]), SCHEMA, [{"id": "serious", "role": "user", "text": text}])
    assert result["aggregation_status"] == "included"
    assert result["human_review"] == "unreviewed"
    assert result["review_reasons"][0]["code"] == "critical_report"
    assert len(deduplicate_observations([proposal(), proposal()])) == 1


def test_digest_is_source_bound_cached_and_updated_after_correction_exclusion(tmp_path):
    store = Store(tmp_path / "digest.sqlite3")
    candidate = {"id": "c1", "survey_id": "survey1", "schema_id": "schema1", "conversation_id": "conv1", "schema_version": 1,
                 "origin": "demo_fixture", "status": "pending", "revision": 1, "created_at": "2026-11-09T02:00:00+00:00", **proposal()}
    candidate.update(classify_observation(candidate, SCHEMA, MESSAGES))
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey1", "title": "架空の調査"})
        store.put(conn, "schema", SCHEMA)
        store.put(conn, "conversation", {"id": "conv1", "survey_id": "survey1", "schema_id": "schema1", "origin": "demo_fixture", "created_at": candidate["created_at"], "messages": MESSAGES})
        store.put(conn, "candidate", candidate)
        store.put(conn, "job", {"id": "job1", "survey_id": "survey1", "schema_id": "schema1", "conversation_id": "conv1", "state": "succeeded"})
    service = ResultsService(store)
    first = service.summary("survey1")
    assert first["counts"]["included"] == first["counts"]["conversations"] == 1
    assert first["counts"]["unreviewed"] == 1
    assert first["topics"][0]["representative_quotes"][0]["quote"] == TEXT
    assert service.summary("survey1") == first
    with store.transaction() as conn:
        edited = {**candidate, "summary": "職員が原文と照合した清掃の申告", "revision": 2, "human_review": "edited"}
        store.put(conn, "candidate", edited)
    revised = service.summary("survey1")
    assert revised["version"] == first["version"] + 1
    assert revised["topics"][0]["observations"][0]["summary"] == edited["summary"]
    assert revised["sources"][0]["revision"] == 2
    with store.transaction() as conn:
        edited.update(status="rejected", aggregation_status="excluded", revision=3)
        store.put(conn, "candidate", edited)
    excluded = service.summary("survey1")
    assert excluded["counts"]["excluded"] == 1
    assert excluded["counts"]["included"] == 0
    assert excluded["claims"] == excluded["topics"] == excluded["sources"] == []
    with store.connection() as conn:
        assert store.get(conn, "candidate", "c1")["revision"] == 3


def test_digest_does_not_mix_datasets_and_failure_is_not_an_empty_answer(tmp_path):
    store = Store(tmp_path / "datasets.sqlite3")
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey1", "title": "架空の調査"})
        store.put(conn, "schema", SCHEMA)
        for index, origin in enumerate(("demo_fixture", "llm")):
            cid = "conv" + str(index)
            store.put(conn, "conversation", {"id": cid, "survey_id": "survey1", "schema_id": "schema1", "origin": origin, "messages": MESSAGES, "created_at": "2026-11-09T01:00:00+00:00"})
            store.put(conn, "job", {"id": "job" + str(index), "survey_id": "survey1", "schema_id": "schema1", "conversation_id": cid, "state": "failed"})
    summary = ResultsService(store).summary("survey1")
    assert summary["counts"]["conversations"] == 1
    assert summary["counts"]["processing_failed"] == 1
    assert summary["available_origins"] == ["demo_fixture", "llm"]
    assert summary["state"] == "partial" and "まだ整理できていない" in summary["headline"]
    assert ResultsService(store).summary("survey1", origin="llm")["scope"]["origin"] == "llm"


def test_digest_rechecks_sources_before_publishing_a_concurrent_exclusion(tmp_path, monkeypatch):
    store = Store(tmp_path / "race.sqlite3")
    candidate = {"id": "c1", "survey_id": "survey1", "schema_id": "schema1", "conversation_id": "conv1",
                 "origin": "demo_fixture", "status": "pending", "revision": 1, "created_at": "2026-11-09T01:00:00+00:00", **proposal()}
    candidate.update(classify_observation(candidate, SCHEMA, MESSAGES))
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey1", "title": "架空の調査"})
        store.put(conn, "schema", SCHEMA)
        store.put(conn, "conversation", {"id": "conv1", "survey_id": "survey1", "schema_id": "schema1", "origin": "demo_fixture", "created_at": candidate["created_at"], "messages": MESSAGES})
        store.put(conn, "candidate", candidate)
    service = ResultsService(store)
    original = service._fingerprint
    changed = False
    def exclude_during_build(conn, *args):
        nonlocal changed
        if not changed:
            changed = True
            current = store.get(conn, "candidate", "c1")
            current.update(status="rejected", aggregation_status="excluded", revision=2)
            store.put(conn, "candidate", current)
        return original(conn, *args)
    monkeypatch.setattr(service, "_fingerprint", exclude_during_build)
    result = service.summary("survey1")
    assert result["counts"]["included"] == 0
    assert result["claims"] == result["sources"] == []
    with store.connection() as conn:
        assert store.get(conn, "summary", result["id"])["fingerprint"] == result["fingerprint"]


def test_legacy_rejection_stays_excluded_even_when_evidence_is_invalid():
    candidate = {**proposal(), "status": "rejected", "evidence": [{"message_id": "missing", "quote": "not supported"}]}
    classified = classify_observation(candidate, SCHEMA, MESSAGES, legacy=True)
    assert classified["aggregation_status"] == "excluded"
    assert classified["human_review"] == "excluded"
    assert classified["validation_issues"]
