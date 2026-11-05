-- Sponsors' recruiters (recruit.pyfac.com) and the admin app's audit trail (2026-10-19).
--
-- A recruiter is a Google email an admin adds in the admin app, tied to one sponsor. They see a pool of students, not
-- everyone: the share of reviewed resumes their sponsor's tier allows (recruit_tiers, set by admins; a tier without a
-- row sees nobody), taken closest first to the sponsor's description. The description is for admins only: neither
-- the sponsor nor its recruiters ever see it, nor that a pool exists. pyfac-retrieval (retrieval/) embeds it with the
-- extractor's embedding model (into description_vec) and compares it with each student's `candidate` vector.
--
-- Admins (admin_users, and the bootstrap emails pyfac-retrieval is given) may sign in too, and see every student with a
-- reviewed resume, newest first.
--
-- pyfac-retrieval connects as pyfac_retrieval: it reads the reviewed resumes, their candidate vectors and the recruiter
-- tables, and writes only the description's vector and recruit_events. The orchestrator gives it a password at start
-- (RETRIEVAL_DB_PASSWORD), until then it cannot log in. The admin app (pyfac_admin) manages the recruiter tables and
-- writes admin_events, the record of who changed access or settings.
SET search_path = resume_extractor, public;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pyfac_retrieval') THEN
    CREATE ROLE pyfac_retrieval NOLOGIN;
  END IF;
END $$;

-- The site's sponsor tiers (pyfac.sponsors.tier, in the content database).
CREATE TABLE IF NOT EXISTS recruit_tiers (
  tier          text PRIMARY KEY CHECK (tier IN ('PLATINUM', 'GOLD', 'SILVER', 'BRONZE')),
  pool_percent  real NOT NULL CHECK (pool_percent > 0 AND pool_percent <= 100),
  updated_by    text NOT NULL,
  updated_at    timestamptz NOT NULL DEFAULT now()
);

-- A sponsor as recruiting knows it: a copy of its name and tier from the content database (the admin app refreshes
-- them whenever it saves the sponsor), and the description its pool is drawn from.
CREATE TABLE IF NOT EXISTS recruit_sponsors (
  sponsor_id        integer PRIMARY KEY,                    -- pyfac.sponsors.id (content database)
  name              text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  tier              text NOT NULL CHECK (tier IN ('PLATINUM', 'GOLD', 'SILVER', 'BRONZE')),
  description       text NOT NULL DEFAULT '' CHECK (length(description) <= 4000),
  description_vec   vector(256),                            -- pyfac-retrieval's, of exactly this description
  vec_model         text,
  vec_sha256        text,                                   -- sha256 of the description the vector was made from
  updated_by        text NOT NULL,
  updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS recruiters (
  email         text PRIMARY KEY CHECK (email = lower(email) AND email ~ '^[^@\s]+@[^@\s]+$'),
  sponsor_id    integer NOT NULL REFERENCES recruit_sponsors(sponsor_id) ON DELETE CASCADE,
  added_by      text NOT NULL,
  added_at      timestamptz NOT NULL DEFAULT now(),
  last_seen_at  timestamptz
);
CREATE INDEX IF NOT EXISTS recruiters_sponsor ON recruiters (sponsor_id);

-- Everything a recruiter does, refused attempts included; also what the per-hour limits count.
CREATE TABLE IF NOT EXISTS recruit_events (
  id          bigserial PRIMARY KEY,
  at          timestamptz NOT NULL DEFAULT now(),
  recruiter   text NOT NULL CHECK (length(recruiter) BETWEEN 1 AND 320),
  sponsor_id  integer,
  action      text NOT NULL CHECK (action IN ('signin', 'list', 'profile', 'file', 'download_all', 'denied')),
  job_id      uuid,
  status      smallint NOT NULL,
  detail      jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS recruit_events_recruiter_at ON recruit_events (recruiter, at DESC);
CREATE INDEX IF NOT EXISTS recruit_events_at ON recruit_events (at DESC);

-- Who changed access or settings in the admin app (admins, recruiters, tiers, descriptions, keys, deletions).
CREATE TABLE IF NOT EXISTS admin_events (
  id      bigserial PRIMARY KEY,
  at      timestamptz NOT NULL DEFAULT now(),
  actor   text NOT NULL,
  action  text NOT NULL CHECK (length(action) BETWEEN 1 AND 60),
  target  text,
  detail  jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS admin_events_at ON admin_events (at DESC);

-- Each student's latest reviewed resume with its candidate vector: what pools are drawn from. A student whose resume
-- has no candidate vector (an empty profile) is in no pool. Only vectors of the sponsor's own model are compared.
CREATE OR REPLACE VIEW recruit_resumes AS
  SELECT DISTINCT ON (r.student_id) r.job_id, r.student_id, r.completed_at, r.content_type, r.blob_key, r.profile,
         e.model, e.vec
  FROM data_api_resumes r
  JOIN embeddings e ON e.job_id = r.job_id AND e.kind = 'candidate'
  WHERE r.student_id IS NOT NULL
  ORDER BY r.student_id, r.completed_at DESC, e.id DESC;

GRANT USAGE ON SCHEMA resume_extractor TO pyfac_retrieval;
GRANT SELECT ON recruit_resumes, recruit_tiers, data_api_resumes, admin_users TO pyfac_retrieval;
GRANT SELECT, UPDATE (description_vec, vec_model, vec_sha256) ON recruit_sponsors TO pyfac_retrieval;
GRANT SELECT, UPDATE (last_seen_at) ON recruiters TO pyfac_retrieval;
GRANT SELECT, INSERT ON recruit_events TO pyfac_retrieval;
GRANT USAGE ON SEQUENCE recruit_events_id_seq TO pyfac_retrieval;

GRANT SELECT, INSERT, UPDATE, DELETE ON recruit_tiers, recruiters TO pyfac_admin;
GRANT SELECT, INSERT, DELETE, UPDATE (name, tier, description, updated_by, updated_at) ON recruit_sponsors TO pyfac_admin;
GRANT SELECT ON recruit_events TO pyfac_admin;
GRANT SELECT, INSERT ON admin_events TO pyfac_admin;
GRANT USAGE ON SEQUENCE admin_events_id_seq TO pyfac_admin;
