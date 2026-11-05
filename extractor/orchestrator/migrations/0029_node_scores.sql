-- Laptop scores (2026-11-03): each laptop declares its hardware and the exact models it holds; the orchestrator keeps
-- its presence across sessions (heartbeats that arrived, sessions that ended mid-task) and writes one reliability and
-- one performance score with their parts (qos.node_scores), which the admin app's Laptops page shows.

SET search_path = resume_extractor, public;

ALTER TABLE nodes ADD COLUMN IF NOT EXISTS presence jsonb;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS scores jsonb;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS scored_at timestamptz;

CREATE OR REPLACE VIEW admin_nodes AS
  SELECT id, display_name, trust_tier, status, agent_version,
         coalesce(capabilities -> 'task_types', '[]'::jsonb) AS task_types, capabilities ->> 'power' AS power,
         last_seen_at, enrolled_at,
         (status = 'active' AND last_seen_at > now() - interval '90 seconds') AS connected,
         scores, scored_at, capabilities -> 'hardware' AS hardware,
         coalesce(capabilities -> 'llm', capabilities -> 'embedder') AS model
  FROM nodes;
