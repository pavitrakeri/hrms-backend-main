-- ==============================================================================
-- Migration: 020_kudos_module.sql
-- Description: Real peer recognition (Kudos) wall backed by Postgres.
-- ==============================================================================

CREATE TABLE IF NOT EXISTS kudos (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sender_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipient_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    message TEXT NOT NULL CHECK (char_length(btrim(message)) >= 3),
    value_tag VARCHAR(50) NOT NULL DEFAULT 'Appreciation',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_kudos_not_self CHECK (sender_id <> recipient_id)
);

CREATE INDEX IF NOT EXISTS idx_kudos_created_at
    ON kudos (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_kudos_recipient_created
    ON kudos (recipient_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_kudos_sender_created
    ON kudos (sender_id, created_at DESC);
