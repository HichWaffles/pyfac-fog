-- Matching for other teams (2026-10-20): a data API key may have the `match` scope, for POST /v1/match, which ranks
-- every student's latest reviewed resume against a query in plain language. The data API checks the key, logs the
-- call in api_key_uses and limits it per hour, then asks pyfac-retrieval (internal, its own secret) to rank, so the
-- keys stay in one place: pyfac-retrieval never reads api_keys. With `match` alone a key gets job ids, scores and the
-- matched skills; profiles come back only if the key also has `profiles`.
SET search_path = resume_extractor, public;

ALTER TABLE api_keys DROP CONSTRAINT IF EXISTS api_keys_scopes_check;
ALTER TABLE api_keys ADD CONSTRAINT api_keys_scopes_check
  CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['profiles', 'files', 'match']::text[]);
