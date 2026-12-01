-- An invitation is still valid when its survey is absent from public discovery.
CREATE TABLE visitor_survey_discovery (
    survey_id text NOT NULL,
    facility_id text NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    listed boolean NOT NULL,
    actor_id text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (survey_id, revision),
    FOREIGN KEY (survey_id, facility_id) REFERENCES surveys (id, facility_id),
    FOREIGN KEY (actor_id, facility_id) REFERENCES staff_memberships (account_id, facility_id)
);
