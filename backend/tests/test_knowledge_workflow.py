"""Synthetic API integration: managed context never becomes visitor evidence."""
from copy import deepcopy
import sqlite3

from fastapi.testclient import TestClient

from backend.app.knowledge import KnowledgeService
from backend.app.main import create_app
from backend.app.providers import DemoProvider
from backend.app.store import Store
from backend.app.themes import ThemeService


def ok(response):
    assert response.status_code < 300, response.text
    return response.json()


def project(api):
    return ok(api.post("/api/projects/start", json={"title": "架空・展望施設", "purpose": "案内と休憩場所の良かった点や困りごとを知る"}))


def start(api, survey):
    return ok(api.post("/api/conversations", json={"survey_id": survey["id"]}))


def send(api, conversation, text, token):
    return ok(api.post(f"/api/conversations/{conversation['id']}/messages", json={"text": text, "client_message_id": token}))


def test_api_managed_guide_versions_refs_and_db_reload(tmp_path):
    path = tmp_path / "app.sqlite3"
    with TestClient(create_app(db_path=path, ai_mode="demo", generation_enabled=True)) as api:
        survey = project(api)
        facility = survey["facility_id"]
        params = {"facility_id": facility}
        sources = ok(api.post("/api/knowledge/demo", params=params))
        assert len(sources) == 3 and all(source["fictional"] for source in sources)
        assert len(ok(api.post("/api/knowledge/demo", params=params))) == 3
        rest = next(source for source in sources if "休憩" in source["title"])
        conversation = start(api, survey)
        first = send(api, conversation, "休憩所はどこですか？", "guide-v1")
        reply = first["messages"][-1]
        assert reply["knowledge_route"]["route"] == "guidance"
        ref = reply["knowledge_references"][0]
        assert ref["source_id"] == rest["source_id"] and ref["version"] == 1
        assert ref["excerpt"] in rest["content"] and ref["fictional"]
        assert "現地の現在の利用状況までは確認できていません" in reply["text"]
        changed = ok(api.put(f"/api/knowledge/{rest['source_id']}", json={
            "expected_revision": 1, "content": "架空資料です。休憩スペースは西側の入口に掲載されています。", "status": "active"}))
        assert changed["version"] == 2 and changed["id"] != rest["id"]
        assert api.put(f"/api/knowledge/{rest['source_id']}", json={"expected_revision": 1, "status": "retired"}).status_code == 409
        second = send(api, conversation, "休憩所はどこですか？", "guide-v2")
        assert second["messages"][-1]["knowledge_references"][0]["version"] == 2
        assert "西側" in second["messages"][-1]["text"]
        # Past messages keep the exact cited version; new retrieval uses the replacement.
        assert second["messages"][-3]["knowledge_references"][0]["version"] == 1
        assert len(ok(api.get("/api/knowledge", params=params))[0]["versions"]) >= 1
        assert api.post("/api/knowledge", json={"facility_id": "unknown", "title": "資料", "content": "本文"}).status_code == 404
        assert api.post("/api/knowledge", json={"facility_id": facility, "title": "資料", "content": "本文", "effective_from": "2026-11-31"}).status_code == 422
        saved = second
    with TestClient(create_app(db_path=path, ai_mode="demo", generation_enabled=False)) as api:
        assert ok(api.get(f"/api/conversations/{conversation['id']}"))["messages"] == saved["messages"]
        current = ok(api.get("/api/knowledge/search", params={**params, "query": "休憩"}))
        assert current["results"][0]["document_id"] == changed["id"]


def test_feedback_does_not_search_and_failed_search_keeps_source(tmp_path, monkeypatch):
    with TestClient(create_app(db_path=tmp_path / "route.sqlite3", ai_mode="demo", generation_enabled=True)) as api:
        survey = project(api)
        ok(api.post("/api/knowledge/demo", params={"facility_id": survey["facility_id"]}))
        calls = []
        def unavailable(manager, *args, **kwargs):
            calls.append(args)
            raise RuntimeError("synthetic local search failure")
        monkeypatch.setattr(KnowledgeService, "search", unavailable)
        conversation = start(api, survey)
        feedback = send(api, conversation, "案内板がどこにあるか分からなかった", "feedback")
        assert calls == []
        assert feedback["messages"][-1]["knowledge_route"]["route"] == "hearing"
        assert not feedback["messages"][-1].get("knowledge_references")
        failed = send(api, conversation, "休憩所はどこですか？", "search-failure")
        assert len(calls) == 1
        assert failed["messages"][-2]["role"] == "user" and failed["messages"][-2]["reply_state"] == "succeeded"
        assert "その情報を確認できませんでした" in failed["messages"][-1]["text"]
        assert failed["messages"][-1]["knowledge_references"] == []
        assert any("検索できませんでした" in notice for notice in failed["messages"][-1]["knowledge_notices"])


class EvidenceBoundaryProvider(DemoProvider):
    """Fixed synthetic outputs deliberately include an invalid official-guide quote."""
    def extract(self, survey, schema, messages):
        report = next(m for m in messages if m["role"] == "user" and "見つからなかった" in m["text"])
        guide = next(m for m in messages if m["role"] == "assistant" and m.get("knowledge_references"))
        base = {"item_id": "opinion", "category": "案内", "value": "休める場所が見つからなかった", "summary": "休める場所が見つからなかった",
                "location": None, "sentiment": "negative", "kind": "problem", "needs_confirmation": False,
                "evidence": [{"message_id": report["id"], "quote": report["text"]}]}
        invalid = {**deepcopy(base), "value": "ベンチが利用できた", "summary": "ベンチが利用できた", "sentiment": "positive",
                   "evidence": [{"message_id": guide["id"], "quote": guide["text"]}]}
        return {"candidates": [base, invalid], "warnings": []}


