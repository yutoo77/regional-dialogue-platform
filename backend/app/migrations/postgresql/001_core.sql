-- Core records use typed scope, relationships, states and timestamps.
-- JSONB holds the variable metadata that is not needed to enforce those relationships.
CREATE TABLE facilities (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY CHECK (id <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object')
);

CREATE TABLE surveys (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities(id),
    active_schema_id text,
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object')
);
CREATE INDEX surveys_facility ON surveys (facility_id, created_at, id);

CREATE TABLE schema_versions (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    survey_id text NOT NULL REFERENCES surveys(id),
    version integer NOT NULL CHECK (version >= 1),
    status text NOT NULL CHECK (status IN ('draft', 'active', 'confirmed')),
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    UNIQUE (survey_id, version),
    UNIQUE (id, survey_id)
);
ALTER TABLE surveys ADD CONSTRAINT surveys_active_schema_scope
    FOREIGN KEY (active_schema_id, id) REFERENCES schema_versions(id, survey_id);

CREATE TABLE conversations (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    survey_id text NOT NULL REFERENCES surveys(id),
    schema_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('active', 'closed', 'completed', 'abandoned')),
    processing_status text NOT NULL CHECK (processing_status IN ('not_started', 'queued', 'running', 'organized', 'failed')),
    origin text NOT NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    FOREIGN KEY (schema_id, survey_id) REFERENCES schema_versions(id, survey_id),
    UNIQUE (id, survey_id, schema_id)
);
CREATE INDEX conversations_survey_schema_origin ON conversations (survey_id, schema_id, origin, created_at, id);
CREATE INDEX conversations_state ON conversations (status, created_at);

CREATE TABLE conversation_messages (
    id text PRIMARY KEY,
    conversation_id text NOT NULL REFERENCES conversations(id),
    position integer NOT NULL CHECK (position >= 0),
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    text text NOT NULL,
    client_message_id text,
    in_reply_to text,
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    UNIQUE (conversation_id, position),
    UNIQUE (conversation_id, client_message_id),
    UNIQUE (id, conversation_id),
    FOREIGN KEY (in_reply_to, conversation_id) REFERENCES conversation_messages(id, conversation_id),
    CHECK (client_message_id IS NULL OR role = 'user'),
    CHECK (in_reply_to IS NULL OR role = 'assistant')
);

CREATE TABLE jobs (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    task text NOT NULL CHECK (task IN ('extraction', 'summary')),
    survey_id text NOT NULL REFERENCES surveys(id),
    schema_id text,
    conversation_id text,
    state text NOT NULL CHECK (state IN ('queued', 'running', 'succeeded', 'failed')),
    attempts integer NOT NULL CHECK (attempts BETWEEN 0 AND 3),
    origin text,
    input_fingerprint text NOT NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    FOREIGN KEY (schema_id, survey_id) REFERENCES schema_versions(id, survey_id),
    FOREIGN KEY (conversation_id, survey_id, schema_id) REFERENCES conversations(id, survey_id, schema_id),
    CHECK ((task = 'extraction' AND conversation_id IS NOT NULL AND schema_id IS NOT NULL)
        OR (task = 'summary' AND conversation_id IS NULL))
);
CREATE INDEX jobs_state_created ON jobs (state, created_at);
CREATE INDEX jobs_survey_schema ON jobs (survey_id, schema_id, created_at);

CREATE TABLE candidates (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    conversation_id text NOT NULL,
    survey_id text NOT NULL,
    schema_id text NOT NULL,
    processing_job_id text REFERENCES jobs(id),
    revision integer NOT NULL CHECK (revision >= 1),
    status text NOT NULL CHECK (status IN ('pending', 'confirmed', 'on_hold', 'rejected')),
    aggregation_status text CHECK (aggregation_status IN ('held', 'excluded', 'included', 'partial')),
    origin text NOT NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    FOREIGN KEY (conversation_id, survey_id, schema_id) REFERENCES conversations(id, survey_id, schema_id),
    UNIQUE (id, conversation_id),
    UNIQUE (id, survey_id),
    UNIQUE (id, survey_id, schema_id)
);
CREATE INDEX candidates_survey_schema_origin ON candidates (survey_id, schema_id, origin, created_at, id);
CREATE INDEX candidates_conversation ON candidates (conversation_id, created_at, id);

CREATE TABLE candidate_evidence (
    candidate_id text NOT NULL,
    conversation_id text NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    claimed_message_id text NOT NULL,
    message_id text,
    quote text NOT NULL,
    PRIMARY KEY (candidate_id, position),
    FOREIGN KEY (candidate_id, conversation_id) REFERENCES candidates(id, conversation_id),
    FOREIGN KEY (message_id, conversation_id) REFERENCES conversation_messages(id, conversation_id),
    CHECK (message_id IS NULL OR message_id = claimed_message_id)
);

CREATE TABLE candidate_reviews (
    id text PRIMARY KEY,
    candidate_id text NOT NULL REFERENCES candidates(id),
    position integer NOT NULL CHECK (position >= 0),
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    UNIQUE (candidate_id, position)
);

