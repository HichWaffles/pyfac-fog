-- Every skill-links run (orchestrator/skill_links.py), 2026-10-27: an admin's from the Skill links page, or one the
-- extractor starts itself at a CV upload when many CVs came in since the last run or more than a week went by. A run
-- still going (no finished_at, started less than STALE_H hours ago) keeps a second one from starting, whichever replica
-- asks.

SET search_path = resume_extractor, public;

CREATE TABLE skill_link_runs (
  id          bigserial PRIMARY KEY,
  started_at  timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  trigger     text NOT NULL,                     -- admin | auto:cvs | auto:week | baseline
  cvs         int NOT NULL DEFAULT 0,            -- CVs uploaded (new or again) since the run before
  result      jsonb
);

-- Counting starts now: no run at once on deploy, the first after a week or enough new CVs.
INSERT INTO skill_link_runs(trigger, finished_at) VALUES ('baseline', now());

CREATE VIEW admin_skill_link_runs AS
  SELECT id, started_at, finished_at, trigger, cvs, result FROM skill_link_runs;

GRANT SELECT ON admin_skill_link_runs TO pyfac_admin;
