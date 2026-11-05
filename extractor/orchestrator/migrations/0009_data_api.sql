-- pyfac-data-api (data_api/): read access to the reviewed resumes for other teams, with managed keys. A key is made and
-- revoked in the admin app (as pyfac_admin), dies on its own at expires_at (six months by default), and only its
-- SHA-256 is stored: the key itself is shown once. Every request is logged in api_key_uses. The API connects as
-- pyfac_data_api, which may read only data_api_resumes and check keys; the orchestrator gives it a password at start
-- (DATA_API_DB_PASSWORD), until then it cannot log in.
SET search_path = resume_extractor, public;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pyfac_data_api') THEN
    CREATE ROLE pyfac_data_api NOLOGIN;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS api_keys (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  prefix        text NOT NULL UNIQUE CHECK (prefix ~ '^[0-9a-f]{8}$'),  -- the key is pfk_<prefix>_<secret>
  secret_hash   text NOT NULL CHECK (secret_hash ~ '^[0-9a-f]{64}$'),  -- sha256 hex of the whole key
  name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  scopes        text[] NOT NULL CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['profiles', 'files']::text[]),
  created_by    text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,
  revoked_at    timestamptz,
  revoked_by    text,
  last_used_at  timestamptz,
  CHECK (expires_at > created_at)
);

CREATE TABLE IF NOT EXISTS api_key_uses (
  id      bigserial PRIMARY KEY,
  key_id  uuid NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
  at      timestamptz NOT NULL DEFAULT now(),
  method  text NOT NULL,
  path    text NOT NULL,
  status  smallint NOT NULL,
  job_id  uuid
);
CREATE INDEX IF NOT EXISTS api_key_uses_key_at ON api_key_uses (key_id, at DESC);

-- Reviewed resumes: completed jobs with a profile (relink jobs update their original's profile and are left out).
-- Erased resumes are gone from jobs, so they are gone here too.
CREATE OR REPLACE VIEW data_api_resumes AS
  SELECT j.id AS job_id, j.client_ref AS student_id, j.source, j.completed_at, j.content_type, j.size_bytes,
         j.blob_key, p.profile, p.created_at AS profile_at
  FROM jobs j JOIN profiles p ON p.job_id = j.id
  WHERE j.status = 'completed' AND j.relink_of IS NULL;

GRANT USAGE ON SCHEMA resume_extractor TO pyfac_data_api;
GRANT SELECT ON data_api_resumes TO pyfac_data_api;
GRANT SELECT, UPDATE (last_used_at) ON api_keys TO pyfac_data_api;
GRANT INSERT ON api_key_uses TO pyfac_data_api;
GRANT USAGE ON SEQUENCE api_key_uses_id_seq TO pyfac_data_api;

GRANT SELECT, INSERT, UPDATE (revoked_at, revoked_by) ON api_keys TO pyfac_admin;
GRANT SELECT ON api_key_uses TO pyfac_admin;