CREATE TABLE improvement_issues (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    survey_id text NOT NULL REFERENCES surveys(id),
    revision integer NOT NULL CHECK (revision >= 1),
    status text NOT NULL CHECK (status IN ('needs_review', 'investigating', 'planning', 'resolved')),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    UNIQUE (id, survey_id)
);
CREATE INDEX issues_survey_updated ON improvement_issues (survey_id, updated_at DESC);

CREATE TABLE issue_candidates (
    issue_id text NOT NULL,
    survey_id text NOT NULL,
    candidate_id text NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    PRIMARY KEY (issue_id, candidate_id),
    UNIQUE (issue_id, position),
    FOREIGN KEY (issue_id, survey_id) REFERENCES improvement_issues(id, survey_id),
    FOREIGN KEY (candidate_id, survey_id) REFERENCES candidates(id, survey_id)
);

CREATE TABLE issue_history (
    id text PRIMARY KEY,
    issue_id text NOT NULL REFERENCES improvement_issues(id),
    position integer NOT NULL CHECK (position >= 0),
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    UNIQUE (issue_id, position)
);

CREATE TABLE knowledge_sources (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities(id),
    external_id text,
    latest_document_id text NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    UNIQUE (facility_id, external_id),
    UNIQUE (id, facility_id)
);
CREATE INDEX knowledge_sources_facility ON knowledge_sources (facility_id, created_at, id);

CREATE TABLE knowledge_versions (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    source_id text NOT NULL,
    facility_id text NOT NULL,
    version integer NOT NULL CHECK (version >= 1),
    revision integer NOT NULL CHECK (revision >= 1),
    status text NOT NULL CHECK (status IN ('draft', 'active', 'retired')),
    title text NOT NULL,
    content text NOT NULL,
    effective_from date,
    effective_to date,
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    FOREIGN KEY (source_id, facility_id) REFERENCES knowledge_sources(id, facility_id) DEFERRABLE INITIALLY DEFERRED,
    UNIQUE (source_id, version),
    UNIQUE (id, source_id, facility_id),
    CHECK (effective_to IS NULL OR effective_from IS NULL OR effective_from <= effective_to)
);
ALTER TABLE knowledge_sources ADD CONSTRAINT knowledge_source_current_version
    FOREIGN KEY (latest_document_id, id, facility_id)
    REFERENCES knowledge_versions(id, source_id, facility_id) DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE setup_requests (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    survey_id text NOT NULL REFERENCES surveys(id),
    schema_id text,
    state text NOT NULL CHECK (state IN ('running', 'succeeded')),
    input_fingerprint text NOT NULL,
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    FOREIGN KEY (schema_id, survey_id) REFERENCES schema_versions(id, survey_id)
);

CREATE TABLE knowledge_import_receipts (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities(id),
    request_fingerprint text NOT NULL,
    created_at timestamptz NOT NULL,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object')
);

-- Versioned derived results keep their provenance even when an input is later corrected.
CREATE TABLE summary_records (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    kind text NOT NULL CHECK (kind IN ('summary', 'summary_revision', 'insight', 'insight_revision', 'insight_attempt')),
    id text NOT NULL,
    survey_id text NOT NULL REFERENCES surveys(id),
    schema_id text,
    origin text,
    state text,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    PRIMARY KEY (kind, id),
    FOREIGN KEY (schema_id, survey_id) REFERENCES schema_versions(id, survey_id),
    UNIQUE (kind, id, survey_id)
);
CREATE INDEX summary_records_survey ON summary_records (kind, survey_id, schema_id);

CREATE TABLE summary_sources (
    kind text NOT NULL,
    summary_id text NOT NULL,
    survey_id text NOT NULL,
    candidate_id text NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    PRIMARY KEY (kind, summary_id, candidate_id),
    FOREIGN KEY (kind, summary_id, survey_id) REFERENCES summary_records(kind, id, survey_id),
    FOREIGN KEY (candidate_id, survey_id) REFERENCES candidates(id, survey_id)
);

CREATE TABLE topic_records (
    record_order bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    kind text NOT NULL CHECK (kind IN ('themes', 'theme_relation', 'theme_relation_revision', 'theme_alias', 'theme_override', 'theme_assessment', 'theme_cache_migration')),
    id text NOT NULL,
    survey_id text NOT NULL REFERENCES surveys(id),
    schema_id text,
    state text,
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    PRIMARY KEY (kind, id),
    FOREIGN KEY (schema_id, survey_id) REFERENCES schema_versions(id, survey_id),
    UNIQUE (kind, id, survey_id)
);
CREATE INDEX topic_records_survey ON topic_records (kind, survey_id, schema_id);

CREATE TABLE topic_members (
    kind text NOT NULL CHECK (kind = 'theme_relation'),
    topic_id text NOT NULL,
    survey_id text NOT NULL,
    candidate_id text NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    PRIMARY KEY (kind, topic_id, candidate_id),
    UNIQUE (kind, topic_id, position),
    FOREIGN KEY (kind, topic_id, survey_id) REFERENCES topic_records(kind, id, survey_id),
    FOREIGN KEY (candidate_id, survey_id) REFERENCES candidates(id, survey_id)
);

