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
    def __init__(self, since, as_of, hours, *, include_history=True):
        self.since = since
        self.bucket = 900 if hours <= 4 else 14400 if hours <= 48 else 86400
        self.trend = [{"start": since + index * self.bucket, "count": 0, "errors": 0, "held": 0}
                      for index in range(math.ceil((as_of - since) / self.bucket))]
        self.usage = Usage()
        self.traces = TraceHistory(_MAX_RECENT + 1) if include_history else None
        self.history = IncidentHistory() if include_history else None
        self.reply_times = []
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
            if self.traces is not None:
                self.traces.observe(row)
                self.history.observe(row)
            if name == "turn.request":
                self.reply_times.append(row["duration_ms"])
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


def _coverage_counts(diagnostics, conn, facility, since, as_of, survey, subject):
    scope, params = diagnostics._scope(facility, since, as_of, survey=survey, subject=subject)
    mode = "attributes::json->>'data_mode'" if diagnostics.pg else "json_extract(attributes,'$.data_mode')"
    dropped = "(attributes::json->>'dropped_spans')::bigint" if diagnostics.pg else "json_extract(attributes,'$.dropped_spans')"
    query = """SELECT """ + mode + """ AS mode, count(*) AS spans,
        count(*) FILTER (WHERE survey_id IS NULL) AS unscoped,
        sum(CASE WHEN attributes LIKE ? THEN """ + dropped + """ ELSE 0 END) AS dropped
        FROM rdp_ops_spans WHERE """ + scope + " GROUP BY 1"
    modes = {"llm": 0, "demo": 0, "unknown": 0}
    unscoped = dropped_count = 0
    for row in conn.execute(diagnostics._sql(query), ['%"dropped_spans"%', *params]):
        modes[row["mode"] if row["mode"] in {"llm", "demo"} else "unknown"] += row["spans"]
        unscoped += row["unscoped"]
        dropped_count += int(row["dropped"] or 0)
    return sum(modes.values()), unscoped, dropped_count, modes


def _record_later_success(diagnostics, conn, facility, as_of, survey, subject, history):
    failures = [row["started_at"] for _, row in history.specific if row["name"] in {"provider.call", "provider.denied"}]
    if not failures:
        return
    for row in diagnostics.read_rows(conn, facility, min(failures), as_of, survey=survey, subject=subject,
                                     name="provider.call", outcome="ok", analytics=True):
        history.observe_success(row)


def read_overview(diagnostics, facility, *, hours, survey, subject, data_mode, worker_mode, view="full"):
    as_of = time.time()
    since = as_of - min(hours * 3600, diagnostics.keep_days * 86400)
    result = {"scope": {"facility_id": facility, "survey_id": survey, "subject": subject, "hours": hours,
                        "since": since, "data_as_of": as_of}, "data_mode": data_mode, "retention_days": diagnostics.keep_days}
    with diagnostics.store.connection() as conn:
        _check_survey(conn, diagnostics, facility, survey)
        if view in {"usage", "full"}:
            overview = Overview(since, as_of, hours, include_history=view == "full")
            rows = diagnostics.read_rows(conn, facility, since, as_of, survey=survey, subject=subject, analytics=view == "usage")
            groups = metrics(overview.observe(rows))
            times = sorted(overview.reply_times)
            result.update(metrics=groups, activity=overview.activity, usage=overview.usage.totals,

                          trend=overview.trend, trend_interval_seconds=overview.bucket,
                          response_latency={"name": "turn.request", "count": len(times),
                                            "p50_ms": times[math.ceil(len(times) * .5) - 1] if times else None,
                                            "p95_ms": times[math.ceil(len(times) * .95) - 1] if times else None})
            spans, unscoped, dropped, modes = overview.spans, overview.unscoped_spans, overview.dropped_spans, overview.data_modes
            if view == "full":
                heads = list(overview.traces.filtered("all"))
                result.update(history={"incidents": overview.history.summaries()},
                              traces=heads[:_MAX_RECENT], traces_truncated=len(heads) > _MAX_RECENT)
        else:
            spans, unscoped, dropped, modes = _coverage_counts(diagnostics, conn, facility, since, as_of, survey, subject)
        if survey:
            unscoped = diagnostics.unscoped_count(conn, facility, since, as_of, subject)
        last_failure = diagnostics.last_write_failure(facility)
        last_failure = last_failure if last_failure is not None and last_failure >= since else None
        retention_limited = hours > diagnostics.keep_days * 24
        result.update(sample_size=spans, truncated=False,
                      coverage={"spans": spans, "unscoped_spans": unscoped, "dropped_spans": dropped, "data_modes": modes,
                                "last_write_failure_at": last_failure, "retention_limited": retention_limited})
        if view == "history":
            history = IncidentHistory()
            for row in diagnostics.read_rows(conn, facility, since, as_of, survey=survey, subject=subject, candidates="failed"):
                history.observe(row)
            _record_later_success(diagnostics, conn, facility, as_of, survey, subject, history)
            result["history"] = {"incidents": history.summaries()}
        else:
            result["worker"] = {**diagnostics.worker(conn, as_of, worker_mode), "mode": worker_mode}
        if view == "full":
            result["queue"] = diagnostics.queue(conn, facility, since, as_of, survey=survey, subject=subject)
        if view in {"current", "full"}:
            documents = current_documents(conn, facility, as_of, enabled=diagnostics.pg and not (survey or subject))
            jobs = current_jobs(conn, facility, as_of, enabled=diagnostics.pg, survey=survey, subject=subject,
                                worker_mode=worker_mode, worker_state=result["worker"]["state"])
            alerts = _current_alerts(documents, jobs, result["worker"])
            partial = bool(last_failure or dropped or survey and unscoped or retention_limited)
            result.update(alerts=alerts, state="attention" if alerts else "observed" if spans else "unobserved",
                          current={"state": "attention" if alerts else "partial" if partial else "clear" if spans else "unknown",
                                   "expired_sources": documents, "jobs": jobs})
    return result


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
        if status == "all" and not incident:
            scope, params = diagnostics._scope(facility, since, as_of, survey=survey, subject=subject)
            table = " FROM rdp_ops_spans WHERE " + scope
            total = conn.execute(diagnostics._sql("SELECT count(DISTINCT trace_id) AS total" + table), params).fetchone()["total"]
            ids = [row["trace_id"] for row in conn.execute(diagnostics._sql("SELECT trace_id" + table +
                   " GROUP BY trace_id ORDER BY max(started_at) DESC, trace_id LIMIT ? OFFSET ?"),
                   [*params, page_size, (page - 1) * page_size])]
            for row in diagnostics.read_rows(conn, facility, since, as_of, survey=survey, subject=subject, trace_ids=ids):
                history.observe(row)
            results = {row["trace_id"]: row for row in history.filtered(status)}
            return {"traces": [results[tid] for tid in ids], "total": total, "page": page, "page_size": page_size}
        for row in diagnostics.read_rows(conn, facility, since, as_of, survey=survey, subject=subject,
                                        candidates="failed" if incident else status):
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
        _record_later_success(diagnostics, conn, facility, as_of, survey, subject, incidents)
    known_ids = {row["span_id"] for row in retained}
    return {"spans": [public_span(row) for row in reversed(retained)], "truncated": count > len(retained),
            "incidents": sorted((incidents.describe(code, row) for code, row in recorded), key=lambda item: -item["latest_at"]),
            "dropped_spans": sum(row["attributes"].get("dropped_spans", 0) for row in retained),
            "missing_parents": len({row["parent_id"] for row in retained if row["parent_id"] and row["parent_id"] not in known_ids})}
