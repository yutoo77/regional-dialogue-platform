CREATE TABLE knowledge_passage_embeddings (
    facility_id text NOT NULL,
    source_id text NOT NULL,
    document_id text NOT NULL,
    index_version text NOT NULL,
    model_name text NOT NULL,
    model_digest text NOT NULL CHECK (model_digest ~ '^[a-f0-9]{64}$'),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 4096),
    excerpt_start integer NOT NULL CHECK (excerpt_start >= 0),
    excerpt_end integer NOT NULL CHECK (excerpt_end > excerpt_start),
    embedding bytea NOT NULL CHECK (octet_length(embedding) = dimensions * 4),
    PRIMARY KEY (facility_id, document_id, index_version, model_name, model_digest, dimensions, excerpt_start, excerpt_end),
    FOREIGN KEY (document_id, source_id, facility_id)
        REFERENCES knowledge_versions (id, source_id, facility_id) ON DELETE CASCADE
);
CREATE INDEX knowledge_passage_embeddings_source
    ON knowledge_passage_embeddings (facility_id, source_id, document_id);
