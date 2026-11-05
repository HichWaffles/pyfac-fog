-- Skill links are reviewed by a model, not an admin (orchestrator/broader.py `review`): a second, independent call
-- judges each proposal and says why. reviewed_by is 'model:<name>' for its decisions and an admin's email for theirs;
-- the model only ever reviews links still 'proposed', so an admin's decision on the Skill links page is final.

SET search_path = resume_extractor, public;

ALTER TABLE broader_proposals ADD COLUMN review_reason text;

DROP VIEW admin_broader_proposals;
CREATE VIEW admin_broader_proposals AS
  SELECT p.subject, p.object, p.status, p.reason, p.model, p.proposed_at, p.reviewed_by, p.reviewed_at, p.review_reason,
         (SELECT label FROM concept_labels WHERE concept_uri = p.subject AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS subject_label,
         (SELECT label FROM concept_labels WHERE concept_uri = p.object AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS object_label
  FROM broader_proposals p;

GRANT SELECT ON admin_broader_proposals TO pyfac_admin;
GRANT UPDATE (review_reason) ON broader_proposals TO pyfac_admin;
-- pyfac-retrieval holds the ontology in memory and checks every minute whether an import changed it.
GRANT SELECT ON ontology_revisions TO pyfac_retrieval;
