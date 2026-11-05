-- Relink after ontology updates (spec 01 §6.6): a relink job re-links one completed profile's stored mentions.
SET search_path = resume_extractor, public;
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_profile_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_profile_check CHECK (profile IN ('staged','one_shot','relink'));
ALTER TABLE jobs ADD COLUMN relink_of uuid REFERENCES jobs(id) ON DELETE CASCADE;
CREATE UNIQUE INDEX jobs_one_active_relink ON jobs (relink_of) WHERE status IN ('queued','running');
-- What linking needs once the raw text is purged: segment date ranges, the reference date, each query's context.
ALTER TABLE profiles ADD COLUMN link_state jsonb NOT NULL DEFAULT '{}';
