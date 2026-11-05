-- merge runs on nodes (decision 2026-10-12): a 'compute' task needs no model, only CPU.
SET search_path = resume_extractor, public;
ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_kind_check;
ALTER TABLE tasks ADD CONSTRAINT tasks_kind_check CHECK (kind IN ('internal','document','llm','embed','compute'));
