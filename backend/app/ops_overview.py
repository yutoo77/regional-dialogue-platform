"""Read-only operational rollups over recorded spans and current business state."""
from datetime import datetime, timedelta, timezone
import math
import time

from .telemetry import metrics


_MAX_RECENT = 80
_IO_REASONS = {"timeout", "rate_limit", "http_status", "ledger_unavailable", "connection_or_validation",
               "connection_failed", "connection_timed_out", "provider_error"}
_STOPPED_ERRORS = {"cancelled", "interrupted", "browser_disconnected", "budget_denied", "approval_denied"}
_OUTCOME_PRIORITY = {"skipped": 0, "ok": 1, "fallback": 2, "held": 3, "error": 4}
_JST = timezone(timedelta(hours=9))


class Usage:
    def __init__(self):
        self.totals = {"requests": 0, "denied": 0, "token_usage_known": 0, "reservation_known": 0,
                       "estimate_known": 0, "input_tokens": None, "output_tokens": None,
                       "reserved_usd": None, "estimate_usd": None, "billed_usd": None,
                       "cached_tokens": None, "reasoning_tokens": None}

    def record(self, attrs):
        totals = self.totals
        totals["token_usage_known"] += attrs.get("usage_observed", "input_tokens" in attrs and "output_tokens" in attrs)
        totals["estimate_known"] += attrs.get("estimate_observed", "estimate_usd" in attrs)
        totals["reservation_known"] += "reserved_usd" in attrs
        for key in ("input_tokens", "output_tokens", "reserved_usd", "estimate_usd", "cached_tokens", "reasoning_tokens"):
            if key in attrs:
                totals[key] = (totals[key] or 0) + attrs[key]


def _expired_count(conn, facility, as_of):
    today = datetime.fromtimestamp(as_of, _JST).date()
    return conn.execute("""SELECT count(*) AS count FROM knowledge_sources s
        JOIN knowledge_versions v ON (v.id, v.source_id, v.facility_id)=(s.latest_document_id, s.id, s.facility_id)
        WHERE s.facility_id=%s AND v.status='active' AND v.effective_to < %s""", (facility, today)).fetchone()["count"]


def _technical_failure(row):
    return row["outcome"] == "error" and row["attributes"].get("reason") not in _STOPPED_ERRORS


def _visitor_operation(row):
    return row["name"] == "turn.request" or (row["name"] == "turn.reply" and row["parent_id"] is None)


def _operation(row):
    return _visitor_operation(row) or row["name"] in {"guidance", "worker.job", "schema.setup", "schema.propose"}


def _as_public(row):
    return {key: value for key, value in row.items() if key != "facility"}


class Overview:
    def __init__(self, since, as_of, hours):
        self.since = since
        self.bucket = 900 if hours <= 4 else 14400 if hours <= 48 else 86400
        self.trend = [{"start": since + index * self.bucket, "count": 0, "errors": 0, "held": 0}
                      for index in range(math.ceil((as_of - since) / self.bucket))]
        self.usage = Usage()
        self.trace_heads = {}
        self.alerts = {}
        self.model_failures = {}
        self.terminal_failures = set()
        self.user_failures = {}
        self.attributed_failures = set()
        self.activity = {"typed_replies": 0, "routed_to_guidance": 0, "guidance": 0, "searched_again": 0}
        self.spans = 0
        self.unscoped_spans = 0
        self.dropped_spans = 0
        self.data_modes = {"llm": 0, "demo": 0, "unknown": 0}

    def alert(self, code, severity, destination, count, trace_id=None):
        if count:
            existing = self.alerts.get(code)
            if existing:
                existing["count"] += count
            else:
                self.alerts[code] = {"code": code, "severity": severity, "destination": destination, "count": count,
                                     **({"trace_id": trace_id} if trace_id else {})}

    def _observe_trace(self, row):
        trace_id, outcome = row["trace_id"], row["outcome"]
        if trace_id not in self.trace_heads:
            # Rows arrive newest first. Keep only recent trace heads for the UI,
            # but scan every row for rollups and operator signals.
            if len(self.trace_heads) > _MAX_RECENT:
                return
            self.trace_heads[trace_id] = {"row": row, "status": None, "has_problem": False}
        head = self.trace_heads[trace_id]
        if row["parent_id"] is None or (row["name"] == "worker.job" and head["row"]["parent_id"] is not None):
            head["row"] = row
        if outcome in {"error", "held", "fallback"}:
            head["has_problem"] = True
        if _operation(row):
            reported = ("skipped" if outcome == "error" and not _technical_failure(row) else outcome)
            if head["status"] is None or _OUTCOME_PRIORITY.get(reported, 0) > _OUTCOME_PRIORITY.get(head["status"], 0):
                head["status"] = reported

    def observe(self, rows):
        for row in rows:
            self.spans += 1
            self.unscoped_spans += row["survey_id"] is None
            attrs, name, trace = row["attributes"], row["name"], row["trace_id"]
            self.dropped_spans += attrs.get("dropped_spans", 0)
            mode = attrs.get("data_mode")
            self.data_modes[mode if mode in {"llm", "demo"} else "unknown"] += 1
            self._observe_trace(row)
            if _visitor_operation(row):
                index = min(len(self.trend) - 1, int((row["started_at"] - self.since) / self.bucket))
                point = self.trend[index]
                point["count"] += 1
                point["errors"] += _technical_failure(row)
                point["held"] += row["outcome"] == "held"
            if name == "turn.reply":
                self.activity["typed_replies"] += 1
                self.activity["routed_to_guidance"] += attrs.get("route") == "guidance"
            if name == "guidance":
                self.activity["guidance"] += 1
                self.activity["searched_again"] += attrs.get("attempts", 0) > 1
                reason = attrs.get("reason")
                if reason in {"search_failed", "search_unavailable"}:
                    self.alert("search_unavailable", "error", "knowledge", 1, trace)
                    self.attributed_failures.add(trace)
            if name == "provider.call":
                self.usage.totals["requests"] += 1
                self.usage.record(attrs)
            elif name == "provider.denied":
                self.usage.totals["denied"] += 1

            reason = attrs.get("reason")
            if reason == "budget_denied" and name == "provider.denied":
                self.alert("budget_exhausted", "warning", "device", 1, trace)
                self.attributed_failures.add(trace)
            if name in {"provider.call", "provider.denied"} and reason in _IO_REASONS:
                self.model_failures[trace] = self.model_failures.get(trace, 0) + 1
            if _operation(row) and _technical_failure(row):
                self.terminal_failures.add(trace)
                if _visitor_operation(row) or name in {"schema.setup", "schema.propose"}:
                    self.user_failures[trace] = self.user_failures.get(trace, 0) + 1
            yield row

    def complete(self, worker, queue, expired, worker_mode):
        for trace, count in self.model_failures.items():
            if trace in self.terminal_failures:
                self.alert("model_unavailable", "error", "device", count, trace)
                self.attributed_failures.add(trace)
        for trace, count in self.user_failures.items():
            if trace not in self.attributed_failures:
                self.alert("processing_failed", "error", "review", count, trace)
        self.alert("documents_expired", "warning", "knowledge", expired)
        waiting = sum(row["overdue_count"] for row in queue if row["state"] == "queued")
        pending = sum(row["count"] for row in queue if row["state"] in {"queued", "running"})
        failed = sum(row["recent_failed_count"] for row in queue if row["state"] == "failed")
        self.alert("jobs_failed", "warning", "review", failed)
        if pending and worker_mode == "disabled":
            self.alert("generation_paused", "warning", "review", pending)
        elif (pending and worker["state"] == "stale") or (waiting and worker["state"] == "unknown"):
            self.alert("worker_unconfirmed", "warning", "review", pending)
        else:
            self.alert("jobs_waiting", "warning", "review", waiting)


