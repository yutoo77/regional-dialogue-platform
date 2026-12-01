"""Read-only operational rollups over recorded spans and current business state."""
import math
import time

from .ops_current import current_documents, current_jobs
from .ops_history import IncidentHistory, TraceHistory, public_span, technical_failure, visitor_operation
from .telemetry import metrics


_MAX_RECENT = 80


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


class Overview:
    def __init__(self, since, as_of, hours):
        self.since = since
        self.bucket = 900 if hours <= 4 else 14400 if hours <= 48 else 86400
        self.trend = [{"start": since + index * self.bucket, "count": 0, "errors": 0, "held": 0}
                      for index in range(math.ceil((as_of - since) / self.bucket))]
        self.usage = Usage()
        self.traces = TraceHistory(_MAX_RECENT + 1)
        self.history = IncidentHistory()
        self.activity = {"typed_replies": 0, "routed_to_guidance": 0, "guidance": 0, "searched_again": 0}
        self.spans = 0
        self.unscoped_spans = 0
        self.dropped_spans = 0
        self.data_modes = {"llm": 0, "demo": 0, "unknown": 0}

    def observe(self, rows):
        for row in rows:
            self.spans += 1
            self.unscoped_spans += row["survey_id"] is None
            attrs, name = row["attributes"], row["name"]
            self.dropped_spans += attrs.get("dropped_spans", 0)
            mode = attrs.get("data_mode")
            self.data_modes[mode if mode in {"llm", "demo"} else "unknown"] += 1
            self.traces.observe(row)
            self.history.observe(row)
            if visitor_operation(row):
                index = min(len(self.trend) - 1, int((row["started_at"] - self.since) / self.bucket))
                point = self.trend[index]
                point["count"] += 1
                point["errors"] += technical_failure(row)
                point["held"] += row["outcome"] == "held"
            if name == "turn.reply":
                self.activity["typed_replies"] += 1
                self.activity["routed_to_guidance"] += attrs.get("route") == "guidance"
            if name == "guidance":
                self.activity["guidance"] += 1
                self.activity["searched_again"] += attrs.get("attempts", 0) > 1
            if name == "provider.call":
                self.usage.totals["requests"] += 1
                self.usage.record(attrs)
            elif name == "provider.denied":
                self.usage.totals["denied"] += 1
            yield row


def _current_alerts(documents, jobs, worker):
    counts = jobs["by_reason"]
    waiting_code = "jobs_waiting" if worker["state"] == "recent" else "worker_unconfirmed"
    return [{"code": code, "count": count, "destination": target, "severity": "warning"} for code, count, target in (
        ("documents_expired", documents["total"], "knowledge"),
        ("jobs_failed", counts.get("failed", 0), "review"),
        ("jobs_stalled", counts.get("lease_expired", 0), "review"),
        ("jobs_unconfirmed", counts.get("lease_unknown", 0), "review"),
        (waiting_code, counts.get("queued_overdue", 0) + counts.get("worker_unconfirmed", 0), "review"),
        ("generation_paused", counts.get("generation_paused", 0), "review"),
    ) if count]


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
        documents = current_documents(conn, facility, as_of, enabled=diagnostics.pg and not (survey or subject))
        jobs = current_jobs(conn, facility, as_of, enabled=diagnostics.pg, survey=survey, subject=subject,
                            worker_mode=worker_mode, worker_state=worker["state"])
    alerts = _current_alerts(documents, jobs, worker)
    heads = list(overview.traces.filtered("all"))
    last_failure = diagnostics.last_write_failure(facility)
    last_failure = last_failure if last_failure is not None and last_failure >= since else None
    partial = bool(last_failure or overview.dropped_spans or survey and unscoped or hours > diagnostics.keep_days * 24)
    state = "attention" if alerts else "partial" if partial else "clear" if overview.spans else "unknown"
    return {"scope": {"facility_id": facility, "survey_id": survey, "subject": subject, "hours": hours,
                      "since": since, "data_as_of": as_of}, "data_mode": data_mode,
            "state": "attention" if alerts else "observed" if overview.spans else "unobserved", "alerts": alerts,
            "current": {"state": state, "expired_sources": documents, "jobs": jobs},
            "history": {"incidents": overview.history.summaries()},
            "coverage": {"spans": overview.spans, "unscoped_spans": unscoped, "dropped_spans": overview.dropped_spans,
                         "last_write_failure_at": last_failure,
                         "retention_limited": hours > diagnostics.keep_days * 24, "data_modes": overview.data_modes},
            "sample_size": overview.spans, "truncated": False, "retention_days": diagnostics.keep_days,
            "metrics": aggregates, "traces_truncated": len(heads) > _MAX_RECENT,
            "traces": heads[:_MAX_RECENT], "worker": worker, "queue": queue, "activity": overview.activity,
            "usage": overview.usage.totals,
            "trend": overview.trend, "trend_interval_seconds": overview.bucket}


