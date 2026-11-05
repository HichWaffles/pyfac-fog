-- A failure on our side (a deadline, a bug, a model, scanner or storage error) never ends a job: the student is only
-- told when the document itself is the problem. The job is retried, and after JOB_SYSTEM_RETRIES attempts it is parked
-- as 'stalled' for a person (POST /admin/jobs/{id}/retry resumes it). See runtime.py: _system_failure.
SET search_path = resume_extractor, public;
ALTER TABLE jobs DROP CONSTRAINT jobs_status_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_status_check
  CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled', 'stalled'));
ALTER TABLE jobs ADD COLUMN system_retries smallint NOT NULL DEFAULT 0;
