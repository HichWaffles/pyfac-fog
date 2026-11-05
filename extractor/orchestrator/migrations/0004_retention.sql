-- Retention purge (spec 01 §18): marks jobs whose raw data (file, text, task payloads) is gone.
SET search_path = resume_extractor, public;
ALTER TABLE jobs ADD COLUMN raw_purged_at timestamptz;
CREATE INDEX jobs_purge_idx ON jobs (completed_at) WHERE raw_purged_at IS NULL;