def read_current(diagnostics, facility, kind, *, survey, subject, page, page_size, worker_mode):
    as_of = time.time()
    with diagnostics.store.connection() as conn:
        _check_survey(conn, diagnostics, facility, survey)
        if kind == "documents":
            return current_documents(conn, facility, as_of, enabled=diagnostics.pg and not (survey or subject),
                                     page=page, page_size=page_size)
        worker = diagnostics.worker(conn, as_of, worker_mode)
        return current_jobs(conn, facility, as_of, enabled=diagnostics.pg, survey=survey, subject=subject, worker_mode=worker_mode,
                            worker_state=worker["state"], page=page, page_size=page_size)


def read_trace_list(diagnostics, facility, *, hours, survey, subject, status, page, page_size, incident=None):
    as_of = time.time()
    since = as_of - min(hours * 3600, diagnostics.keep_days * 86400)
    history = TraceHistory()
    incidents = IncidentHistory() if incident else None
    with diagnostics.store.connection() as conn:
        _check_survey(conn, diagnostics, facility, survey)
        for row in diagnostics.read_rows(conn, facility, since, as_of, survey=survey, subject=subject):
            history.observe(row)
            if incidents is not None:
                incidents.observe(row)
    matching_ids = {row["trace_id"] for code, row in incidents.records() if code == incident} if incidents else None
    offset = (page - 1) * page_size
    results, total = [], 0
    for row in history.filtered(status):
        if matching_ids is not None and row["trace_id"] not in matching_ids:
            continue
        if offset <= total < offset + page_size:
            results.append(row)
        total += 1
    return {"traces": results, "total": total, "page": page, "page_size": page_size}


def read_trace(diagnostics, facility, trace_id, *, survey=None, subject=None, hours=None, status="all", incident=None):
    as_of = time.time()
    since = as_of - min(hours * 3600 if hours is not None else math.inf, diagnostics.keep_days * 86400)
    history = TraceHistory()
    incidents = IncidentHistory()
    retained = []
    count = 0
    with diagnostics.store.connection() as conn:
        _check_survey(conn, diagnostics, facility, survey)
        for row in diagnostics.read_rows(conn, facility, since, as_of, trace=trace_id, survey=survey, subject=subject):
            history.observe(row)
            incidents.observe(row)
            count += 1
            if len(retained) < 1000:
                retained.append(row)
        recorded = list(incidents.records())
        if not next(history.filtered(status), None) or (incident and all(code != incident for code, _ in recorded)):
            raise LookupError("Unknown trace")
        if recorded:
            # Use the same authenticated scope and historical window. This is
            # evidence of later calls, never a mutation of the failed work.
            after = min(row["started_at"] for _, row in recorded)
            for row in diagnostics.read_rows(conn, facility, after, as_of, survey=survey, subject=subject,
                                             name="provider.call", outcome="ok"):
                incidents.observe_success(row)
    known_ids = {row["span_id"] for row in retained}
    return {"spans": [public_span(row) for row in reversed(retained)], "truncated": count > len(retained),
            "incidents": sorted((incidents.describe(code, row) for code, row in recorded), key=lambda item: -item["latest_at"]),
            "dropped_spans": sum(row["attributes"].get("dropped_spans", 0) for row in retained),
            "missing_parents": len({row["parent_id"] for row in retained if row["parent_id"] and row["parent_id"] not in known_ids})}
