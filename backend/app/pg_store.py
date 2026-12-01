"""PostgreSQL backing store for the existing service/API model.

Service dictionaries are assembled from typed rows and small JSONB metadata.
Short write units retain the legacy read-check-write semantics through one
database-scoped transaction lock. The service releases it before model calls.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout


_MIGRATIONS = Path(__file__).with_name("migrations") / "postgresql"
_WRITE_LOCK = 291113_001
_SCHEMA_LOCK = 291113_002
_EMBEDDING_LOCK = 291113_004
_FILTER_FIELDS = frozenset(("survey_id", "conversation_id", "schema_id", "status", "origin", "facility_id", "source_id"))
_JSON_FIELDS = frozenset(("attributes", "value"))
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Record:
    table: str
    fields: tuple[str, ...]
    nested: tuple[str, ...] = ()
    tagged: bool = False

    @property
    def key(self):
        return ("kind", "id") if self.tagged else ("id",)


def record(table, fields, nested="", *, tagged=False):
    return Record(table, tuple(fields.split()), tuple(nested.split()), tagged)


_SUMMARY = record("summary_records", "survey_id schema_id origin state", tagged=True)
_TOPIC = record("topic_records", "survey_id schema_id state", tagged=True)
_RECORDS = {
    "facility": record("facilities", ""),
    "survey": record("surveys", "facility_id active_schema_id created_at"),
    "schema": record("schema_versions", "survey_id version status created_at"),
    "conversation": record("conversations", "survey_id schema_id status processing_status origin created_at updated_at", "messages"),
    "job": record("jobs", "task survey_id schema_id conversation_id state attempts origin input_fingerprint created_at updated_at"),
    "candidate": record("candidates", "conversation_id survey_id schema_id processing_job_id revision status aggregation_status origin created_at updated_at "
                        "summary category item_id value kind sentiment location location_label attributes",
                        "evidence history"),
    "improvement_issue": record("improvement_issues", "survey_id revision status assignee_id created_at updated_at", "candidate_ids history"),
    "knowledge_source": record("knowledge_sources", "facility_id external_id latest_document_id revision created_at updated_at"),
    "knowledge_version": record("knowledge_versions",
                                "source_id facility_id version revision status title content effective_from effective_to created_at"),
    "knowledge_import_receipt": record("knowledge_import_receipts", "facility_id request_fingerprint created_at"),
    "setup_request": record("setup_requests", "survey_id schema_id state input_fingerprint created_at"),
    **dict.fromkeys(("summary", "summary_revision", "insight", "insight_revision", "insight_attempt"), _SUMMARY),
    **dict.fromkeys(("themes", "theme_relation", "theme_relation_revision", "theme_alias", "theme_override", "theme_assessment", "theme_cache_migration"), _TOPIC),
}


def _jsonb(value):
    return Jsonb(value, dumps=lambda data: json.dumps(data, ensure_ascii=False, allow_nan=False))


def _decoded(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


class PostgresStore:
    knowledge_index_mode = "postgresql_substring"

    def __init__(self, dsn):
        self._dsn = dsn
        options = conninfo_to_dict(dsn).get("options", "") + " -c timezone=UTC -c lock_timeout=5000 -c statement_timeout=15000"
        self._connection_options = {"connect_timeout": 5, "autocommit": True, "row_factory": dict_row, "options": options}
        self._migrate()
        self._pool = ConnectionPool(dsn, kwargs=self._connection_options, min_size=1, max_size=6, max_waiting=24,
                                    timeout=6, reconnect_timeout=15, check=ConnectionPool.check_connection, open=True)

    @contextmanager
    def connection(self):
        with self._pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield conn

    snapshot = connection

    def close(self):
        self._pool.close()

    @contextmanager
    def transaction(self):
        with self._pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_WRITE_LOCK,))
            yield conn

    @contextmanager
    def diagnostic_write(self):
        with self._pool.connection(timeout=.35) as conn, conn.transaction():
            conn.execute("SET LOCAL statement_timeout = 600")
            conn.execute("SET LOCAL lock_timeout = 250")
            yield conn

    @contextmanager
    def embedding_slot(self, *, foreground=False):
        """Share a non-blocking model slot between API and independent Worker."""
        try:
            conn = self._pool.getconn(timeout=0.05)
        except (PoolTimeout, PoolClosed):
            yield False
            return
        take = "SELECT pg_try_advisory_lock_shared(%s) AS acquired" if foreground else "SELECT pg_try_advisory_lock(%s) AS acquired"
        release = "SELECT pg_advisory_unlock_shared(%s)" if foreground else "SELECT pg_advisory_unlock(%s)"
        try:
            try:
                acquired = conn.execute(take, (_EMBEDDING_LOCK,)).fetchone()["acquired"]
            except psycopg.Error:
                conn.close()
                yield False
                return
            try:
                yield acquired
            finally:
                if acquired:
                    try:
                        conn.execute(release, (_EMBEDDING_LOCK,))
                    except psycopg.Error:
                        conn.close()
        finally:
            self._pool.putconn(conn)

    def _migrate(self):
        with psycopg.connect(self._dsn, **self._connection_options) as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
            conn.execute("""CREATE TABLE IF NOT EXISTS rdp_migrations (
                name text PRIMARY KEY, sha256 text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )""")
            migrations = {file.name: file for file in sorted(_MIGRATIONS.glob("*.sql"))}
            applied = {row["name"]: row["sha256"] for row in conn.execute("SELECT name, sha256 FROM rdp_migrations")}
            if applied.keys() - migrations.keys():
                raise RuntimeError("PostgreSQLの保存形式がこのアプリより新しいか、移行ファイルが欠けています")
            for name, file in migrations.items():
                # Use logical source lines so Git's Windows checkout policy
                # cannot change the identity of an already applied migration.
                content = file.read_text(encoding="utf-8")
                checksum = hashlib.sha256(content.encode()).hexdigest()
                if name in applied:
                    if applied[name] != checksum:
                        raise RuntimeError(f"適用済みの移行ファイルが変更されています: {name}")
                    continue
                conn.execute(content)
                conn.execute("INSERT INTO rdp_migrations (name, sha256) VALUES (%s, %s)", (name, checksum))

    def current_guide(self, conn, facility_id):
        return conn.execute("""
            SELECT facility_id, revision, profile, presentation, dialogue_settings, knowledge_search, updated_at
            FROM facility_guide_revisions
            WHERE facility_id = %s ORDER BY revision DESC LIMIT 1
        """, (facility_id,)).fetchone()

    def get(self, conn, kind, identifier):
        rows = self._select(conn, kind, {"id": identifier})
        return rows[0] if rows else None

    def all(self, conn, kind):
        return self.select(conn, kind)

    def select(self, conn, kind, **filters):
        if filters.keys() - _FILTER_FIELDS:
            raise ValueError("不明な検索条件です")
        return self._select(conn, kind, filters)

    def queued_job_ids(self, conn, *, include_summary, limit):
        return [row["id"] for row in conn.execute("""
            SELECT id FROM jobs
            WHERE state = 'queued' AND (%s OR task = 'extraction')
            ORDER BY record_order LIMIT %s
        """, (include_summary, limit))]

    def running_job_claims(self, conn):
        return conn.execute("""
            SELECT id, body->'owner_pid' AS owner_pid, body->>'lease_expires_at' AS lease_expires_at
            FROM jobs WHERE state = 'running'
        """).fetchall()

    def running_reply_claims(self, conn):
        return conn.execute("""
            SELECT m.conversation_id, m.body->'reply_owner_pid' AS owner_pid,
                   m.body->>'reply_lease_expires_at' AS lease_expires_at
            FROM conversation_messages m JOIN conversations c ON c.id = m.conversation_id
            WHERE c.status = 'active' AND m.role = 'user' AND m.body->>'reply_state' = 'running'
        """).fetchall()

    def idle_visitor_conversation_ids(self, conn, cutoff, *, limit, ids=None):
        return [row["id"] for row in conn.execute("""
            SELECT c.id FROM conversations c
            WHERE c.status = 'active' AND c.updated_at <= %s
              AND (%s::text[] IS NULL OR c.id = ANY(%s))
              AND NOT EXISTS (
                  SELECT 1 FROM visitor_sessions s WHERE s.conversation_id = c.id AND s.expires_at > now()
              )
              AND NOT EXISTS (
                  SELECT 1 FROM conversation_messages m
                  WHERE m.conversation_id = c.id AND m.role = 'user' AND m.body->>'reply_state' = 'running'
              )
            ORDER BY c.updated_at, c.id LIMIT %s
        """, (cutoff, ids, ids, limit))]

    def topic_embedding_identity(self, conn):
        row = conn.execute("SELECT index_version, model_name, model_digest, dimensions FROM observation_topic_index").fetchone()
        return tuple(row.values()) if row else None

    def set_topic_embedding_identity(self, conn, identity):
        conn.execute("""
            INSERT INTO observation_topic_index (index_version, model_name, model_digest, dimensions)
            VALUES (%s, %s, %s, %s) ON CONFLICT (singleton) DO UPDATE
            SET index_version = EXCLUDED.index_version, model_name = EXCLUDED.model_name,
                model_digest = EXCLUDED.model_digest, dimensions = EXCLUDED.dimensions
        """, identity)

    def topic_embedding_due(self, conn, identity, limit):
        return conn.execute("""
            SELECT c.id, c.revision, c.survey_id, c.schema_id, c.origin, s.facility_id,
                   v.input_digest AS cached_input_digest, v.embedding AS cached_embedding
            FROM candidates c JOIN surveys s ON s.id = c.survey_id
            LEFT JOIN observation_topic_vectors v ON v.candidate_id = c.id
                AND (v.index_version, v.model_name, v.model_digest, v.dimensions) = (%s, %s, %s, %s)
            WHERE v.candidate_revision IS DISTINCT FROM c.revision AND c.status NOT IN ('on_hold', 'rejected')
                AND (c.aggregation_status IN ('included', 'partial')
                     OR (c.aggregation_status IS NULL AND c.status = 'confirmed'))
            ORDER BY c.record_order LIMIT %s
        """, (*identity, limit)).fetchall()

    def topic_embedding_neighbors(self, conn, row, identity, limit):
        return conn.execute("""
            SELECT c.id, c.revision, v.embedding FROM candidates c
            JOIN surveys s ON s.id = c.survey_id
            JOIN observation_topic_vectors v ON v.candidate_id = c.id AND v.candidate_revision = c.revision
            WHERE (s.facility_id, c.survey_id, c.schema_id, c.origin) = (%s, %s, %s, %s)
              AND (v.index_version, v.model_name, v.model_digest, v.dimensions) = (%s, %s, %s, %s)
              AND v.embedding IS NOT NULL AND c.status NOT IN ('rejected', 'on_hold')
            ORDER BY (c.id = %s) DESC, c.record_order DESC LIMIT %s
        """, (*[row[key] for key in ("facility_id", "survey_id", "schema_id", "origin")],
               *identity, row["id"], limit)).fetchall()

    def save_topic_embedding(self, conn, row, identity, input_digest, embedding):
        return bool(conn.execute("""
            INSERT INTO observation_topic_vectors (candidate_id, candidate_revision, index_version, model_name,
                                                    model_digest, dimensions, input_digest, embedding)
            SELECT c.id, c.revision, %s, %s, %s, %s, %s, %s FROM candidates c
            JOIN surveys s ON s.id = c.survey_id
            WHERE c.id = %s AND c.revision = %s
              AND (s.facility_id, c.survey_id, c.schema_id, c.origin) = (%s, %s, %s, %s)
            ON CONFLICT (candidate_id) DO UPDATE SET
                candidate_revision = EXCLUDED.candidate_revision, index_version = EXCLUDED.index_version,
                model_name = EXCLUDED.model_name, model_digest = EXCLUDED.model_digest,
                dimensions = EXCLUDED.dimensions, input_digest = EXCLUDED.input_digest, embedding = EXCLUDED.embedding
            WHERE (observation_topic_vectors.candidate_revision, observation_topic_vectors.index_version,
                   observation_topic_vectors.model_name, observation_topic_vectors.model_digest,
                   observation_topic_vectors.dimensions, observation_topic_vectors.input_digest)
               IS DISTINCT FROM (EXCLUDED.candidate_revision, EXCLUDED.index_version, EXCLUDED.model_name,
                                 EXCLUDED.model_digest, EXCLUDED.dimensions, EXCLUDED.input_digest)
        """, (*identity, input_digest, embedding, row["id"], row["revision"],
               *[row[key] for key in ("facility_id", "survey_id", "schema_id", "origin")])).rowcount)

    def _select(self, conn, kind, filters):
        definition = _RECORDS[kind]
        values = {"kind": kind} if definition.tagged else {}
        for field, value in filters.items():
            if value is None:
                continue
            if field == "status" and "state" in definition.fields:
                field = "state"
            if field != "id" and field not in definition.fields:
                return []
            values[field] = value
        clauses = [sql.SQL("{} = %s").format(sql.Identifier(field)) for field in values]
        where = sql.SQL(" WHERE ") + sql.SQL(" AND ").join(clauses) if clauses else sql.SQL("")
        query = sql.SQL("SELECT {} FROM {}{} ORDER BY record_order").format(
            sql.SQL(", ").join(map(sql.Identifier, ("id", "body", *definition.fields))), sql.Identifier(definition.table), where)
        records = []
        for row in conn.execute(query, tuple(values.values())):
            body = row.pop("body")
            records.append({**body, **{key: _decoded(value) for key, value in row.items()}})
        if records and definition.nested:
            self._load_nested(conn, kind, records)
        return records

    @staticmethod
    def _nested_by(conn, query, ids, parent, convert):
        grouped = defaultdict(list)
        for row in conn.execute(query, (ids,)):
            grouped[row[parent]].append(convert(row))
        return grouped

    def _load_nested(self, conn, kind, records):
        ids = [row["id"] for row in records]
        if kind == "conversation":
            def message(row):
                item = {**row["body"], "id": row["id"], "role": row["role"], "text": row["text"],
                        "created_at": _decoded(row["created_at"])}
                if row["client_message_id"] is not None:
                    item["client_message_id"] = row["client_message_id"]
                if row["in_reply_to"] is not None:
                    item["in_reply_to"] = row["in_reply_to"]
                return item

            messages = self._nested_by(conn, """SELECT id, conversation_id, role, text, client_message_id, in_reply_to, created_at, body
                FROM conversation_messages WHERE conversation_id = ANY(%s) ORDER BY position""", ids, "conversation_id", message)
            for row in records:
                row["messages"] = messages[row["id"]]
            return
        if kind == "candidate":
            evidence = self._nested_by(conn, """SELECT candidate_id, claimed_message_id, quote
                FROM candidate_evidence WHERE candidate_id = ANY(%s) ORDER BY position""",
                ids, "candidate_id", lambda row: {"message_id": row["claimed_message_id"], "quote": row["quote"]})
            history = self._nested_by(conn, """SELECT id, candidate_id, created_at, body
                FROM candidate_reviews WHERE candidate_id = ANY(%s) ORDER BY position""",
                ids, "candidate_id", self._history_record)
            for row in records:
                row["evidence"] = evidence[row["id"]]
                row["history"] = history[row["id"]]
            return
        links = self._nested_by(conn, """SELECT issue_id, candidate_id FROM issue_candidates
            WHERE issue_id = ANY(%s) ORDER BY position""", ids, "issue_id", lambda row: row["candidate_id"])
        history = self._nested_by(conn, """SELECT id, issue_id, created_at, body
            FROM issue_history WHERE issue_id = ANY(%s) ORDER BY position""", ids, "issue_id", self._history_record)
        for row in records:
            row["candidate_ids"] = links[row["id"]]
            row["history"] = history[row["id"]]

    @staticmethod
    def _history_record(row):
        return {**row["body"], "id": row["id"], "created_at": _decoded(row["created_at"])}

    @staticmethod
    def _upsert(conn, table, key, values):
        columns = tuple(values)
        assignments = [sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(field), sql.Identifier(field))
                       for field in columns if field not in key]
        query = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {}").format(
            sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)),
            sql.SQL(", ").join(sql.Placeholder() for _ in columns), sql.SQL(", ").join(map(sql.Identifier, key)),
            sql.SQL(", ").join(assignments))
        conn.execute(query, tuple(values.values()))

    def put(self, conn, kind, item):
        definition = _RECORDS[kind]
        row = {"id": item["id"]}
        if definition.tagged:
            row["kind"] = kind
        scope = item.get("scope", {})
        for field in definition.fields:
            value = item.get(field, scope.get(field))
            row[field] = _jsonb(value) if field in _JSON_FIELDS else value
        if kind == "survey" and row["facility_id"] == item["id"]:
            # The legacy start workflow creates a first survey and its implicit
            # facility together. Explicit shared facilities must already exist.
            conn.execute("INSERT INTO facilities (id, body) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                         (item["id"], _jsonb({"title": item.get("title", item["id"])})))
        if kind == "knowledge_version":
            existing = self.get(conn, kind, item["id"])
            if existing is not None:
                if existing != item:
                    raise ValueError("保存済みのナレッジ版は変更できません。新しい版を登録してください")
                return
        omitted = set(row) | set(definition.nested)
        if definition.tagged:
            # Some payloads have a domain-level kind in addition to storage kind.
            omitted.remove("kind")
        row["body"] = _jsonb({key: value for key, value in item.items() if key not in omitted})
        self._upsert(conn, definition.table, definition.key, row)
        if kind == "knowledge_source":
            conn.execute("""DELETE FROM knowledge_passage_embeddings
                WHERE facility_id = %s AND source_id = %s AND document_id <> %s""",
                         (item["facility_id"], item["id"], item["latest_document_id"]))
        elif kind == "conversation":
            self._put_messages(conn, item)
        elif kind == "candidate":
            self._put_evidence(conn, item)
            self._put_history(conn, "candidate_reviews", "candidate_id", item)
        elif kind == "improvement_issue":
            self._put_issue(conn, item)
        elif kind == "theme_relation":
            self._put_topic_members(conn, item)
        elif kind in ("summary", "summary_revision", "insight", "insight_revision"):
            self._put_summary_sources(conn, kind, item)

    def _put_messages(self, conn, item):
        typed = frozenset(("id", "role", "text", "created_at", "client_message_id", "in_reply_to"))
        existing = {row["id"]: row for row in conn.execute("""SELECT id, position, role, text, client_message_id,
            in_reply_to, created_at, body FROM conversation_messages WHERE conversation_id=%s""", (item["id"],))}
        for position, message in enumerate(item.get("messages", [])):
            base = {key: message.get(key) for key in typed}
            if message["id"] in existing:
                saved = existing.pop(message["id"])
                unchanged = all(_decoded(saved[key]) == value for key, value in base.items())
                if not unchanged or saved["position"] != position:
                    raise ValueError("保存済みの会話原文と発言順は変更できません")
                body = {key: value for key, value in message.items() if key not in typed}
                if body != saved["body"]:
                    conn.execute("UPDATE conversation_messages SET body=%s WHERE id=%s", (_jsonb(body), message["id"]))
            else:
                conn.execute("""INSERT INTO conversation_messages
                    (id, conversation_id, position, role, text, client_message_id, in_reply_to, created_at, body)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (message["id"], item["id"], position, message["role"], message["text"], message.get("client_message_id"),
                     message.get("in_reply_to"), message["created_at"], _jsonb({key: value for key, value in message.items() if key not in typed})))
        if existing:
            raise ValueError("保存済みの会話原文は削除できません")

    @staticmethod
    def _put_evidence(conn, item):
        existing = [(row["claimed_message_id"], row["quote"]) for row in conn.execute(
            "SELECT claimed_message_id, quote FROM candidate_evidence WHERE candidate_id=%s ORDER BY position", (item["id"],))]
        evidence = [(entry["message_id"], entry["quote"]) for entry in item.get("evidence", [])]
        if existing == evidence:
            return
        conn.execute("DELETE FROM candidate_evidence WHERE candidate_id=%s", (item["id"],))
        visitor_messages = {row["id"]: row["text"] for row in conn.execute(
            "SELECT id, text FROM conversation_messages WHERE conversation_id=%s AND role='user'", (item["conversation_id"],))}
        for position, (claimed_id, quote) in enumerate(evidence):
            verified_id = claimed_id if quote.strip() and quote in visitor_messages.get(claimed_id, "") else None
            conn.execute("""INSERT INTO candidate_evidence (candidate_id, conversation_id, position, claimed_message_id, message_id, quote)
                VALUES (%s, %s, %s, %s, %s, %s)""", (item["id"], item["conversation_id"], position, claimed_id, verified_id, quote))

    @staticmethod
    def _put_history(conn, table, parent, item):
        statement = sql.SQL("INSERT INTO {} (id, {}, position, created_at, actor_id, body) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING").format(
            sql.Identifier(table), sql.Identifier(parent))
        for position, entry in enumerate(item.get("history", [])):
            actor_id = entry.get("actor_id") or (entry.get("actor_identity") if entry.get("actor_kind") == "staff" else None)
            conn.execute(statement, (entry["id"], item["id"], position, entry["created_at"], actor_id,
                                     _jsonb({key: value for key, value in entry.items() if key not in ("id", "created_at")})))

    def _put_issue(self, conn, item):
        for position, candidate_id in enumerate(item.get("candidate_ids", [])):
            conn.execute("""INSERT INTO issue_candidates (issue_id, survey_id, candidate_id, position)
                VALUES (%s, %s, %s, %s) ON CONFLICT (issue_id, candidate_id) DO NOTHING""",
                (item["id"], item["survey_id"], candidate_id, position))
        self._put_history(conn, "issue_history", "issue_id", item)

    @staticmethod
    def _put_topic_members(conn, item):
        conn.execute("DELETE FROM topic_members WHERE topic_id=%s", (item["id"],))
        for position, candidate_id in enumerate(item["member_ids"]):
            conn.execute("""INSERT INTO topic_members (kind, topic_id, survey_id, candidate_id, position)
                VALUES ('theme_relation', %s, %s, %s, %s)""", (item["id"], item["survey_id"], candidate_id, position))

    @staticmethod
    def _put_summary_sources(conn, kind, item):
        conn.execute("DELETE FROM summary_sources WHERE kind=%s AND summary_id=%s", (kind, item["id"]))
        revisions = item.get("source_revisions")
        if revisions is None:
            revisions = {source["candidate_id"]: source["revision"] for source in item.get("sources", [])}
        for candidate_id, revision in revisions.items():
            conn.execute("""INSERT INTO summary_sources (kind, summary_id, survey_id, candidate_id, revision)
                VALUES (%s, %s, %s, %s, %s)""", (kind, item["id"], item["survey_id"], candidate_id, revision))

    def knowledge_source_by_external(self, conn, facility_id, external_id):
        row = conn.execute("SELECT id FROM knowledge_sources WHERE facility_id=%s AND external_id=%s",
                           (facility_id, external_id)).fetchone()
        return self.get(conn, "knowledge_source", row["id"]) if row else None

    def knowledge_source_count(self, conn, facility_id):
        return conn.execute("SELECT COUNT(*) AS count FROM knowledge_sources WHERE facility_id=%s",
                            (facility_id,)).fetchone()["count"]

    def search_knowledge_ids(self, conn, facility_id, ids, terms):
        if not terms or not ids:
            return set()
        rows = conn.execute("""SELECT id FROM knowledge_versions
            WHERE facility_id = %s AND id = ANY(%s)
            AND EXISTS (SELECT 1 FROM unnest(%s::text[]) AS term(value)
                        WHERE strpos(lower(title || chr(10) || content), lower(term.value)) > 0)
            LIMIT 200""", (facility_id, ids, terms))
        return {row["id"] for row in rows}

    def load_knowledge_embeddings(self, facility_id, document_ids, index_version, identity):
        try:
            with self.connection() as conn:
                return {(row["document_id"], row["excerpt_start"], row["excerpt_end"]): row["embedding"]
                        for row in conn.execute("""
                    SELECT e.document_id, e.excerpt_start, e.excerpt_end, e.embedding
                    FROM knowledge_passage_embeddings AS e
                    JOIN knowledge_sources AS s ON (s.facility_id, s.id, s.latest_document_id)
                        = (e.facility_id, e.source_id, e.document_id)
                    JOIN knowledge_versions AS d ON d.id = e.document_id
                    WHERE e.facility_id = %s AND e.document_id = ANY(%s)
                        AND (e.index_version, e.model_name, e.model_digest, e.dimensions) = (%s, %s, %s, %s)
                        AND d.status = 'active'
                        AND (d.effective_from IS NULL OR d.effective_from <= (now() AT TIME ZONE 'Asia/Tokyo')::date)
                        AND (d.effective_to IS NULL OR d.effective_to >= (now() AT TIME ZONE 'Asia/Tokyo')::date)
                    """, (facility_id, list(document_ids), index_version, *identity))}
        except (psycopg.Error, PoolClosed, PoolTimeout):
            _LOG.warning("Could not load the derived knowledge embedding index")
            return {}

    def save_knowledge_embeddings(self, facility_id, index_version, identity, rows):
        # Use the same write lock as source revision updates. A background task
        # can finish encoding an older version after the new version is saved.
        try:
            with self.transaction() as conn, conn.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO knowledge_passage_embeddings
                        (facility_id, source_id, document_id, index_version, model_name, model_digest,
                         dimensions, excerpt_start, excerpt_end, embedding)
                    SELECT d.facility_id, d.source_id, d.id, %s, %s, %s, %s, %s, %s, %s
                    FROM knowledge_versions AS d
                    JOIN knowledge_sources AS s ON (s.facility_id, s.id, s.latest_document_id)
                        = (d.facility_id, d.source_id, d.id)
                    WHERE d.facility_id = %s AND d.id = %s AND d.status = 'active'
                        AND (d.effective_from IS NULL OR d.effective_from <= (now() AT TIME ZONE 'Asia/Tokyo')::date)
                        AND (d.effective_to IS NULL OR d.effective_to >= (now() AT TIME ZONE 'Asia/Tokyo')::date)
                        AND %s <= char_length(d.content)
                    ON CONFLICT (facility_id, document_id, index_version, model_name, model_digest,
                                 dimensions, excerpt_start, excerpt_end)
                    DO UPDATE SET embedding = EXCLUDED.embedding
                    """, [(index_version, *identity, start, end, data, facility_id, document_id, end)
                          for document_id, start, end, data in rows])
        except (psycopg.Error, PoolClosed, PoolTimeout):
            _LOG.warning("Could not save the derived knowledge embedding index")
