"""Bounded bulk updates and context-aware local retrieval, without paid APIs."""
from datetime import datetime, timedelta
import sqlite3

import pytest

from backend.app.knowledge import JST, KnowledgeService, route_knowledge
from backend.app.main import create_app
from backend.app.service import ServiceError
from backend.app.store import Store
from fastapi.testclient import TestClient


@pytest.fixture
def manager(tmp_path):
    store = Store(tmp_path / "import.sqlite3")
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "s1", "facility_id": "f1"})
        store.put(conn, "survey", {"id": "s2", "facility_id": "f2"})
    return KnowledgeService(store)


def item(external_id="rest", **changes):
    return {"external_id": external_id, "title": "架空の休憩案内", "content": "入口の東側に休憩スペースとベンチがあります。",
            "source_type": "fictional", "fictional": True, "status": "active", "effective_from": "2020-01-01", **changes}


def preview_and_apply(manager, items, token="first-import", facility_id="f1"):
    values = {"facility_id": facility_id, "items": items}
    preview = manager.preview_import(values)
    assert preview["can_apply"], preview
    request = {**values, "preview_fingerprint": preview["fingerprint"], "client_request_id": token}
    return manager.apply_import(request), request


def documents(manager):
    with manager.store.connection() as conn:
        return [tuple(row) for row in conn.execute("SELECT kind,id,body FROM documents ORDER BY kind,id")]


def test_preview_is_read_only_and_replay_is_durable(manager):
    inputs = [item(), item("hours", title="架空の開館時間", content="営業時間は9時から17時です。")]
    before = documents(manager)
    preview = manager.preview_import({"facility_id": "f1", "items": inputs})
    assert documents(manager) == before
    assert preview["counts"] == {"create": 2, "update": 0, "unchanged": 0, "error": 0}
    result, request = preview_and_apply(manager, inputs)
    assert result["state"] == "applied" and result["replayed"] is False
    after = documents(manager)
    reloaded = KnowledgeService(Store(manager.store.path))
    replay = reloaded.apply_import(request)
    assert replay == {**result, "replayed": True}
    assert documents(manager) == after
    changed = {**request, "items": [item(content="別の休憩案内")]}
    with pytest.raises(ServiceError) as error:
        manager.apply_import(changed)
    assert error.value.status == 409 and documents(manager) == after


def test_same_external_id_updates_in_place_and_keeps_old_version(manager):
    original, _ = preview_and_apply(manager, [item()])
    first = original["sources"][0]
    no_change, _ = preview_and_apply(manager, [item()], token="unchanged")
    assert no_change["counts"]["unchanged"] == 1 and no_change["sources"][0]["revision"] == 1
    replacement = item(content="入口の西側に休憩スペースがあります。", expected_revision=1)
    result, _ = preview_and_apply(manager, [replacement], token="replace")
    second = result["sources"][0]
    assert second["source_id"] == first["source_id"] and second["version"] == 2
    assert len(manager.list_sources("f1")) == 1 and len(second["versions"]) == 2
    with manager.store.connection() as conn:
        assert manager.store.get(conn, "knowledge_version", first["id"])["content"] == first["content"]
    assert "西側" in manager.search("f1", "休憩所はどこですか？")["results"][0]["excerpt"]


def test_existing_single_source_can_bind_external_id_once(manager):
    single = manager.create({"facility_id": "f1", **{k: v for k, v in item().items() if k != "external_id"}})
    result, _ = preview_and_apply(manager, [item(source_id=single["source_id"], expected_revision=1)])
    assert result["sources"][0]["source_id"] == single["source_id"]
    assert result["sources"][0]["external_id"] == "rest"
    bad = manager.preview_import({"facility_id": "f1", "items": [item("different", source_id=single["source_id"], expected_revision=2)]})
    assert bad["can_apply"] is False and "変更できません" in bad["items"][0]["errors"][0]


