"""Read current issues from the business records that own their state."""
from datetime import datetime, timedelta, timezone

_JST = timezone(timedelta(hours=9))


def _page(items, total, page, page_size):
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def current_documents(conn, facility, as_of, *, enabled, page=1, page_size=20):
    if not enabled:
        return {**_page([], 0, page, page_size), "scope": "facility", "applicable": False}
    today = datetime.fromtimestamp(as_of, _JST).date()
    source_filter = """FROM knowledge_sources s
        JOIN knowledge_versions v ON (v.id, v.source_id, v.facility_id)=(s.latest_document_id, s.id, s.facility_id)
        WHERE s.facility_id=%s AND v.status='active' AND v.effective_to < %s"""
    params = (facility, today)
    total = conn.execute("SELECT count(*) AS count " + source_filter, params).fetchone()["count"]
    rows = conn.execute("SELECT s.id AS source_id, v.id AS revision_id, v.version, v.revision, v.title, v.effective_to " + source_filter +
                        " ORDER BY v.effective_to, s.id LIMIT %s OFFSET %s", (*params, page_size, (page - 1) * page_size))
    return {**_page([dict(row) for row in rows], total, page, page_size), "scope": "facility", "applicable": True}


def current_jobs(conn, facility, as_of, *, enabled, survey=None, subject=None, worker_mode=None, worker_state=None,
                 page=1, page_size=20):
    scope = "conversation" if subject else "survey" if survey else "facility"
    if not enabled:
        return {**_page([], 0, page, page_size), "scope": scope, "oldest_waiting_seconds": None, "by_reason": {}}
    now = datetime.fromtimestamp(as_of, timezone.utc)
    pending_reason = "generation_paused" if worker_mode == "disabled" else "worker_unconfirmed" if worker_state == "stale" else None
    params = [pending_reason if worker_mode == "disabled" else None, now - timedelta(minutes=5), now, pending_reason, facility]
    filters = ["s.facility_id=%s"]
    if survey:
        filters.append("j.survey_id=%s")
        params.append(survey)
    if subject:
        filters.append("left(encode(sha256(convert_to('rdp-ops/v1/' || j.conversation_id, 'UTF8')), 'hex'), 32)=%s")
        params.append(subject)
    scoped = """WITH current_jobs AS (
        SELECT j.id AS job_id, j.task, j.state, j.survey_id, j.conversation_id, j.updated_at,
        CASE
            WHEN j.state='failed' AND j.body->>'skip_reason' IS DISTINCT FROM 'summary_source_changed' THEN 'failed'
            WHEN j.state='queued' AND %s::text = 'generation_paused' THEN 'generation_paused'
            WHEN j.state='queued' AND j.updated_at <= %s THEN 'queued_overdue'
            WHEN j.state='running' THEN CASE
                WHEN NOT coalesce(pg_input_is_valid(j.body->>'lease_expires_at', 'timestamptz'), false) THEN 'lease_unknown'
                WHEN (j.body->>'lease_expires_at')::timestamptz <= %s THEN 'lease_expired'
                ELSE NULL
            END
            WHEN j.state='queued' THEN %s::text
            ELSE NULL
        END AS reason
        FROM jobs j JOIN surveys s ON s.id=j.survey_id WHERE """ + " AND ".join(filters) + ") "
    summary = conn.execute(scoped + """SELECT count(*) AS count,
        min(updated_at) FILTER (WHERE state='queued') AS oldest_waiting
        FROM current_jobs WHERE reason IS NOT NULL""", params).fetchone()
    reason_counts = conn.execute(scoped + "SELECT reason, count(*) AS count FROM current_jobs WHERE reason IS NOT NULL GROUP BY reason", params)
    items = conn.execute(scoped + "SELECT * FROM current_jobs WHERE reason IS NOT NULL ORDER BY updated_at, job_id LIMIT %s OFFSET %s",
                         (*params, page_size, (page - 1) * page_size))
    oldest = summary["oldest_waiting"]
    return {**_page([dict(row) for row in items], summary["count"], page, page_size), "scope": scope,
            "oldest_waiting_seconds": round(max(0, as_of - oldest.timestamp())) if oldest else None,
            "by_reason": {row["reason"]: row["count"] for row in reason_counts}}
