-- Allow personal (non-project) tasks so every employee can add their own tasks
-- even if they are not yet assigned to a project.
ALTER TABLE tasks ALTER COLUMN project_id DROP NOT NULL;
