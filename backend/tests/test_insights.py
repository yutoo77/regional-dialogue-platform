"""Saved fictional records exercise analysis, provenance and business workflow."""
from copy import deepcopy
import csv
import io

import pytest
from fastapi.testclient import TestClient

from backend.app.insights import InsightsService, filter_candidates
from backend.app.main import create_app
from backend.app.service import ServiceError
from backend.app.store import Store


@pytest.fixture
def insight_store(tmp_path):
    store = Store(tmp_path / "insights.sqlite3")
    with store.transaction() as conn:
        for sid in ("survey1", "survey2"):
            store.put(conn, "survey", {"id": sid, "title": "架空の観光調査", "active_schema_id": None})
        for schema_id, survey_id, version in (("schema1", "survey1", 1), ("schema2", "survey1", 2), ("schema3", "survey2", 1)):
            store.put(conn, "schema", {"id": schema_id, "survey_id": survey_id, "version": version,
                                      "fields": [{"id": "opinion", "label": "体験・意見"}, {"id": "maintenance", "label": "設備点検"}]})
        definitions = [
            ("a1", "conv1", {"created_at": "2026-11-05T14:59:59+00:00", "location": " 展望台のベンチ "}),
            ("a2", "conv1", {"created_at": "2026-11-05T14:59:59+00:00", "category": "景観", "location": "展望台", "sentiment": "positive"}),
            ("b1", "conv2", {}),
            ("b2", "conv2", {"status": "pending"}),
            ("c1", "conv3", {"schema_id": "schema2", "schema_version": 2}),
            ("d1", "conv4", {"item_id": "maintenance"}),
            ("e1", "conv5", {"status": "on_hold", "category": "その他", "location": "遊歩道", "suggested_category": "設備"}),
            ("f1", "conv6", {"created_at": "2026-10-29T15:00:00+00:00"}),
            ("z1", "conv8", {"survey_id": "survey2", "schema_id": "schema3"}),
        ]
        for cid, conv_id, changes in definitions:
            candidate = {"id": cid, "conversation_id": conv_id, "survey_id": "survey1", "schema_id": "schema1", "schema_version": 1,
                         "item_id": "opinion", "category": "清掃", "location": "展望台のベンチ", "value": "ベンチにゴミがあった",
                         "summary": "ベンチにゴミがあった", "sentiment": "negative", "status": "confirmed", "origin": "demo_fixture",
                         "revision": 1, "created_at": "2026-11-05T15:00:00+00:00", "updated_at": "2026-11-05T15:00:00+00:00",
                         "suggested_category": None, "evidence": [{"message_id": conv_id + "_u1", "quote": "ベンチにゴミがあった"}], **changes}
            store.put(conn, "candidate", candidate)
            if store.get(conn, "conversation", conv_id) is None:
                store.put(conn, "conversation", {"id": conv_id, "survey_id": candidate["survey_id"], "schema_id": candidate["schema_id"],
                                                  "created_at": candidate["created_at"], "status": "completed", "messages": [
                                                      {"id": conv_id + "_u1", "role": "user", "text": "ベンチにゴミがあった。景色は良かった。", "created_at": candidate["created_at"]}]})
        store.put(conn, "conversation", {"id": "empty", "survey_id": "survey1", "schema_id": "schema1",
                                          "created_at": "2026-11-05T15:00:00+00:00", "status": "active", "messages": []})
        earlier = store.get(conn, "conversation", "conv2")
        earlier["messages"][0]["created_at"] = "2026-11-05T14:50:00+00:00"
        store.put(conn, "conversation", earlier)
    return store


def test_jst_inclusive_period_and_shared_list_export_filter(insight_store):
    service = InsightsService(insight_store)
    filters = dict(survey_id="survey1", status="confirmed", category="清掃", location="ベンチ",
                   sentiment="negative", date_from="2026-11-06", date_to="2026-11-06", schema_id="schema1")
    rows = service.candidates(**filters)
    assert {row["id"] for row in rows} == {"b1", "d1"}
    report = service.snapshot(**filters)
    assert {row["id"] for row in report["candidates"]} == {row["id"] for row in rows}
    assert report["summary"]["opinions"] == 2
    assert report["summary"]["conversations"] == 2
    # API candidate lists and CSV can call precisely this same function.
    with insight_store.connection() as conn:
        assert [row["id"] for row in filter_candidates(insight_store.all(conn, "candidate"), **filters)] == [row["id"] for row in rows]
    assert service.candidates(date_from="2026-11-05", date_to="2026-11-05", survey_id="survey1")[0]["id"] == "a1"
    for bad in ({"date_from": "2026-02-30"}, {"date_from": "2026-11-07", "date_to": "2026-11-06"}, {"sentiment": "invented"}):
        with pytest.raises(ServiceError) as error:
            service.snapshot(**bad)
        assert error.value.status == 422


