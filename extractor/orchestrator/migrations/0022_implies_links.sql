-- Implies links (orchestrator/implies.py), 2026-10-27: having one skill means having another, without being a kind of
-- it. React is built on JavaScript, Flutter apps are written in Dart, PostgreSQL speaks SQL, TypeScript is a superset of
-- JavaScript. In matching (retrieval/skills.py) such a link counts exactly like a narrower skill: asked for JavaScript,
-- a student who lists React has it, at React's strength. Unlike "is a kind of" it makes nothing near: React and Node.js
-- both imply JavaScript without being alike.
--
-- Proposed by a model and approved as proposed (SKILL_LINKS_AUTO_APPROVE) or reviewed by a second call, like broader
-- links. An admin may reject or approve one on the Skill links page, or add one by hand there: their decision is final.

SET search_path = resume_extractor, public;

CREATE TABLE implies_proposals (
  subject       text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,     -- the skill a CV lists (React)
  object        text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,     -- what having it means having (JavaScript)
  status        text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'rejected')),
  reason        text NOT NULL,
  model         text NOT NULL,                   -- the proposing model, or 'by hand' for an admin's
  proposed_at   timestamptz NOT NULL DEFAULT now(),
  reviewed_by   text,
  reviewed_at   timestamptz,
  review_reason text,
  PRIMARY KEY (subject, object),
  CHECK (subject <> object)
);
CREATE INDEX implies_proposals_status ON implies_proposals (status);

-- Every concept the model was asked about: a run never asks twice.
CREATE TABLE implies_asked (
  concept_uri text PRIMARY KEY REFERENCES concepts(uri) ON DELETE CASCADE,
  model       text NOT NULL,
  proposed    int NOT NULL,
  asked_at    timestamptz NOT NULL DEFAULT now()
);

-- Every implies link matching counts.
CREATE VIEW skill_implications AS
  SELECT subject, object FROM implies_proposals WHERE status = 'approved';

CREATE VIEW admin_implies_proposals AS
  SELECT p.subject, p.object, p.status, p.reason, p.model, p.proposed_at, p.reviewed_by, p.reviewed_at, p.review_reason,
         (SELECT label FROM concept_labels WHERE concept_uri = p.subject AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS subject_label,
         (SELECT label FROM concept_labels WHERE concept_uri = p.object AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS object_label
  FROM implies_proposals p;

GRANT SELECT ON admin_implies_proposals, skill_implications TO pyfac_admin;
GRANT SELECT, INSERT, UPDATE (status, reviewed_by, reviewed_at, review_reason) ON implies_proposals TO pyfac_admin;
GRANT SELECT ON skill_implications, implies_proposals TO pyfac_retrieval;
