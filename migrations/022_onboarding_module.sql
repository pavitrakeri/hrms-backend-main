-- Onboarding checklists module: per-employee milestone tasks persisted in Postgres.
CREATE TABLE IF NOT EXISTS onboarding_tasks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    owner_label TEXT NOT NULL DEFAULT 'New joiner',
    due_offset_days INT NOT NULL DEFAULT 0,
    sort_order INT NOT NULL DEFAULT 0,
    is_done BOOLEAN NOT NULL DEFAULT false,
    completed_at TIMESTAMPTZ,
    completed_by UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_onboarding_employee_task UNIQUE (employee_id, category, title)
);

CREATE INDEX IF NOT EXISTS idx_onboarding_tasks_employee_sort
    ON onboarding_tasks (employee_id, sort_order);
