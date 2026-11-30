-- ==============================================================================
-- Migration: 018_subscription_entitlements.sql
-- Description: Adds subscription tiering, resource limits, and AI usage tracking.
-- ==============================================================================

-- 1. Extend company_settings with plan packaging configuration
ALTER TABLE company_settings
    ADD COLUMN IF NOT EXISTS plan_tier VARCHAR(20) NOT NULL DEFAULT 'growth',
    ADD COLUMN IF NOT EXISTS subscription_status VARCHAR(20) NOT NULL DEFAULT 'active',
    ADD COLUMN IF NOT EXISTS billing_cycle VARCHAR(20) NOT NULL DEFAULT 'monthly',
    ADD COLUMN IF NOT EXISTS max_active_projects INTEGER NOT NULL DEFAULT 10,
    ADD COLUMN IF NOT EXISTS ai_monthly_query_quota INTEGER NOT NULL DEFAULT 30,
    ADD COLUMN IF NOT EXISTS doc_storage_quota_mb INTEGER NOT NULL DEFAULT 50,
    ADD COLUMN IF NOT EXISTS subscription_renews_at TIMESTAMPTZ DEFAULT (now() + INTERVAL '1 month'),
    ADD COLUMN IF NOT EXISTS upgraded_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_company_settings_plan 
    ON company_settings(plan_tier, subscription_status);

-- 2. Monthly AI Usage Tracking Table (Growth Tier 30 queries/user/month throttle)
CREATE TABLE IF NOT EXISTS user_monthly_ai_usage (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    year_month VARCHAR(7) NOT NULL, -- Format: 'YYYY-MM', e.g., '2026-11'
    query_count INTEGER NOT NULL DEFAULT 1,
    last_query_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_user_month UNIQUE(user_id, year_month)
);

CREATE INDEX IF NOT EXISTS idx_ai_usage_lookup 
    ON user_monthly_ai_usage(user_id, year_month);

-- 3. Extend documents table for storage quota accounting
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    ADD COLUMN IF NOT EXISTS file_size_bytes BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS mime_type VARCHAR(100);

CREATE INDEX IF NOT EXISTS idx_documents_user_size 
    ON documents(user_id, file_size_bytes);
