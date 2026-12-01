-- Category aliases and icons are display metadata for one extraction schema.
ALTER TABLE surveys ADD CONSTRAINT surveys_id_facility_scope UNIQUE (id, facility_id);

CREATE TABLE topic_display_revisions (
    schema_id text NOT NULL,
    survey_id text NOT NULL,
    facility_id text NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    categories jsonb NOT NULL CHECK (jsonb_typeof(categories) = 'object'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    actor_id text NOT NULL,
    PRIMARY KEY (schema_id, revision),
    FOREIGN KEY (schema_id, survey_id) REFERENCES schema_versions (id, survey_id),
    FOREIGN KEY (survey_id, facility_id) REFERENCES surveys (id, facility_id),
    FOREIGN KEY (actor_id, facility_id) REFERENCES staff_memberships (account_id, facility_id)
);
CREATE INDEX topic_display_revisions_survey ON topic_display_revisions (survey_id, schema_id, revision DESC);

ALTER TABLE staff_access_audit DROP CONSTRAINT staff_access_audit_action_check;
ALTER TABLE staff_access_audit ADD CONSTRAINT staff_access_audit_action_check
    CHECK (action IN ('bootstrap', 'login', 'logout', 'account_created', 'account_updated', 'visitor_guide_updated', 'topic_display_updated'));
