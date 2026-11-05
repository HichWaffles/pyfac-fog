-- The admin dashboard's job figures are about CVs (2026-10-22): job postings and PFE books (profile 'offers',
-- migration 0015) run through the same queue but are left out of them, as relinks are, and counted apart in
-- admin_job_ages.offers_active. A stalled offer job still shows in admin_stalled, to be retried like any other.
SET search_path = resume_extractor, public;

CREATE OR REPLACE VIEW admin_job_counts AS
  SELECT status, count(*)::int AS n FROM jobs WHERE profile NOT IN ('relink', 'offers') GROUP BY status;

-- Columns appended: CREATE OR REPLACE keeps the old ones in place.
CREATE OR REPLACE VIEW admin_job_ages AS
  SELECT min(created_at) FILTER (WHERE status = 'queued') AS oldest_queued,
         min(created_at) FILTER (WHERE status = 'running') AS oldest_running,
         (SELECT count(*)::int FROM jobs WHERE profile = 'relink' AND status IN ('queued', 'running')) AS relinks_active,
         (SELECT count(*)::int FROM jobs WHERE profile = 'offers' AND status IN ('queued', 'running')) AS offers_active
  FROM jobs WHERE profile NOT IN ('relink', 'offers');

CREATE OR REPLACE VIEW admin_last_24h AS
  SELECT count(*) FILTER (WHERE status = 'completed')::int AS completed,
         count(*) FILTER (WHERE status = 'failed')::int AS failed,
         count(*) FILTER (WHERE status = 'completed' AND completed_at > now() - interval '1 hour')::int AS last_hour,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at))
           FILTER (WHERE status = 'completed') AS median_s
  FROM jobs WHERE profile NOT IN ('relink', 'offers') AND completed_at > now() - interval '24 hours';

CREATE OR REPLACE VIEW admin_failures_7d AS
  SELECT coalesce(error_code, 'unknown') AS code, count(*)::int AS n
  FROM jobs WHERE status IN ('failed', 'stalled') AND profile <> 'offers' AND updated_at > now() - interval '7 days'
  GROUP BY 1;
