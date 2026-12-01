"""Canonical JSON documents with indexed, generated SQLite query columns.

The generated columns are derived indexes, not independently writable entities.
Migration never rewrites the bytes of a legacy document or its review history.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Store:
    VERSION = 3
    FILTER_COLUMNS = {"survey_id": "survey_id", "conversation_id": "conversation_id", "schema_id": "schema_id",
                      "status": "entity_state", "origin": "data_origin", "facility_id": "facility_id", "source_id": "source_id"}

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'").fetchone()
            if version > self.VERSION:
                raise RuntimeError("このアプリより新しいデータベース版です。対応版で起動してください")
            if exists and version < self.VERSION:
                if version < 2:
                    self._backup(conn, ".pre-value-v2.sqlite3")
                self._backup(conn, ".pre-knowledge-v3.sqlite3")
        with self.transaction() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS documents (kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            columns = {row[1] for row in conn.execute("PRAGMA table_xinfo(documents)")}
            expressions = {"survey_id": "json_extract(body,'$.survey_id')", "conversation_id": "json_extract(body,'$.conversation_id')",
                           "schema_id": "json_extract(body,'$.schema_id')", "entity_state": "coalesce(json_extract(body,'$.state'),json_extract(body,'$.status'))",
                           "data_origin": "json_extract(body,'$.origin')", "created_at": "json_extract(body,'$.created_at')",
                           "facility_id": "json_extract(body,'$.facility_id')", "source_id": "json_extract(body,'$.source_id')"}
            for name, expression in expressions.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE documents ADD COLUMN {name} TEXT GENERATED ALWAYS AS ({expression}) VIRTUAL")
            conn.execute("CREATE INDEX IF NOT EXISTS documents_survey_state_date ON documents(kind,survey_id,entity_state,created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS documents_conversation ON documents(kind,conversation_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS documents_schema_origin_date ON documents(kind,survey_id,schema_id,data_origin,created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS documents_facility_source ON documents(kind,facility_id,source_id)")
            created_knowledge_index = self._ensure_knowledge_index(conn)
            if version < 3 or created_knowledge_index:
                for row in conn.execute("SELECT body FROM documents WHERE kind='knowledge_version'").fetchall():
                    self._index_knowledge(conn, json.loads(row[0]))
            conn.execute("SELECT COUNT(survey_id) FROM documents").fetchone()
            conn.execute(f"PRAGMA user_version = {self.VERSION}")

    def _backup(self, conn, suffix):
        backup = Path(self.path + suffix)
        if backup.exists():
            return
        temporary = Path(str(backup) + ".tmp")
        try:
            destination = sqlite3.connect(temporary)
            try:
                conn.backup(destination)
                if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("移行前バックアップの整合性を確認できませんでした")
            finally:
                destination.close()
            temporary.replace(backup)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def connection(self):
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def transaction(self):
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def snapshot(self):
        with self.connection() as conn:
            conn.execute("BEGIN")
            yield conn

    def get(self, conn, kind, identifier):
        row = conn.execute("SELECT body FROM documents WHERE kind=? AND id=?", (kind, identifier)).fetchone()
        return json.loads(row["body"]) if row else None

    def all(self, conn, kind):
        return self.select(conn, kind)

    def select(self, conn, kind, *, survey_id=None, conversation_id=None, schema_id=None, status=None, origin=None,
               facility_id=None, source_id=None):
        """Scope before JSON decoding; values are bound and columns allowlisted."""
        clauses, values = ["kind=?"], [kind]
        for name, value in {"survey_id": survey_id, "conversation_id": conversation_id,
                            "schema_id": schema_id, "status": status, "origin": origin,
                            "facility_id": facility_id, "source_id": source_id}.items():
            if value is not None:
                clauses.append(self.FILTER_COLUMNS[name] + "=?")
                values.append(value)
        rows = conn.execute("SELECT body FROM documents WHERE " + " AND ".join(clauses) + " ORDER BY rowid", values)
        return [json.loads(row["body"]) for row in rows]

    def put(self, conn, kind, item):
        body = json.dumps(item, ensure_ascii=False, allow_nan=False)
        if kind == "knowledge_version":
            existing = conn.execute("SELECT body FROM documents WHERE kind=? AND id=?", (kind, item["id"])).fetchone()
            if existing is not None and existing[0] != body:
                raise ValueError("保存済みのナレッジ版は変更できません。新しい版を登録してください")
        conn.execute("INSERT INTO documents(kind,id,body) VALUES (?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body", (kind, item["id"], body))
        if kind == "knowledge_version":
            self._index_knowledge(conn, item)

    def _ensure_knowledge_index(self, conn):
        existing = conn.execute("SELECT sql FROM sqlite_master WHERE name='knowledge_search'").fetchone()
        if existing is None:
            try:
                conn.execute("CREATE VIRTUAL TABLE knowledge_search USING fts5(document_id UNINDEXED,facility_id UNINDEXED,source_id UNINDEXED,title,content, tokenize='trigram')")
            except sqlite3.OperationalError as error:
                # Some distributions lack FTS5/trigram. Keep bounded local
                # substring search usable without installing another service.
                if not any(word in str(error).lower() for word in ("fts5", "tokenizer", "trigram", "module")):
                    raise
                conn.execute("CREATE TABLE knowledge_search(document_id TEXT PRIMARY KEY,facility_id TEXT NOT NULL,source_id TEXT NOT NULL,title TEXT NOT NULL,content TEXT NOT NULL)")
                conn.execute("CREATE INDEX knowledge_search_facility ON knowledge_search(facility_id)")
        definition = conn.execute("SELECT sql FROM sqlite_master WHERE name='knowledge_search'").fetchone()[0]
        self.knowledge_index_mode = "fts5_trigram" if "VIRTUAL TABLE" in definition.upper() else "bounded_substring"
        return existing is None

    def _index_knowledge(self, conn, item):
        conn.execute("DELETE FROM knowledge_search WHERE document_id=?", (item["id"],))
        conn.execute("INSERT INTO knowledge_search(document_id,facility_id,source_id,title,content) VALUES(?,?,?,?,?)",
                     (item["id"], item["facility_id"], item["source_id"], item["title"], item["content"]))

    def knowledge_source_by_external(self, conn, facility_id, external_id):
        row = conn.execute("""SELECT body FROM documents WHERE kind='knowledge_source'
            AND facility_id=? AND json_extract(body,'$.external_id')=?""", (facility_id, external_id)).fetchone()
        return json.loads(row[0]) if row else None

    def knowledge_source_count(self, conn, facility_id):
        return conn.execute("SELECT COUNT(*) FROM documents WHERE kind='knowledge_source' AND facility_id=?",
                            (facility_id,)).fetchone()[0]

    def search_knowledge_ids(self, conn, facility_id, ids, terms):
        if not terms or not ids:
            return set()
        placeholders = ",".join("?" for _ in ids)
        matched = set()
        fts_terms = [term for term in terms if len(term) >= 3]
        if self.knowledge_index_mode == "fts5_trigram" and fts_terms:
            expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in fts_terms)
            rows = conn.execute(f"""SELECT document_id FROM knowledge_search WHERE knowledge_search MATCH ?
                AND facility_id=? AND document_id IN ({placeholders}) LIMIT 200""", [expression, facility_id, *ids])
            matched.update(row[0] for row in rows)
        # Japanese two-character equipment words are not indexed by trigram.
        clauses = " OR ".join("instr(lower(title||char(10)||content),lower(?))>0" for _ in terms)
        rows = conn.execute(f"""SELECT document_id FROM knowledge_search WHERE facility_id=?
            AND document_id IN ({placeholders}) AND ({clauses}) LIMIT 200""", [facility_id, *ids, *terms])
        matched.update(row[0] for row in rows)
        return matched
