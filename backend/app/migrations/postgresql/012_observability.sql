CREATE TABLE rdp_ops_spans (
    facility text NOT NULL,
    trace_id text NOT NULL,
    span_id text PRIMARY KEY,
    parent_id text,
    subject text,
    name text NOT NULL,
    started_at double precision NOT NULL,
    duration_ms double precision NOT NULL,
    outcome text NOT NULL,
    attributes text NOT NULL
);
CREATE INDEX rdp_ops_facility_time ON rdp_ops_spans (facility, started_at DESC);
CREATE INDEX rdp_ops_trace ON rdp_ops_spans (facility, trace_id, started_at);
CREATE INDEX rdp_ops_subject ON rdp_ops_spans (facility, subject, started_at DESC);
CREATE INDEX rdp_ops_retention ON rdp_ops_spans (started_at);
CREATE TABLE rdp_ops_heartbeat (component text PRIMARY KEY, seen_at double precision NOT NULL);