def _check_survey(conn, diagnostics, facility, survey):
    if survey and (not diagnostics.pg or not conn.execute(
        "SELECT 1 FROM surveys WHERE id=%s AND facility_id=%s", (survey, facility),
    ).fetchone()):
        raise LookupError("Unknown survey")


def read_overview(diagnostics, facility, *, hours, survey, subject, data_mode, worker_mode):
    as_of = time.time()
    since = as_of - min(hours * 3600, diagnostics.keep_days * 86400)
    overview = Overview(since, as_of, hours)
    with diagnostics.store.connection() as conn:
        _check_survey(conn, diagnostics, facility, survey)
        rows = diagnostics.read_rows(conn, facility, since, as_of, survey=survey, subject=subject)
        aggregates = metrics(overview.observe(rows))
        unscoped = diagnostics.unscoped_count(conn, facility, since, as_of, subject) if survey else overview.unscoped_spans
        worker = {**diagnostics.worker(conn, as_of, worker_mode), "mode": worker_mode}
        queue = diagnostics.queue(conn, facility, since, as_of, survey=survey, subject=subject)
        expired = _expired_count(conn, facility, as_of) if diagnostics.pg and not (survey or subject) else 0
    overview.complete(worker, queue, expired, worker_mode)
    heads = list(overview.trace_heads.values())
    alerts = sorted(overview.alerts.values(), key=lambda item: (item["severity"] != "error", item["code"]))
    last_failure = diagnostics.last_write_failure(facility)
    return {"scope": {"facility_id": facility, "survey_id": survey, "subject": subject, "hours": hours,
                      "since": since, "data_as_of": as_of}, "data_mode": data_mode,
            "state": "attention" if alerts else "observed" if overview.spans else "unobserved", "alerts": alerts,
            "coverage": {"spans": overview.spans, "unscoped_spans": unscoped, "dropped_spans": overview.dropped_spans,
                         "last_write_failure_at": last_failure if last_failure is not None and last_failure >= since else None,
                         "retention_limited": hours > diagnostics.keep_days * 24, "data_modes": overview.data_modes},
            "sample_size": overview.spans, "truncated": False, "retention_days": diagnostics.keep_days,
            "metrics": aggregates, "traces_truncated": len(heads) > _MAX_RECENT,
            "traces": [{**_as_public(head["row"]), "has_problem": head["has_problem"], "status": head["status"] or head["row"]["outcome"]}
                       for head in heads[:_MAX_RECENT]], "worker": worker, "queue": queue, "activity": overview.activity,
            "usage": overview.usage.totals,
            "trend": overview.trend, "trend_interval_seconds": overview.bucket}


def read_trace(diagnostics, facility, trace_id, *, survey=None, subject=None):
    as_of = time.time()
    with diagnostics.store.connection() as conn:
        _check_survey(conn, diagnostics, facility, survey)
        rows = list(diagnostics.read_rows(conn, facility, as_of - diagnostics.keep_days * 86400, as_of,
                                          trace=trace_id, survey=survey, subject=subject, limit=1001))
    if not rows:
        raise LookupError("Unknown trace")
    retained = rows[:1000]
    known_ids = {row["span_id"] for row in retained}
    return {"spans": [_as_public(row) for row in reversed(retained)], "truncated": len(rows) > len(retained),
            "dropped_spans": sum(row["attributes"].get("dropped_spans", 0) for row in retained),
            "missing_parents": len({row["parent_id"] for row in retained if row["parent_id"] and row["parent_id"] not in known_ids})}
