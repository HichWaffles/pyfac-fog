-- Relevance and similarity for other teams (2026-10-22). A data API key may have the `relevant` scope, for a
-- student's most relevant sponsors and offers (GET /v1/resumes/{job_id}/relevant) and a team's own resume's
-- (POST /v1/relevant), and the `similar` scope, for how similar two things are (POST /v1/similar). A team's own
-- posting ranked against every student (POST /v1/match/job) goes with `match`. As with `match`, the data API checks
-- the key, logs and limits the call, and pyfac-retrieval ranks; readings of a team's texts are cached in
-- search_intents like searches.
SET search_path = resume_extractor, public;

ALTER TABLE api_keys DROP CONSTRAINT IF EXISTS api_keys_scopes_check;
ALTER TABLE api_keys ADD CONSTRAINT api_keys_scopes_check
  CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['profiles', 'files', 'match', 'relevant', 'similar']::text[]);
