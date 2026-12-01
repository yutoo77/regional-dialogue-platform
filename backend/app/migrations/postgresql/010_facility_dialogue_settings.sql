ALTER TABLE facility_guide_revisions ADD COLUMN dialogue_settings jsonb
    CHECK (dialogue_settings IS NULL OR jsonb_typeof(dialogue_settings) = 'object');
