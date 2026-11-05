-- The admin app's logs (2026-10-29): each page's log is filtered, paged and exported (admin/lib/logs.ts). The Laptops
-- page reads the laptops' own history beside the admins' laptop actions; the others read tables it could already read.
-- Indexes for the filters that would otherwise scan: by person, and the API keys' requests across every key.

SET search_path = resume_extractor, public;

GRANT SELECT ON node_events TO pyfac_admin;

CREATE INDEX IF NOT EXISTS admin_events_actor_at ON admin_events (actor, at DESC);
CREATE INDEX IF NOT EXISTS api_key_uses_at ON api_key_uses (at DESC);
CREATE INDEX IF NOT EXISTS node_events_at ON node_events (at DESC);
