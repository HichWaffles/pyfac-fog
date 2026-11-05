-- The admin app reads the system's state straight from here, so opening it never wakes the (scaled-to-zero)
-- extractor, and it still works when the extractor is down. It connects as pyfac_admin, which may read only these
-- views and the health snapshot, and change only the admin allowlist and enrollment tokens. Never profiles, CV text or
-- task data. The orchestrator gives the role a password at start (ADMIN_DB_PASSWORD); until then it cannot log in.
SET search_path = resume_extractor, public;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pyfac_admin') THEN
    CREATE ROLE pyfac_admin NOLOGIN;
  END IF;
END $$;

-- What the orchestrator last saw of its own health, written every minute while it is awake. Stale = asleep (scaled
-- to zero) or down; the admin app tells the two apart from the queue.
CREATE TABLE IF NOT EXISTS health_snapshots (
  id                     text PRIMARY KEY,               -- 'orchestrator'
  mode                   text NOT NULL,
  pipeline_version       text NOT NULL,
  workers_available      boolean NOT NULL,
  checks                 jsonb NOT NULL,                 -- {database: {ok, ms, detail}, llm: …, embeddings, clamav, ontology}
  student_failure_codes  text[] NOT NULL,                -- the failures a student is told about (the document's)
  started_at             timestamptz NOT NULL,
  recorded_at            timestamptz NOT NULL
);

CREATE OR REPLACE VIEW admin_job_counts AS
  SELECT status, count(*)::int AS n FROM jobs WHERE profile <> 'relink' GROUP BY status;

CREATE OR REPLACE VIEW admin_job_ages AS
  SELECT min(created_at) FILTER (WHERE status = 'queued') AS oldest_queued,
         min(created_at) FILTER (WHERE status = 'running') AS oldest_running,
         (SELECT count(*)::int FROM jobs WHERE profile = 'relink' AND status IN ('queued', 'running')) AS relinks_active
  FROM jobs WHERE profile <> 'relink';

CREATE OR REPLACE VIEW admin_last_24h AS
  SELECT count(*) FILTER (WHERE status = 'completed')::int AS completed,
         count(*) FILTER (WHERE status = 'failed')::int AS failed,
         count(*) FILTER (WHERE status = 'completed' AND completed_at > now() - interval '1 hour')::int AS last_hour,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at))
           FILTER (WHERE status = 'completed') AS median_s
  FROM jobs WHERE profile <> 'relink' AND completed_at > now() - interval '24 hours';

CREATE OR REPLACE VIEW admin_failures_7d AS
  SELECT coalesce(error_code, 'unknown') AS code, count(*)::int AS n
  FROM jobs WHERE status IN ('failed', 'stalled') AND updated_at > now() - interval '7 days'
  GROUP BY 1;

CREATE OR REPLACE VIEW admin_tasks AS
  SELECT split_part(type, '.', 1) AS type, status, count(*)::int AS n, min(created_at) AS oldest
  FROM tasks WHERE status IN ('pending', 'ready', 'leased', 'running') GROUP BY 1, 2;

CREATE OR REPLACE VIEW admin_webhooks AS
  SELECT count(*)::int AS pending, min(next_at) AS oldest, max(attempts) AS max_attempts
  FROM webhook_outbox WHERE delivered_at IS NULL;

CREATE OR REPLACE VIEW admin_stalled AS
  SELECT id, source, phase, error_code, system_retries, created_at, updated_at
  FROM jobs WHERE status = 'stalled' ORDER BY updated_at DESC LIMIT 50;

-- Connected = active and seen in the last 90 s (the gateway records heartbeats every ~30 s).
CREATE OR REPLACE VIEW admin_nodes AS
  SELECT id, display_name, trust_tier, status, agent_version,
         coalesce(capabilities -> 'task_types', '[]'::jsonb) AS task_types, capabilities ->> 'power' AS power,
         last_seen_at, enrolled_at,
         (status = 'active' AND last_seen_at > now() - interval '90 seconds') AS connected
  FROM nodes;

GRANT USAGE ON SCHEMA resume_extractor TO pyfac_admin;
GRANT SELECT ON admin_job_counts, admin_job_ages, admin_last_24h, admin_failures_7d, admin_tasks, admin_webhooks,
                admin_stalled, admin_nodes, health_snapshots TO pyfac_admin;
GRANT SELECT, INSERT, DELETE ON admin_users TO pyfac_admin;
GRANT INSERT ON enrollment_tokens TO pyfac_admin;
