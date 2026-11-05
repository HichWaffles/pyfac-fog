-- The pipeline version each CV was last read with, 2026-10-28: the admin app's "re-extract" offers the CVs read with
-- an older one than the extractor runs now (health_snapshots.pipeline_version). Only ids and versions, never content.
-- A re-extraction stamps the job with the version that reads it (runtime.reextract_job).

SET search_path = resume_extractor, public;

CREATE OR REPLACE VIEW admin_job_versions AS
  SELECT id AS job_id, pipeline_version FROM jobs WHERE profile <> 'relink';

GRANT SELECT ON admin_job_versions TO pyfac_admin;
