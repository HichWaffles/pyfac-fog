-- Skills' broader links where ESCO's tree is too coarse (orchestrator/broader.py). ESCO files "optical character
-- recognition software" under "software and applications development and analysis", next to Python, and "computer
-- vision" under "ICT not elsewhere classified": nothing says OCR is computer vision. The model proposes the missing
-- link from the nearest concepts; an admin approves or rejects it in the admin app. Approved links count like ESCO's
-- own BROADER in matching (retrieval/skills.py): a narrower skill implies the broader one.

SET search_path = resume_extractor, public;

CREATE TABLE broader_proposals (
  subject     text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,     -- the narrower skill
  object      text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,     -- the broader one
  status      text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'rejected')),
  reason      text NOT NULL,
  model       text NOT NULL,
  proposed_at timestamptz NOT NULL DEFAULT now(),
  reviewed_by text,
  reviewed_at timestamptz,
  PRIMARY KEY (subject, object),
  CHECK (subject <> object)
);
CREATE INDEX broader_proposals_status ON broader_proposals (status);

-- Every concept the model was asked about, with or without an answer: a run never asks twice.
CREATE TABLE broader_asked (
  concept_uri text PRIMARY KEY REFERENCES concepts(uri) ON DELETE CASCADE,
  model       text NOT NULL,
  proposed    int NOT NULL,
  asked_at    timestamptz NOT NULL DEFAULT now()
);

-- What the admin app lists: each link with both skills' English names and why the model proposed it.
CREATE VIEW admin_broader_proposals AS
  SELECT p.subject, p.object, p.status, p.reason, p.model, p.proposed_at, p.reviewed_by, p.reviewed_at,
         (SELECT label FROM concept_labels WHERE concept_uri = p.subject AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS subject_label,
         (SELECT label FROM concept_labels WHERE concept_uri = p.object AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS object_label
  FROM broader_proposals p;

GRANT SELECT ON admin_broader_proposals TO pyfac_admin;
GRANT SELECT, UPDATE (status, reviewed_by, reviewed_at) ON broader_proposals TO pyfac_admin;
GRANT SELECT ON broader_proposals TO pyfac_retrieval;
