-- The entry vectors of each candidate (2026-10-20), for the recruiting search's "best entry" channel
-- (retrieval/ranking.py): every job, project, degree, certification and activity the pipeline embedded (kind
-- 'segment'), the three summaries, and each skill not linked to the ontology with its CV context (kind 'skill'). A
-- search scores a student by the entry closest to the query, so one strong project counts even when the whole
-- profile is about something else. Only for the resumes recruit_resumes holds, read as pyfac_retrieval.
SET search_path = resume_extractor, public;

CREATE OR REPLACE VIEW recruit_entry_vectors AS
  SELECT e.job_id, e.kind, e.ref, e.model, e.vec
  FROM embeddings e
  JOIN recruit_resumes r ON r.job_id = e.job_id
  WHERE e.kind IN ('segment', 'summary.profile', 'summary.experience', 'summary.activity', 'skill');

GRANT SELECT ON recruit_entry_vectors TO pyfac_retrieval;
