-- Recruiting: a sponsor's email domains (2026-10-29).
--
-- An admin may allow a sponsor's domain (company.example): whoever signs in to recruit.pyfac.com with a Google account
-- of exactly that domain becomes one of the sponsor's recruiters, without being added one by one. By default only a
-- Google Workspace account the company manages counts (Google's `hd` claim equals the domain), since a personal Google
-- account made with a work address outlives the job; `workspace_only = false` also takes any verified address of the
-- domain (companies on Microsoft 365), and the admin app says so. Subdomains are not included: each is its own row.
-- A domain belongs to one sponsor. Free mail providers are refused by the admin app.
--
-- recruiters.via_domain: the domain a recruiter joined through (null: added by an admin). Removing such a recruiter
-- blocks them (recruit_blocked), else the domain would let them back in at their next sign-in; adding them by hand
-- lifts it. recruit_sponsors.seat_cap: how many recruiters the sponsor may have before domain sign-ins are refused
-- (null: no cap; admins may still add by hand beyond it).
--
-- pyfac-retrieval adds the recruiter at sign-in (retrieval/app.py, /internal/recruit/me?signin=1) and records it as
-- 'joined'; the admin app manages domains, caps and blocks.
SET search_path = resume_extractor, public;

CREATE TABLE IF NOT EXISTS recruit_domains (
  domain          text PRIMARY KEY CHECK (length(domain) <= 253
                    AND domain ~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$'),
  sponsor_id      integer NOT NULL REFERENCES recruit_sponsors(sponsor_id) ON DELETE CASCADE,
  workspace_only  boolean NOT NULL DEFAULT true,
  added_by        text NOT NULL,
  added_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS recruit_domains_sponsor ON recruit_domains (sponsor_id);

CREATE TABLE IF NOT EXISTS recruit_blocked (
  email       text PRIMARY KEY CHECK (email = lower(email) AND email ~ '^[^@\s]+@[^@\s]+$'),
  sponsor_id  integer,
  blocked_by  text NOT NULL,
  blocked_at  timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE recruiters ADD COLUMN IF NOT EXISTS via_domain text;
ALTER TABLE recruit_sponsors ADD COLUMN IF NOT EXISTS seat_cap integer DEFAULT 10
  CHECK (seat_cap IS NULL OR seat_cap BETWEEN 1 AND 1000);

ALTER TABLE recruit_events DROP CONSTRAINT IF EXISTS recruit_events_action_check;
ALTER TABLE recruit_events ADD CONSTRAINT recruit_events_action_check CHECK (action IN (
  'signin', 'joined', 'list', 'profile', 'file', 'download_all', 'denied', 'offer_upload', 'offer_match', 'offer_edit',
  'offer_hide'));

GRANT SELECT ON recruit_domains, recruit_blocked TO pyfac_retrieval;
GRANT INSERT ON recruiters TO pyfac_retrieval;

GRANT SELECT, INSERT, UPDATE, DELETE ON recruit_domains, recruit_blocked TO pyfac_admin;
GRANT UPDATE (seat_cap) ON recruit_sponsors TO pyfac_admin;