def test_counts_scope_multiple_opinions_and_distinct_schema_question_groups(insight_store):
    report = InsightsService(insight_store).snapshot(survey_id="survey1")
    assert report["summary"] == {"opinions": 6, "conversations": 5, "confirmed": 6, "pending": 0, "on_hold": 0, "rejected": 0, "inquiries": 0, "voices": 6}
    assert report["review_totals"]["opinions"] == 8
    assert report["review_totals"]["pending"] == report["review_totals"]["on_hold"] == 1
    assert report["collection"]["conversations"] == 7
    assert report["schema_scope"]["crosses_versions"] is True
    groups = report["groups"]
    assert len(groups) == 4
    repeated = report["repeated_groups"]
    assert len(repeated) == 1
    assert set(repeated[0]["candidate_ids"]) == {"a1", "b1", "f1"}
    assert repeated[0]["conversation_count"] == 3
    assert repeated[0]["location"] == "展望台のベンチ"
    assert all(quote["message_id"].endswith("_u1") and quote["quote"] == "ベンチにゴミがあった"
               for quote in repeated[0]["representative_quotes"])
    # Version 2 and a different question stay separate even when labels match.
    assert next(group for group in groups if group["schema_id"] == "schema2")["candidate_ids"] == ["c1"]
    assert next(group for group in groups if group["item_id"] == "maintenance")["candidate_ids"] == ["d1"]
    all_report = InsightsService(insight_store).snapshot(survey_id="survey1", status="all")
    assert all_report["summary"]["opinions"] == 8
    assert all_report["category_proposals"][0]["suggested_category"] == "設備"
    assert not report["category_proposals"]  # The unconfirmed proposal is opt-in.


def test_weekly_series_and_equal_period_comparison_do_not_guess_visit_time(insight_store):
    service = InsightsService(insight_store)
    report = service.snapshot(survey_id="survey1", granularity="week")
    assert report["timeline"] == [
        {"period": "2026-10-26", "opinions": 1, "conversations": 1},
        {"period": "2026-11-02", "opinions": 5, "conversations": 4},
    ]
    trend = report["tendency"]
    assert trend["current_start"] == "2026-10-31" and trend["previous_end"] == "2026-10-30"
    assert next(row for row in trend["topics"] if row["category"] == "清掃") == {
        "category": "清掃", "current_count": 4, "previous_count": 1, "change": 3}
    clipped = service.snapshot(survey_id="survey1", date_from="2026-11-06", date_to="2026-11-06")
    assert clipped["tendency"]["comparison_truncated_by_filter"] is True
    assert clipped["filters"]["date_basis"] == "candidate.created_at"
    assert service.snapshot(date_to="0001-01-01")["summary"]["opinions"] == 0


