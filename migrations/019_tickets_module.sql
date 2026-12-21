-- ==============================================================================
-- Migration: 019_tickets_module.sql
-- Description: Employee Suggestions & Complaints Ticketing Module.
-- Tables:
--   1. tickets
--   2. ticket_comments (public replies + internal HR/Admin notes)
--   3. ticket_attachments (Supabase Storage metadata)
--   4. ticket_status_history (append-only audit trail)
-- ==============================================================================

-- 1. Sequence for human-readable ticket numbers (e.g. TKT-2026-00001)
CREATE SEQUENCE IF NOT EXISTS ticket_number_seq START 1;

-- 2. Core tickets table
CREATE TABLE IF NOT EXISTS tickets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_number TEXT UNIQUE NOT NULL,
    created_by UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    department_id UUID REFERENCES departments(id) ON DELETE SET NULL,
    ticket_type VARCHAR(20) NOT NULL CHECK (ticket_type IN ('suggestion', 'complaint')),
    category VARCHAR(40) NOT NULL CHECK (category IN (
        'workplace',
        'policy',
        'payroll',
        'attendance',
        'manager_conduct',
        'it_facilities',
        'safety_harassment',
        'process_improvement',
        'other'
    )),
    priority VARCHAR(15) NOT NULL DEFAULT 'medium' CHECK (priority IN ('low', 'medium', 'high', 'urgent')),
    subject VARCHAR(200) NOT NULL,
    description TEXT NOT NULL,
    is_anonymous BOOLEAN NOT NULL DEFAULT false,
    status VARCHAR(25) NOT NULL DEFAULT 'open' CHECK (status IN (
        'open',
        'in_progress',
        'awaiting_info',
        'resolved',
        'rejected',
        'closed'
    )),
    assigned_to UUID REFERENCES users(id) ON DELETE SET NULL,
    resolution_summary TEXT,
    resolved_by UUID REFERENCES users(id) ON DELETE SET NULL,
    resolved_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ,
    reopened_count INTEGER NOT NULL DEFAULT 0 CHECK (reopened_count >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_tickets_created_by_created_at
    ON tickets (created_by, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_tickets_status_priority_created
    ON tickets (status, priority, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_tickets_open_queue
    ON tickets (created_at DESC)
    WHERE status IN ('open', 'in_progress', 'awaiting_info');

CREATE INDEX IF NOT EXISTS idx_tickets_assigned_to
    ON tickets (assigned_to)
    WHERE assigned_to IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_tickets_type_category
    ON tickets (ticket_type, category);

CREATE INDEX IF NOT EXISTS idx_tickets_department_id
    ON tickets (department_id)
    WHERE department_id IS NOT NULL;

-- 3. Ticket comments (employee/HR thread + internal HR/Admin notes)
CREATE TABLE IF NOT EXISTS ticket_comments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_id UUID NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    author_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    is_internal BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ticket_comments_ticket_created
    ON ticket_comments (ticket_id, created_at ASC);

-- 4. Ticket attachments (stored in Supabase Storage bucket)
CREATE TABLE IF NOT EXISTS ticket_attachments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_id UUID NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    comment_id UUID REFERENCES ticket_comments(id) ON DELETE CASCADE,
    uploaded_by UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    file_url TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    mime_type VARCHAR(100),
    file_size_bytes BIGINT NOT NULL DEFAULT 0 CHECK (file_size_bytes >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ticket_attachments_ticket_id
    ON ticket_attachments (ticket_id);

-- 5. Append-only ticket audit trail
CREATE TABLE IF NOT EXISTS ticket_status_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_id UUID NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    changed_by UUID REFERENCES users(id) ON DELETE SET NULL,
    action VARCHAR(40) NOT NULL CHECK (action IN (
        'created',
        'status_changed',
        'assigned',
        'priority_changed',
        'reopened',
        'comment_added',
        'attachment_added'
    )),
    from_value TEXT,
    to_value TEXT,
    note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ticket_history_ticket_created
    ON ticket_status_history (ticket_id, created_at ASC);
