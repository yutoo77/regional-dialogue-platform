-- Immutable facility guide revisions keep the exact configuration chosen by staff.
CREATE TABLE facility_guide_revisions (
    facility_id text NOT NULL REFERENCES facilities (id),
    revision integer NOT NULL CHECK (revision >= 1),
    profile jsonb NOT NULL CHECK (jsonb_typeof(profile) = 'object'),
    presentation jsonb NOT NULL CHECK (jsonb_typeof(presentation) = 'object'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    actor_id text NOT NULL,
    PRIMARY KEY (facility_id, revision),
    FOREIGN KEY (actor_id, facility_id) REFERENCES staff_memberships (account_id, facility_id)
);

ALTER TABLE staff_access_audit DROP CONSTRAINT staff_access_audit_action_check;
ALTER TABLE staff_access_audit ADD CONSTRAINT staff_access_audit_action_check
    CHECK (action IN ('bootstrap', 'login', 'logout', 'account_created', 'account_updated', 'visitor_guide_updated'));