def test_improvement_lifecycle_persists_sources_and_detects_stale_updates(insight_store):
    service = InsightsService(insight_store)
    with insight_store.connection() as conn:
        source_before = deepcopy(insight_store.get(conn, "candidate", "b1"))
    issue = service.create_issue({"title": "展望台の清掃状況を確認", "candidate_ids": ["a1", "b1"], "note": "二つの会話を照合する"})
    assert issue["status"] == "needs_review" and issue["revision"] == 1
    assert len(issue["source_evidence"]) == 2
    assert not issue["source_changes"]
    updated = service.update_issue(issue["id"], {"status": "investigating", "note": "現地確認を予定", "expected_revision": 1})
    assert updated["revision"] == 2 and len(updated["history"]) == 2
    assert updated["source_snapshots"] == issue["source_snapshots"]
    reopened = InsightsService(Store(insight_store.path)).get_issue(issue["id"])
    assert reopened["status"] == "investigating"
    with pytest.raises(ServiceError) as error:
        service.update_issue(issue["id"], {"status": "resolved", "expected_revision": 1})
    assert error.value.status == 409
    with insight_store.connection() as conn:
        assert insight_store.get(conn, "candidate", "b1") == source_before
    with insight_store.transaction() as conn:
        edited = deepcopy(source_before)
        edited.update(status="on_hold", location="別の場所", revision=2)
        insight_store.put(conn, "candidate", edited)
    stale = service.get_issue(issue["id"])
    assert stale["group_key"] == issue["group_key"]
    assert stale["source_snapshots"] == issue["source_snapshots"]
    assert stale["source_changes"][0]["candidate_id"] == "b1"
    assert len(stale["source_changes"][0]["reasons"]) == 3
    assert stale["warnings"]
    assert service.list_issues("survey1")[0]["id"] == issue["id"]
    assert service.snapshot(survey_id="survey1")["groups"][0]["improvement_issue_ids"] == [issue["id"]]


def test_improvement_requires_explicit_confirmed_same_group_sources(insight_store):
    service = InsightsService(insight_store)
    for candidate_ids, expected_status in ((["b1", "b2"], 422), (["a1", "c1"], 422), (["a1", "d1"], 422), (["b1", "z1"], 422), (["missing"], 404)):
        with pytest.raises(ServiceError) as error:
            service.create_issue({"title": "架空の改善検討", "candidate_ids": candidate_ids})
        assert error.value.status == expected_status
    assert service.list_issues() == []


def test_missing_locations_remain_visible_but_are_not_a_repeated_physical_place(insight_store):
    with insight_store.transaction() as conn:
        for candidate_id, location in (("a1", None), ("b1", ""), ("f1", "   ")):
            candidate = insight_store.get(conn, "candidate", candidate_id)
            candidate["location"] = location
            insight_store.put(conn, "candidate", candidate)
    service = InsightsService(insight_store)
    report = service.snapshot(survey_id="survey1")
    unknown_group = next(group for group in report["groups"] if group["location"] is None)
    assert set(unknown_group["candidate_ids"]) == {"a1", "b1", "f1"}
    assert unknown_group["conversation_count"] == 3
    assert unknown_group["grouping_kind"] == "missing_location"
    assert not report["repeated_groups"]
    assert report["summary"]["opinions"] == 6
    assert report["location_quality"]["with_location_label"] == 3
    assert report["location_quality"]["missing_location"] == 3
    unknown_count = next(row for row in report["by_location"] if row["label"] == "場所未確認")
    assert unknown_count["count"] == unknown_count["conversations"] == 3
    filtered = service.candidates(survey_id="survey1", status="confirmed", location="場所未確認")
    assert {candidate["id"] for candidate in filtered} == {"a1", "b1", "f1"}
    with pytest.raises(ServiceError) as error:
        service.create_issue({"title": "不明な場所の清掃", "candidate_ids": ["a1", "b1"]})
    assert error.value.status == 422
    individual = service.create_issue({"title": "一件の場所の特定を検討", "candidate_ids": ["a1"]})
    assert individual["candidate_ids"] == ["a1"]
    assert individual["group_key"]["location"] is None
    assert individual["warnings"]


