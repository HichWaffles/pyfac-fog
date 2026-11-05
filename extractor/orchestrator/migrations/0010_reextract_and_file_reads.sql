-- Re-extraction and the site's and admin app's file reads (2026-10-17).
--
-- jobs.skip_gate: a re-extraction the owner asked for in the admin app (POST /admin/jobs/{id}/reextract) goes on even
-- when the "not a resume" gate says no.
--
-- File reads for people, not teams: a student downloading their own CV on the site, and an admin previewing one, both
-- go through pyfac-data-api (the only app that may read the files), each with its own secret. Every read is written to
-- file_reads, which is also what the per-caller rate limits count, so even a stolen secret can only read a few files
-- an hour, all of them on record. data_api_files lists only what those reads need: which student a file belongs to.
SET search_path = resume_extractor, public;

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS skip_gate boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS file_reads (
  id      bigserial PRIMARY KEY,
  at      timestamptz NOT NULL DEFAULT now(),
  caller  text NOT NULL CHECK (caller IN ('site', 'admin')),
  actor   text NOT NULL CHECK (length(actor) BETWEEN 1 AND 320),   -- the student's id (site) or the admin's email
  what    text NOT NULL CHECK (what IN ('file', 'profile')),
  job_id  uuid,
  status  smallint NOT NULL
);
CREATE INDEX IF NOT EXISTS file_reads_caller_at ON file_reads (caller, at DESC);
CREATE INDEX IF NOT EXISTS file_reads_actor_at ON file_reads (caller, actor, at DESC);

-- Files that passed the scan (in the clean container), whatever became of the review. Erased CVs are gone from jobs.
CREATE OR REPLACE VIEW data_api_files AS
  SELECT j.id AS job_id, j.client_ref AS student_id, j.source, j.blob_key, j.content_type, j.size_bytes
  FROM jobs j
  WHERE j.blob_key LIKE 'clean/%' AND j.relink_of IS NULL AND j.status <> 'cancelled';

GRANT SELECT ON data_api_files TO pyfac_data_api;
GRANT SELECT, INSERT ON file_reads TO pyfac_data_api;
GRANT USAGE ON SEQUENCE file_reads_id_seq TO pyfac_data_api;
GRANT SELECT ON file_reads TO pyfac_admin;
