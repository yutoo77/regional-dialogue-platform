ALTER TABLE facility_guide_revisions
    ADD COLUMN knowledge_search text CHECK (knowledge_search IN ('hybrid', 'agentic'));