def test_api_analysis_list_csv_and_improvement_share_the_saved_data(insight_store):
    params = {"survey_id": "survey1", "status": "confirmed", "category": "清掃", "location": "ベンチ",
              "sentiment": "negative", "date_from": "2026-11-06", "date_to": "2026-11-06", "schema_id": "schema1"}
    with TestClient(create_app(db_path=insight_store.path, ai_mode="demo", generation_enabled=False)) as api:
        report = api.get("/api/insights", params=params)
        assert report.status_code == 200
        rows = api.get("/api/candidates", params=params).json()
        exported = api.get("/api/export.csv", params=params)
        assert exported.status_code == 200
        csv_rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
        assert {item["id"] for item in report.json()["candidates"]} == {item["id"] for item in rows} == {item["id"] for item in csv_rows} == {"b1", "d1"}
        source = next(item for item in report.json()["candidates"] if item["id"] == "b1")
        assert source["source_evidence"][0]["created_at"] == "2026-11-05T14:50:00+00:00"
        assert source["source_evidence"][0]["created_at"] != source["created_at"]
        for route in ("/api/insights", "/api/candidates", "/api/export.csv"):
            assert api.get(route, params={"date_from": "2026-02-30"}).status_code == 422
        created = api.post("/api/improvement-issues", json={"title": "現地の清掃状況を確認", "candidate_ids": ["a1", "b1"]})
        assert created.status_code == 201
        issue = created.json()
        assert api.get("/api/improvement-issues", params={"survey_id": "survey1"}).json()[0]["id"] == issue["id"]
        updated = api.patch("/api/improvement-issues/" + issue["id"], json={"status": "investigating", "expected_revision": 1})
        assert updated.status_code == 200 and updated.json()["status"] == "investigating"
        assert api.patch("/api/improvement-issues/" + issue["id"], json={"status": "resolved", "expected_revision": 1}).status_code == 409
        detail = api.get("/api/improvement-issues/" + issue["id"]).json()
        assert len(detail["source_candidates"]) == len(detail["source_snapshots"]) == 2
        assert len(detail["history"]) == 2
        # Analysis and business tracking stay usable while model generation is disabled.
        assert api.get("/api/health").json()["generation_enabled"] is False


def test_reviewer_location_labels_preserve_ai_source_history_and_shared_filters(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "labels.sqlite3", ai_mode="demo")) as api:
        survey = api.post("/api/surveys", json={"title": "架空・場所の表記確認", "purpose": "根拠を保って整理する"}).json()
        schema = api.post(f"/api/surveys/{survey['id']}/schema/propose").json()
        api.post(f"/api/schemas/{schema['id']}/confirm")
        fixture = next(item for item in api.get("/api/demo/fixtures").json() if item["id"] == "scenery_litter_noise")
        candidates = []
        for index, expression in enumerate(("展望台のベンチ", "展望台ベンチ付近")):
            conversation = api.post("/api/conversations", json={"survey_id": survey["id"]}).json()
            for text in fixture["messages"]:
                api.post(f"/api/conversations/{conversation['id']}/messages", json={"text": text})
            ended = api.post(f"/api/conversations/{conversation['id']}/finish").json()
            candidate = next(item for item in ended["candidates"] if item["category"] == "清掃")
            candidates.append(api.patch(f"/api/candidates/{candidate['id']}", json={"status": "confirmed", "location": expression,
                "expected_revision": 1, "note": "架空の原文を確認した操作試験"}).json())
        assert not api.get("/api/insights", params={"survey_id": survey["id"], "category": "清掃"}).json()["repeated_groups"]
        label = "展望台・ベンチエリア"
        for candidate in candidates:
            path = f"/api/candidates/{candidate['id']}"
            assert api.patch(path, json={"status": "confirmed", "location_label": label, "expected_revision": 2}).status_code == 422
            saved = api.patch(path, json={"status": "confirmed", "location_label": label, "expected_revision": 2,
                "note": "表記を照合して同じベンチ周辺として集計する"}).json()
            assert saved["location"] == candidate["location"]
            assert saved["ai_proposal"] == candidate["ai_proposal"]
            assert saved["history"][-1]["before"].get("location_label") is None
            assert saved["history"][-1]["after"]["location_label"] == label
            assert api.patch(path, json={"status": "confirmed", "location": None, "expected_revision": 3}).status_code == 422
        params = {"survey_id": survey["id"], "category": "清掃", "location": label, "status": "confirmed"}
        report = api.get("/api/insights", params=params).json()
        assert report["repeated_groups"][0]["conversation_count"] == 2
        assert report["repeated_groups"][0]["original_locations"] == ["展望台のベンチ", "展望台ベンチ付近"]
        rows = api.get("/api/candidates", params=params).json()
        exported = list(csv.DictReader(io.StringIO(api.get("/api/export.csv", params=params).content.decode("utf-8-sig"))))
        assert {item["id"] for item in rows} == {item["id"] for item in exported} == {item["id"] for item in candidates}
        assert all(item["location_label"] == label for item in exported)
        issue = api.post("/api/improvement-issues", json={"title": "清掃を確認", "candidate_ids": [item["id"] for item in candidates]}).json()
        assert all(item["location_label"] == label for item in issue["source_snapshots"])
        assert len({item["location"] for item in issue["source_snapshots"]}) == 2
