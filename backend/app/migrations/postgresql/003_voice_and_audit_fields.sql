-- Promote fields needed for identifying/filtering a voice and auditing staff
-- actions. Backfill from the only authoritative copy in the earlier schema.
ALTER TABLE candidates ADD COLUMN summary text, ADD COLUMN category text, ADD COLUMN item_id text,
    ADD COLUMN value jsonb, ADD COLUMN kind text, ADD COLUMN sentiment text,
    ADD COLUMN location text, ADD COLUMN location_label text, ADD COLUMN attributes jsonb;
UPDATE candidates SET summary=body->>'summary', category=body->>'category', item_id=body->>'item_id',
    value=body->'value', kind=COALESCE(body->>'kind','context'), sentiment=COALESCE(body->>'sentiment','neutral'),
    location=body->>'location', location_label=body->>'location_label',
    attributes=COALESCE(body->'attributes','[]'::jsonb),
    body=body - ARRAY['summary','category','item_id','value','kind','sentiment','location','location_label','attributes'];
ALTER TABLE candidates ALTER COLUMN summary SET NOT NULL, ALTER COLUMN category SET NOT NULL,
    ALTER COLUMN item_id SET NOT NULL, ALTER COLUMN value SET NOT NULL, ALTER COLUMN kind SET NOT NULL,
    ALTER COLUMN sentiment SET NOT NULL, ALTER COLUMN attributes SET NOT NULL,
    ADD CONSTRAINT candidate_value_scalar CHECK (jsonb_typeof(value) IN ('string','number','boolean')),
    ADD CONSTRAINT candidate_kind CHECK (kind IN ('appreciation','problem','request','inquiry','social','context','correction')),
    ADD CONSTRAINT candidate_sentiment CHECK (sentiment IN ('positive','negative','neutral','mixed')),
    ADD CONSTRAINT candidate_attributes_array CHECK (jsonb_typeof(attributes) = 'array');
CREATE INDEX candidate_category ON candidates (survey_id, category, created_at);

ALTER TABLE conversation_messages ADD CONSTRAINT message_role_identity UNIQUE (id, conversation_id, role);
ALTER TABLE candidate_evidence ADD COLUMN linked_role text GENERATED ALWAYS AS
    (CASE WHEN message_id IS NOT NULL THEN 'user'::text END) STORED;
ALTER TABLE candidate_evidence ADD CONSTRAINT evidence_visitor_message
    FOREIGN KEY (message_id, conversation_id, linked_role) REFERENCES conversation_messages(id, conversation_id, role);

ALTER TABLE candidate_reviews ADD COLUMN actor_id text REFERENCES staff_accounts(id);
UPDATE candidate_reviews SET actor_id=body->>'actor_identity'
    WHERE body->>'actor_kind'='staff';

ALTER TABLE issue_history ADD COLUMN actor_id text REFERENCES staff_accounts(id);
UPDATE issue_history SET actor_id=body->>'actor_id';
ALTER TABLE improvement_issues ADD COLUMN assignee_id text REFERENCES staff_accounts(id);
UPDATE improvement_issues SET assignee_id=body->>'assignee_id',
    body=body - 'assignee_id';

