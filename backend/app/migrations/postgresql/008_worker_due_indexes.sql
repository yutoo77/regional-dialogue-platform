CREATE INDEX jobs_queued_order ON jobs (record_order) WHERE state = 'queued';
CREATE INDEX conversation_messages_running_reply
    ON conversation_messages (conversation_id)
    WHERE role = 'user' AND body->>'reply_state' = 'running';
CREATE INDEX conversations_active_updated
    ON conversations (updated_at, id) WHERE status = 'active';
CREATE INDEX visitor_sessions_conversation_expiry ON visitor_sessions (conversation_id, expires_at);
