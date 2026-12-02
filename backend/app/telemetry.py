"""Local, allowlisted technical traces. No visitor content or outbound exporter."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
import json
import logging
import math
import os
import re
import time
from uuid import uuid4


_active = ContextVar("rdp_diagnostic_span", default=None)
_logger = logging.getLogger(__name__)
_safe_id = re.compile(r"[a-zA-Z0-9_.:-]{1,80}\Z")
_uuid = re.compile(r"[0-9a-f]{32}\Z")
_outcomes = {"ok", "error", "held", "fallback", "skipped"}
_labels = set("""route method reason search_method embedding_status evidence_status policy answer_mode task
    model effort prompt_version call_id turn_ref job_ref data_mode""".split())
_numbers = set("""candidates attempts citations confirmed queue_ms input_tokens output_tokens cached_tokens reasoning_tokens
    estimate_usd http_status reserved_usd count dropped_spans
    usage_observed estimate_observed""".split())
_reasons = set("""no_evidence no_searchable_documents no_candidates unknown fallback search_failed search_unavailable source_changed summary_source_changed
    source_conflict question_unclear source_expired source_future live_state_unknown no_eligible_statements provider_unsupported
    generation_failed invalid_answer response_failed uncited_facility_claim claim_not_equivalent required_sentence_omitted
    assessed_sufficient assessment_unavailable assessment_failed invalid_assessment_quote retry_exhausted repeat_search
    timeout rate_limit http_status output_validation connection_or_validation budget_denied ledger_unavailable approval_denied
    connection_failed connection_timed_out browser_disconnected guidance_discarded provider_error provider_close_unconfirmed
    interrupted no_signal warming unavailable query_failed no_current_quote cancelled stale invalid_output worker_failure""".split())


def _metadata(values):
    result = {}
    for key, value in values.items():
        if key in _numbers and type(value) in (int, float) and 0 <= value < 1e12:
            result[key] = value
        elif key in _labels and isinstance(value, str) and _safe_id.fullmatch(value) and not value.lower().startswith("sk-"):
            if key == "reason" and value not in _reasons:
                value = "unknown"
            if key not in {"call_id", "turn_ref", "job_ref"} or _uuid.fullmatch(value):
                result[key] = value
    return result


def subject_id(identifier):
    return sha256(f"rdp-ops/v1/{identifier}".encode()).hexdigest()[:32] if identifier else None


@dataclass
class Trace:
    sink: object
    facility: str
    subject: str | None
    trace_id: str
    survey: str | None = None
    rows: list = field(default_factory=list)
    dropped: int = 0


@dataclass
class Span:
    trace: Trace | None = None
    span_id: str = ""
    outcome: str = "ok"
    attributes: dict = field(default_factory=dict)

    def mark(self, outcome="ok", **attributes):
        if self.trace:
            self.outcome = outcome if outcome in _outcomes else "error"
            self.attributes.update(_metadata(attributes))

    def bind_survey(self, survey):
        if self.trace and self.trace.survey is None:
            self.trace.survey = survey


def link():
    parent = _active.get()
    return {"trace_id": parent.trace.trace_id, "span_id": parent.span_id} if parent else None


def update(outcome, **attributes):
    if active := _active.get():
        active.mark(outcome, **attributes)


@contextmanager
def span(name, *, sink=None, facility=None, subject=None, survey=None, parent=None, **attributes):
    caller = _active.get()
    if caller is None and (not sink or not facility):
        yield Span()
        return
    upstream = parent or {}
    trace = caller.trace if caller else Trace(sink, facility, subject_id(subject),
                                             upstream.get("trace_id") or uuid4().hex, survey)
    parent_id = caller.span_id if caller else upstream.get("span_id")
    active = Span(trace, uuid4().hex)
    active.mark(**attributes)
    token = _active.set(active)
    started, clock = time.time(), time.perf_counter()
    try:
        yield active
    except BaseException as error:
        active.mark("error", reason="cancelled" if type(error).__name__ == "CancelledError" else "unknown")
        raise
    finally:
        _active.reset(token)
        if caller is None and trace.dropped:
            active.attributes["dropped_spans"] = trace.dropped
        _append(active, name, parent_id, started, (time.perf_counter() - clock) * 1000, terminal=caller is None)
        if caller is None:
            sink.write([(*row, trace.survey) for row in trace.rows])


def _append(active, name, parent_id, started, elapsed, *, terminal=False):
    trace = active.trace
    # Leave the last slot for the completed root or independent Worker span.
    if not terminal and len(trace.rows) >= 511:
        trace.dropped += 1
        return
    if mode := getattr(trace.sink, "data_mode", None):
        active.attributes["data_mode"] = mode
    trace.rows.append((trace.facility, trace.trace_id, active.span_id, parent_id, trace.subject, name, started,
                       round(elapsed, 3), active.outcome, json.dumps(active.attributes, separators=(",", ":"))))


def event(name, *, elapsed_ms=0, outcome="ok", **attributes):
    caller = _active.get()
    if caller:
        child = Span(caller.trace, uuid4().hex)
        child.mark(outcome, **attributes)
        _append(child, name, caller.span_id, time.time() - elapsed_ms / 1000, elapsed_ms)


def provider_call(context, *, state, usage=None, reason=None, elapsed_ms=0, status=None, reserved=None):
    if _active.get() is None:
        return
    from .model_policy import MODEL_POLICIES
    settings = context["settings"]
    model = context["model"]
    usage = usage if isinstance(usage, dict) else {}
    values = _metadata({"input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens")})
    for field, detail, name in (("cached_tokens", "prompt_tokens_details", "cached_tokens"),
                                ("reasoning_tokens", "completion_tokens_details", "reasoning_tokens")):
        row = usage.get(detail)
        if isinstance(row, dict):
            values[name] = row.get(field)
    if reserved is not None and "input_tokens" in values and "output_tokens" in values and model in MODEL_POLICIES:
        policy = MODEL_POLICIES[model]
        values["estimate_usd"] = (values["input_tokens"] * policy["input_usd_per_million"] +
                                  values["output_tokens"] * policy["output_usd_per_million"]) / 1_000_000
    event("provider.call" if state != "denied" else "provider.denied", elapsed_ms=elapsed_ms,
          outcome="ok" if state == "succeeded" else "error", call_id=context["call_id"], task=context["task"],
          model=model, effort=settings.get("reasoning_effort"), prompt_version=settings.get("prompt_version"),
          reason=reason, http_status=status, reserved_usd=reserved, **values)


class Diagnostics:
    """Persist completed spans in the existing database, independent of business writes."""
    def __init__(self, store, *, data_mode=None):
        self.store = store
        self.data_mode = data_mode if data_mode in {"demo", "llm"} else None
        self.pg = hasattr(store, "diagnostic_write")
        self.bind = "%s" if self.pg else "?"
        self.keep_days = int(os.getenv("RDP_OPS_RETENTION_DAYS", "14"))
        if not 1 <= self.keep_days <= 90:
            raise ValueError("RDP_OPS_RETENTION_DAYSは1〜90日にしてください。")
        self._last_heartbeat = -60.0
        self._last_cleanup = None
        self._last_error = None
        self._failure_by_facility = {}
        if not self.pg:
            with store.transaction() as conn:
                conn.executescript("""CREATE TABLE IF NOT EXISTS rdp_ops_spans (
                    facility text, trace_id text, span_id text PRIMARY KEY, parent_id text, subject text,
                    name text, started_at real, duration_ms real, outcome text, attributes text, survey_id text);
                    CREATE TABLE IF NOT EXISTS rdp_ops_heartbeat (component text PRIMARY KEY, seen_at real);
                """)
                if not any(row["name"] == "survey_id" for row in conn.execute("PRAGMA table_info(rdp_ops_spans)")):
                    conn.execute("ALTER TABLE rdp_ops_spans ADD COLUMN survey_id text")

    @classmethod
    def enabled(cls, store, *, data_mode=None):
        return cls(store, data_mode=data_mode) if os.getenv("RDP_OPS_ENABLED", "false").strip().lower() == "true" else None

    def _sql(self, pattern):
        return pattern.replace("?", self.bind)

    def _write(self):
        return self.store.diagnostic_write() if self.pg else self.store.transaction()

    def _warn(self, error):
        clock = time.monotonic()
        if self._last_error is None or clock - self._last_error >= 60:
            self._last_error = clock
            _logger.warning("RDP diagnostic write unavailable (%s)", type(error).__name__)

    def write(self, rows):
        try:
            with self._write() as conn, conn.cursor() if self.pg else _sqlite_cursor(conn) as cursor:
                cursor.executemany(self._sql("""INSERT INTO rdp_ops_spans (facility, trace_id, span_id, parent_id, subject,
                    name, started_at, duration_ms, outcome, attributes, survey_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT DO NOTHING"""), rows)
        except Exception as error:
            for facility in {row[0] for row in rows}:
                self._failure_by_facility[facility] = time.time()
            self._warn(error)

    def last_write_failure(self, facility):
        return self._failure_by_facility.get(facility)

    def heartbeat(self, component):
        clock = time.monotonic()
        if clock - self._last_heartbeat < 30:
            return
        self._last_heartbeat = clock
        stamp = time.time()
        try:
            with self._write() as conn:
                conn.execute(self._sql("INSERT INTO rdp_ops_heartbeat VALUES (?,?) ON CONFLICT (component) "
                                       "DO UPDATE SET seen_at=excluded.seen_at"), (component, stamp))
                if self._last_cleanup is None or clock - self._last_cleanup >= 60:
                    conn.execute(self._sql("DELETE FROM rdp_ops_spans WHERE span_id IN (SELECT span_id FROM rdp_ops_spans "
                                           "WHERE started_at < ? ORDER BY started_at LIMIT 2000)"), (stamp - self.keep_days * 86400,))
                    self._last_cleanup = clock
        except Exception as error:
            self._warn(error)

    def _scope(self, facility, since, as_of, *, trace=None, subject=None, survey=None):
        where = ["facility=?", "started_at>=?", "started_at<=?"]
        params = [facility, since, as_of]
        for column, value in (("trace_id", trace), ("subject", subject), ("survey_id", survey)):
            if value:
                where.append(column + "=?")
                params.append(value)
        return " AND ".join(where), params

    def read_rows(self, conn, facility, since, as_of, *, trace=None, subject=None, survey=None, limit=None,
                  name=None, outcome=None, candidates=None, trace_ids=None, analytics=False):
        scope, params = self._scope(facility, since, as_of, trace=trace, subject=subject, survey=survey)
        if candidates:
            # A conservative preselection. The canonical classifier receives every
            # scoped span of each candidate, including its successful parent.
            # Guidance can preserve a search error under a non-error outcome.
            reason = "attributes::json->>'reason'" if self.pg else "json_extract(attributes,'$.reason')"
            possible = "outcome='held'" if candidates == "held" else (
                "outcome='error' OR (name='guidance' AND " + reason + " IN ('search_failed','search_unavailable'))"
            )
            scope += " AND trace_id IN (SELECT trace_id FROM rdp_ops_spans WHERE " + scope + " AND (" + possible + "))"
            params += params.copy()
        if trace_ids is not None:
            if not trace_ids:
                return
            scope += " AND trace_id IN (" + ",".join("?" for _ in trace_ids) + ")"
            params.extend(trace_ids)
        if name:
            scope += " AND name=?"
            params.append(name)
        if outcome:
            scope += " AND outcome=?"
            params.append(outcome)
        columns = "parent_id, name, started_at, duration_ms, outcome, attributes, survey_id" if analytics else "*"
        query = "SELECT " + columns + " FROM rdp_ops_spans WHERE " + scope
        if not analytics:
            query += " ORDER BY started_at DESC, span_id"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        # API rollups scan all scoped retained rows. A server cursor bounds transfer batches.
        with (conn.cursor(name="rdp_ops_rollup") if self.pg and limit is None else
              conn.cursor() if self.pg else _sqlite_cursor(conn)) as cursor:
            cursor.execute(self._sql(query), params)
            for row in cursor:
                yield {**dict(row), "attributes": json.loads(row["attributes"])}

    def unscoped_count(self, conn, facility, since, as_of, subject=None):
        scope, params = self._scope(facility, since, as_of, subject=subject)
        return conn.execute(self._sql("SELECT count(*) AS count FROM rdp_ops_spans WHERE " + scope +
                                      " AND survey_id IS NULL"), params).fetchone()["count"]

    def rows(self, facility, *, hours=24, trace=None, subject=None, survey=None, limit=5001):
        as_of = time.time()
        since = as_of - min(hours * 3600, self.keep_days * 86400)
        with self.store.connection() as conn:
            return list(self.read_rows(conn, facility, since, as_of, trace=trace, subject=subject, survey=survey, limit=limit))

    def worker(self, conn, as_of, mode):
        row = conn.execute(self._sql("SELECT seen_at FROM rdp_ops_heartbeat WHERE component=?"), ("worker-" + mode,)).fetchone()
        seen = row["seen_at"] if row else None
        age = round(max(0, as_of - seen)) if seen is not None else None
        return {"age_seconds": age, "state": "unknown" if age is None else "stale" if age > 360 else "recent",
                "scope": "deployment"}

    def queue(self, conn, facility, since, as_of, *, survey=None, subject=None):
        if not self.pg:
            return []
        from datetime import datetime, timezone

        scope, params = ["surveys.facility_id=%s"], [facility]
        if survey:
            scope.append("jobs.survey_id=%s")
            params.append(survey)
        if subject:
            scope.append("left(encode(sha256(convert_to('rdp-ops/v1/' || jobs.conversation_id, 'UTF8')), 'hex'), 32)=%s")
            params.append(subject)
        rows = conn.execute("""SELECT jobs.task,
                CASE WHEN jobs.body->>'skip_reason' = 'summary_source_changed' THEN 'skipped' ELSE jobs.state END AS state,
                count(*) AS count,
                min(jobs.updated_at) FILTER (WHERE jobs.state='queued') AS oldest_queued,
                count(*) FILTER (WHERE jobs.state='queued' AND jobs.updated_at <= %s) AS overdue_count,
                count(*) FILTER (WHERE jobs.state='failed'
                    AND jobs.body->>'skip_reason' IS DISTINCT FROM 'summary_source_changed'
                    AND jobs.updated_at >= %s) AS recent_failed_count
                FROM jobs JOIN surveys ON jobs.survey_id=surveys.id WHERE """ + " AND ".join(scope) +
                " GROUP BY 1, 2 ORDER BY 1, 2",
                (datetime.fromtimestamp(as_of - 300, timezone.utc), datetime.fromtimestamp(since, timezone.utc), *params))
        return [{"task": row["task"], "state": row["state"], "count": row["count"],
                 "overdue_count": row["overdue_count"],
                 "recent_failed_count": row["recent_failed_count"],
                 "oldest_queued_seconds": round(max(0, as_of - row["oldest_queued"].timestamp()))
                 if row["oldest_queued"] else None} for row in rows]



@contextmanager
def _sqlite_cursor(conn):
    cursor = conn.cursor()
    try:
        yield cursor
    finally:
        cursor.close()


def metrics(rows):
    groups = {}
    for item in rows:
        attrs = item["attributes"]
        mode = attrs.get("data_mode")
        key = (item["name"], attrs.get("task"), attrs.get("model"), attrs.get("effort"), attrs.get("prompt_version"),
               mode if mode in {"llm", "demo"} else "unknown")
        group = groups.setdefault(key, {"count": 0, "outcomes": {}, "reasons": {}, "latencies": [],
                                       "queue_latencies": [], "retried": 0, "token_usage_known": 0,
                                       "estimate_known": 0, "reservation_known": 0})
        group["count"] += 1
        group["latencies"].append(item["duration_ms"])
        for counter, label in (("outcomes", item["outcome"]), ("reasons", attrs.get("reason"))):
            if label:
                group[counter][label] = group[counter].get(label, 0) + 1
        group["retried"] += (item["name"] in {"turn.reply", "worker.job"} and
                             item["outcome"] != "skipped" and attrs.get("attempts", 0) > 1)
        if "queue_ms" in attrs:
            group["queue_latencies"].append(attrs["queue_ms"])
        group["token_usage_known"] += "input_tokens" in attrs and "output_tokens" in attrs
        group["estimate_known"] += "estimate_usd" in attrs
        group["reservation_known"] += "reserved_usd" in attrs
        for attr in ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens", "estimate_usd", "reserved_usd"):
            if attr in attrs:
                group[attr] = group.get(attr, 0) + attrs[attr]
    result = []
    for (name, task, model, effort, prompt_version, mode), group in groups.items():
        times = sorted(group.pop("latencies"))
        waiting = sorted(group.pop("queue_latencies"))
        result.append({"name": name, "task": task, "model": model, "effort": effort, "prompt_version": prompt_version,
                       "data_mode": mode, "queue_known": len(waiting), **group,
                       "queue_p95_ms": waiting[math.ceil(len(waiting) * .95) - 1] if waiting else None,
                       "p50_ms": times[math.ceil(len(times) * .5) - 1], "p95_ms": times[math.ceil(len(times) * .95) - 1]})
    return sorted(result, key=lambda group: (-group["count"], group["name"]))