def test_extraction_keeps_report_and_quarantines_official_assistant_evidence(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "evidence.sqlite3", ai_mode="demo", provider=EvidenceBoundaryProvider(), generation_enabled=True)) as api:
        survey = project(api)
        ok(api.post("/api/knowledge/demo", params={"facility_id": survey["facility_id"]}))
        conversation = start(api, survey)
        send(api, conversation, "休憩所はどこですか？", "guide")
        text = "入口で休める場所を探しましたが、ベンチが見つからなかった"
        sent = send(api, conversation, text, "report")
        finished = ok(api.post(f"/api/conversations/{conversation['id']}/finish"))
        assert finished["status"] == "completed"
        valid = next(c for c in finished["candidates"] if c["summary"] == "休める場所が見つからなかった")
        invalid = next(c for c in finished["candidates"] if c["summary"] == "ベンチが利用できた")
        assert valid["aggregation_status"] == "included" and valid["human_review"] == "unreviewed"
        assert invalid["aggregation_status"] == "held" and invalid["validation_issues"]
        assert valid["evidence"][0]["quote"] == text
        assert [m for m in finished["messages"] if m["role"] == "user"] == [m for m in sent["messages"] if m["role"] == "user"]
        results = ok(api.get("/api/results", params={"survey_id": survey["id"]}))
        assert results["counts"]["included"] == 1 and results["counts"]["held"] == 1
        assert invalid["id"] not in {source["candidate_id"] for source in results["sources"]}


def test_old_db_api_migration_preserves_canonical_body_and_backup(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    body = '{ "id":"legacy", "title":"架空旧調査", "purpose":"旧資料を保護", "active_schema_id":null, "created_at":"2026-01-01T00:00:00+00:00" }'
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE documents(kind TEXT NOT NULL,id TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(kind,id))")
        conn.execute("INSERT INTO documents VALUES(?,?,?)", ("survey", "legacy", body))
        conn.execute("PRAGMA user_version=2")
    with TestClient(create_app(db_path=path, ai_mode="demo", generation_enabled=False)) as api:
        assert ok(api.get("/api/surveys"))[0]["id"] == "legacy"
        assert ok(api.post("/api/knowledge", json={"facility_id": "legacy", "title": "架空案内", "content": "休憩スペースの案内"}))["facility_id"] == "legacy"
    backup = tmp_path / "legacy.sqlite3.pre-knowledge-v3.sqlite3"
    assert backup.exists()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT body FROM documents WHERE kind='survey' AND id='legacy'").fetchone()[0] == body
        assert conn.execute("PRAGMA user_version").fetchone()[0] == Store.VERSION
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT body FROM documents WHERE kind='survey' AND id='legacy'").fetchone()[0] == body
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2


def test_saved_synthetic_wayfinding_relations_preserve_separate_conversations(tmp_path):
    store = Store(tmp_path / "related.sqlite3")
    schema = {"id": "schema", "survey_id": "survey", "version": 1,
              "fields": [{"id": "opinion", "type": "string", "label": "体験", "options": []}], "categories": ["案内"]}
    texts = ["案内板が見つけにくかった", "展望台への道順が分かりにくかった", "途中で道に迷った"]
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey", "title": "明示的な架空の関連話題確認", "theme_profile": "legacy_park"})
        store.put(conn, "schema", schema)
        for index, text in enumerate(texts):
            message = {"id": f"m{index}", "role": "user", "text": text}
            store.put(conn, "conversation", {"id": f"c{index}", "survey_id": "survey", "schema_id": "schema", "origin": "synthetic_saved", "messages": [message]})
            candidate = {"id": f"o{index}", "survey_id": "survey", "schema_id": "schema", "conversation_id": f"c{index}",
                         "item_id": "opinion", "category": "案内", "value": text, "summary": text, "location": f"別の区域{index}",
                         "sentiment": "negative", "revision": 1, "status": "pending", "origin": "synthetic_saved",
                         "evidence": [{"message_id": message["id"], "quote": text}]}
            store.put(conn, "candidate", candidate)
        bad = {**candidate, "id": "invalid", "evidence": [{"message_id": "not-existing", "quote": "案内板が見つからない"}]}
        store.put(conn, "candidate", bad)
    themes = ThemeService(store).refresh("survey", origin="synthetic_saved")
    related = next(theme for theme in themes["themes"] if theme["label"] == "道順・案内の分かりやすさ")
    assert set(related["member_ids"]) == {"o0", "o1", "o2"}
    assert related["opinions"] == 3 and related["conversations"] == 3
    assert related["method"] == "controlled_semantic_rules" and related["model"] is None
    assert "出来事・原因の一致を判定したものではありません" in related["reason"]
    assert len({observation["location"] for observation in related["observations"]}) == 3
    assert "invalid" not in related["member_ids"]
    assert ThemeService(store).view("survey", origin="synthetic_saved")["fingerprint"] == themes["fingerprint"]