def test_validation_conflict_and_duplicate_abort_entire_batch(manager):
    original, _ = preview_and_apply(manager, [item()])
    first = original["sources"][0]
    bad = manager.preview_import({"facility_id": "f1", "items": [item("new"), item(content="変更する休憩案内")]})
    assert not bad["can_apply"] and bad["counts"]["create"] == 1 and bad["counts"]["error"] == 1
    assert "expected_revision" in bad["items"][1]["errors"][0]
    duplicate = manager.preview_import({"facility_id": "f1", "items": [item(), item()]})
    assert duplicate["counts"]["error"] == 2
    invalid = manager.preview_import({"facility_id": "f1", "items": [item("new"), item("bad", effective_to="2019-01-01")]})
    assert invalid["counts"]["error"] == 1
    values = {"facility_id": "f1", "items": [item("new"), item(content="更新する休憩案内", expected_revision=1)]}
    preview = manager.preview_import(values)
    manager.update(first["source_id"], {"expected_revision": 1, "status": "retired"})
    before = documents(manager)
    with pytest.raises(ServiceError) as error:
        manager.apply_import({**values, "preview_fingerprint": preview["fingerprint"], "client_request_id": "racing"})
    assert error.value.status == 409 and documents(manager) == before


def test_mid_batch_index_failure_is_atomic(manager, monkeypatch):
    values = {"facility_id": "f1", "items": [item("one"), item("two")]}
    preview = manager.preview_import(values)
    before = documents(manager)
    calls = 0
    original = manager.store._index_knowledge
    def fail_second(conn, document):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise sqlite3.OperationalError("synthetic index outage")
        original(conn, document)
    monkeypatch.setattr(manager.store, "_index_knowledge", fail_second)
    with pytest.raises(sqlite3.OperationalError):
        manager.apply_import({**values, "preview_fingerprint": preview["fingerprint"], "client_request_id": "atomic"})
    assert calls == 2 and documents(manager) == before
    with manager.store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM knowledge_search").fetchone()[0] == 0


def test_external_ids_and_receipts_are_facility_scoped(manager):
    first, _ = preview_and_apply(manager, [item()], facility_id="f1")
    second, _ = preview_and_apply(manager, [item(content="別施設の休憩所")], facility_id="f2")
    assert first["sources"][0]["source_id"] != second["sources"][0]["source_id"]
    bad = manager.preview_import({"facility_id": "f1", "items": [item(source_id=second["sources"][0]["source_id"], expected_revision=1)]})
    assert not bad["can_apply"] and "この施設" in bad["items"][0]["errors"][0]
    with pytest.raises(ServiceError) as error:
        manager.create({"facility_id": "f1", **item()})
    assert error.value.status == 409
    assert manager.search("f1", "休憩")["results"][0]["facility_id"] == "f1"


def test_preview_input_is_bounded(manager):
    with pytest.raises(ServiceError) as error:
        manager.preview_import({"facility_id": "f1", "items": [item(str(i), content="あ" * 20000) for i in range(10)]})
    assert error.value.status == 422 and manager.list_sources("f1") == []
    malformed = manager.preview_import({"facility_id": "f1", "items": [item(title={"unexpected": "object"}, external_id=["not", "an", "id"])]})
    assert malformed["items"][0]["title"] is None and malformed["items"][0]["external_id"] is None
    assert malformed["items"][0]["errors"] and not malformed["can_apply"]


def test_subject_and_requested_fact_exclude_irrelevant_documents(manager):
    rest = manager.create({"facility_id": "f1", **item()})
    manager.create({"facility_id": "f1", **item("toilet", title="トイレへの道順", content="入口から左にトイレがあります。")})
    manager.create({"facility_id": "f1", **item("hours", title="施設の営業時間", content="営業時間は9時から17時です。")})
    result = manager.search("f1", "入口で休憩できる場所はどこですか？")
    assert [entry["document_id"] for entry in result["results"]] == [rest["id"]]
    assert manager.search("f1", "休憩所は何時までですか？")["results"] == []


def test_expired_unknown_and_conflicting_sources_are_distinct(manager):
    today = datetime.now(JST).date()
    old = manager.create({"facility_id": "f1", **item("old", title="旧営業時間", content="営業時間は9時から16時です。", effective_to=(today - timedelta(days=1)).isoformat())})
    result = manager.search("f1", "営業時間を教えて")
    assert result["results"] == [] and result["availability"] == "expired_only"
    assert result["excluded_counts"]["expired"] == 1 and result["unavailable_sources"][0]["document_id"] == old["id"]
    assert "excerpt" not in result["unavailable_sources"][0] and "content" not in result["unavailable_sources"][0]
    unknown = manager.create({"facility_id": "f1", **item("unknown", title="適用日不明の営業時間", content="営業時間は9時から17時です。", effective_from=None)})
    result = manager.search("f1", "営業時間を教えて")
    assert result["availability"] == "unknown_only" and result["results"][0]["document_id"] == unknown["id"]
    current = manager.create({"facility_id": "f1", **item("current", title="営業時間", content="営業時間は9時から18時です。")})
    result = manager.search("f1", "営業時間を教えて")
    assert result["availability"] == "conflict" and result["conflicts"]
    conflicting = result["conflicts"][0]["sources"]
    assert {entry["document_id"] for entry in conflicting} == {unknown["id"], current["id"]}
    assert old["id"] not in {entry["document_id"] for entry in conflicting}
    assert any("異なる記載" in notice for notice in result["notices"])


