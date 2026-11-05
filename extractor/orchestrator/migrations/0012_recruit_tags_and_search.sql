-- Recruiting, second step (2026-10-19): sponsors' skill tags, and the recruiters' searches read by a model.
--
-- recruit_sponsors.skill_tags: a few skills an admin writes next to the description, as written ("Flutter",
-- "Spring Boot"). pyfac-retrieval links each one to the ontology by exact label (as the pipeline's exact lookup does)
-- and a pool's closeness becomes 0.7 × the description's cosine + 0.3 × the share of tags a student's skills cover.
-- Admins only, like the description.
--
-- search_intents: what the model read in a recruiter's search (skills, study statuses, schools, literal words), kept
-- for every distinct search so it is asked once per wording, model and prompt (the key covers all three).
SET search_path = resume_extractor, public;

ALTER TABLE recruit_sponsors ADD COLUMN IF NOT EXISTS skill_tags text[] NOT NULL DEFAULT '{}'
  CHECK (cardinality(skill_tags) <= 12);

CREATE TABLE IF NOT EXISTS search_intents (
  key           text PRIMARY KEY,                -- sha256 of prompt version, model and the normalised search
  query         text NOT NULL CHECK (length(query) <= 700),
  intent        jsonb NOT NULL,
  model         text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_used_at  timestamptz NOT NULL DEFAULT now(),
  uses          integer NOT NULL DEFAULT 1
);

GRANT UPDATE (skill_tags) ON recruit_sponsors TO pyfac_admin;
GRANT SELECT, INSERT, UPDATE (last_used_at, uses) ON search_intents TO pyfac_retrieval;
-- The ontology (public ESCO data and the local IT vocabulary), to link tags and searched skills.
GRANT SELECT ON concepts, concept_labels, alias_bindings, concept_relations TO pyfac_retrieval;   -- + the hierarchy, for domains
-- Erasures, so a deleted resume leaves pools at once (the rest of the cache is refreshed every 20 minutes).
GRANT SELECT ON erased_jobs TO pyfac_retrieval;

-- What pyfac-retrieval's cache is keyed on: a pool is kept until a resume is reviewed, replaced, re-extracted,
-- relinked to a new ontology revision or erased, so the view also carries when each profile was written and its
-- ontology revision (relinking updates a profile in place). Columns appended: CREATE OR REPLACE keeps the old ones.
CREATE OR REPLACE VIEW recruit_resumes AS
  SELECT DISTINCT ON (r.student_id) r.job_id, r.student_id, r.completed_at, r.content_type, r.blob_key, r.profile,
         e.model, e.vec, r.profile_at, p.ontology_revision
  FROM data_api_resumes r
  JOIN embeddings e ON e.job_id = r.job_id AND e.kind = 'candidate'
  JOIN profiles p ON p.job_id = r.job_id
  WHERE r.student_id IS NOT NULL
  ORDER BY r.student_id, r.completed_at DESC, e.id DESC;
