-- `erase` can arrive before its `submit`: the site replaced or deleted a CV that was still waiting in the queue
-- (queue messages never expire). The id is remembered so the submit is dropped when it arrives, instead of creating
-- a job for a CV the student withdrew. Also stops a redelivered submit from re-creating an erased job.
SET search_path = resume_extractor, public;
CREATE TABLE erased_jobs (
  job_id     uuid PRIMARY KEY,
  erased_at  timestamptz NOT NULL DEFAULT now()
);