@pytest.mark.parametrize("text,previous,route,context", [
    ("そこは何時まで？", "駐車場はどこですか？", "guidance", True),
    ("ほかには？", "休憩所はどこですか？", "guidance", True),
    ("ほかには？", None, "clarify", False),
    ("そこは何時まで？", None, "clarify", False),
    ("案内板の位置が分からなくて困りました", "営業時間は？", "hearing", False),
    ("これで終了します", "休憩所は？", "hearing", False),
])
def test_followup_route_uses_bounded_previous_subject(text, previous, route, context):
    result = route_knowledge(text, previous)
    assert result["route"] == route and bool(result.get("context_used")) == context
    if context:
        assert previous in result["query"]


def test_followup_hours_keeps_parking_subject_for_search(manager):
    manager.create({"facility_id": "f1", **item("general", title="施設の営業時間", content="営業時間は9時から17時です。")})
    parking = manager.create({"facility_id": "f1", **item("parking", title="駐車場の利用時間", content="駐車場の利用時間は8時から20時です。")})
    route = route_knowledge("そこは何時まで？", "駐車場はどこですか？")
    result = manager.search("f1", route["query"])
    assert [entry["document_id"] for entry in result["results"]] == [parking["id"]]


def test_api_bulk_save_followup_and_document_discrepancy(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "api.sqlite3", ai_mode="demo", generation_enabled=True)) as api:
        survey = api.post("/api/projects/start", json={"title": "架空施設", "purpose": "案内で困った体験を知る"}).json()
        facility = survey["facility_id"]
        values = {"facility_id": facility, "items": [item("parking-a", title="駐車場の利用時間", content="駐車場の利用時間は8時から20時です。"),
                                                     item("rest", title="休憩所の案内", content="休憩所は入口の東側です。") ]}
        preview_response = api.post("/api/knowledge/import/preview", json=values)
        assert preview_response.status_code == 200, preview_response.text
        preview = preview_response.json()
        assert preview["counts"]["create"] == 2
        request = {**values, "preview_fingerprint": preview["fingerprint"], "client_request_id": "api-bulk"}
        saved_response = api.post("/api/knowledge/import", json=request)
        assert saved_response.status_code == 200, saved_response.text
        assert saved_response.json()["counts"]["create"] == 2
        assert api.post("/api/knowledge/import", json=request).json()["replayed"] is True
        conversation = api.post("/api/conversations", json={"survey_id": survey["id"]}).json()
        def send_text(text, token):
            response = api.post(f"/api/conversations/{conversation['id']}/messages", json={"text": text, "client_message_id": token})
            assert response.status_code == 200, response.text
            return response.json()["messages"][-1]
        assert send_text("駐車場はどこですか？", "first")["knowledge_route"]["route"] == "guidance"
        followup = send_text("そこは何時まで？", "followup")
        assert followup["knowledge_route"]["context_used"] is True
        assert "20時" in followup["text"]
        assert all("駐車場" in ref["excerpt"] for ref in followup["knowledge_references"])
        response = api.post("/api/knowledge", json={"facility_id": facility, **item("parking-b", title="駐車場の利用時間（別資料）", content="駐車場の利用時間は8時から19時です。")})
        assert response.status_code == 201, response.text
        conflict = send_text("駐車場は何時までですか？", "conflict")
        assert conflict["knowledge_availability"] == "conflict" and conflict["guidance_state"] == "needs_check"
        assert "一つに決めてご案内できません" in conflict["text"]
        assert "19時" not in conflict["text"] and "20時" not in conflict["text"]
        assert conflict["knowledge_conflicts"]
