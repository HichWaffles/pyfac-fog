-- Who may sign in to the admin app (admin/): emails added from the app itself. The app's ADMIN_BOOTSTRAP_EMAILS are
-- always allowed on top of these, so nobody can lock everyone out. Emails are stored lower-cased.
SET search_path = resume_extractor, public;
CREATE TABLE IF NOT EXISTS admin_users (
  email     text PRIMARY KEY CHECK (email = lower(email) AND position('@' IN email) > 1),
  added_by  text NOT NULL,
  added_at  timestamptz NOT NULL DEFAULT now()
);
