CREATE TABLE observation_topic_vectors (
    candidate_id text PRIMARY KEY REFERENCES candidates(id) ON DELETE CASCADE,
    candidate_revision integer NOT NULL CHECK (candidate_revision >= 1),
    index_version text NOT NULL,
    model_name text NOT NULL,
    model_digest text NOT NULL CHECK (model_digest ~ '^[a-f0-9]{64}$'),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 4096),
    input_digest text NOT NULL CHECK (input_digest ~ '^[a-f0-9]{64}$'),
    embedding bytea CHECK (embedding IS NULL OR octet_length(embedding) = dimensions * 4)
);

CREATE TABLE observation_topic_index (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    index_version text NOT NULL,
    model_name text NOT NULL,
    model_digest text NOT NULL CHECK (model_digest ~ '^[a-f0-9]{64}$'),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 4096)
);
