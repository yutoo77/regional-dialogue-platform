CREATE TABLE staff_accounts (
    id text PRIMARY KEY,
    username text NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9][a-z0-9._-]{2,63}$'),
    display_name text NOT NULL CHECK (length(trim(display_name)) BETWEEN 1 AND 100),
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE staff_memberships (
    account_id text NOT NULL REFERENCES staff_accounts (id),
    facility_id text NOT NULL REFERENCES facilities (id),
    role text NOT NULL CHECK (role IN ('viewer', 'editor', 'admin')),
    active boolean NOT NULL DEFAULT true,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, facility_id)
);
CREATE INDEX staff_memberships_facility_role ON staff_memberships (facility_id, role) WHERE active;

CREATE TABLE staff_sessions (
    token_digest bytea PRIMARY KEY CHECK (octet_length(token_digest) = 32),
    account_id text NOT NULL,
    facility_id text NOT NULL,
    csrf_token text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    FOREIGN KEY (account_id, facility_id) REFERENCES staff_memberships (account_id, facility_id)
);
CREATE INDEX staff_sessions_membership ON staff_sessions (account_id, facility_id);
CREATE INDEX staff_sessions_expiry ON staff_sessions (expires_at);

CREATE TABLE staff_login_attempts (
    scope_digest bytea NOT NULL CHECK (octet_length(scope_digest) = 32),
    attempted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX staff_login_attempts_scope_time ON staff_login_attempts (scope_digest, attempted_at);
CREATE INDEX staff_login_attempts_time ON staff_login_attempts (attempted_at);

CREATE TABLE visitor_sessions (
    token_digest bytea PRIMARY KEY CHECK (octet_length(token_digest) = 32),
    conversation_id text NOT NULL UNIQUE REFERENCES conversations (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at)
);
CREATE INDEX visitor_sessions_expiry ON visitor_sessions (expires_at);

CREATE TABLE staff_access_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_id text NOT NULL REFERENCES staff_accounts (id),
    facility_id text NOT NULL REFERENCES facilities (id),
    target_id text NOT NULL REFERENCES staff_accounts (id),
    action text NOT NULL CHECK (action IN ('bootstrap', 'login', 'logout', 'account_created', 'account_updated')),
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    occurred_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX staff_access_audit_facility_time ON staff_access_audit (facility_id, occurred_at);
