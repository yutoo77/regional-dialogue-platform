ALTER TABLE rdp_ops_spans ADD COLUMN survey_id text;
CREATE INDEX rdp_ops_survey_time ON rdp_ops_spans (facility, survey_id, started_at DESC);
