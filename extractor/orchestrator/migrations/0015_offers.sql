-- Job postings and PFE books (2026-10-21): a second kind of document through the same pipeline (scan, text, then
-- core/offers.py: split into offers, one reading per offer, vectors), stored as offers the recruiting site matches
-- students to.
--
-- offer_books: one uploaded document (a PFE book, a posting, pasted text), by whom, for which sponsor's recruiters
--   (null: an admin's). Written by pyfac-retrieval when it submits the document; hidden, not deleted, when removed.
-- offers: what the orchestrator read in it, one row per offer (the reading as data, the recruiter's edits apart in
--   edited, the vector of its text for matching). Written by the orchestrator's offer_persist step.
SET search_path = resume_extractor, public;

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_profile_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_profile_check CHECK (profile IN ('staged', 'one_shot', 'relink', 'offers'));

CREATE TABLE IF NOT EXISTS offer_books (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id       uuid NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
  sponsor_id   integer,                                  -- recruit_sponsors.sponsor_id; null for admins
  uploaded_by  text NOT NULL CHECK (length(uploaded_by) BETWEEN 3 AND 320),
  filename     text NOT NULL CHECK (length(filename) BETWEEN 1 AND 200),
  created_at   timestamptz NOT NULL DEFAULT now(),
  hidden_at    timestamptz,
  hidden_by    text
);
CREATE INDEX IF NOT EXISTS offer_books_sponsor ON offer_books (sponsor_id, created_at DESC);

CREATE TABLE IF NOT EXISTS offers (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id      uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  position    smallint NOT NULL,                         -- order in the document
  ref         text,
  title       text NOT NULL,
  organization text,
  data        jsonb NOT NULL,                            -- core/schemas/offers.py OfferLLM, requirements with concepts
  dropped     text[] NOT NULL DEFAULT '{}',              -- what code removed from the reading (unquoted requirements)
  edited      jsonb,                                     -- a recruiter's corrections (must/nice skills, topics), or null
  edited_by   text,
  edited_at   timestamptz,
  model       text,
  vec         vector(256),
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (job_id, position)
);

-- A book as the recruiting site lists it: how its reading is going (the job's status and error), and its offers.
CREATE OR REPLACE VIEW recruit_offer_books AS
  SELECT b.id, b.job_id, b.sponsor_id, b.uploaded_by, b.filename, b.created_at, j.status, j.phase, j.error_code,
         j.completed_at, (SELECT count(*)::int FROM offers o WHERE o.job_id = b.job_id) AS offers
  FROM offer_books b JOIN jobs j ON j.id = b.job_id
  WHERE b.hidden_at IS NULL;

GRANT SELECT, INSERT, UPDATE (hidden_at, hidden_by) ON offer_books TO pyfac_retrieval;
GRANT SELECT, UPDATE (edited, edited_by, edited_at) ON offers TO pyfac_retrieval;
GRANT SELECT ON recruit_offer_books TO pyfac_retrieval;

-- What recruiters do with offers is recorded like the rest of their reads (pyfac-retrieval).
ALTER TABLE recruit_events DROP CONSTRAINT IF EXISTS recruit_events_action_check;
ALTER TABLE recruit_events ADD CONSTRAINT recruit_events_action_check CHECK (action IN (
  'signin', 'list', 'profile', 'file', 'download_all', 'denied', 'offer_upload', 'offer_match', 'offer_edit', 'offer_hide'));
