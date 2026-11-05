-- The certificates catalogue (orchestrator/certificates.py), 2026-10-28: the certificates students hold, each once,
-- whatever its spelling ("MS-900", "MS900 certificate", "Microsoft 365 Fundamentals" are one), with what kind it is and
-- the skills it attests. A recruiter's search asks for a certificate by name and finds every spelling of it; the skills
-- a certificate attests count towards a search's skills, less than skills shown in work (retrieval/certificates.py).
--
-- Started from a reviewed seed (data/certificates.json); every name students write that it doesn't know is put to a
-- model once: the same as a certificate in the catalogue, a new one (proposed, approved at once with
-- SKILL_LINKS_AUTO_APPROVE), or not a certificate at all (a fragment, a club, a degree, a spoken language). An admin may
-- reject or approve a certificate; the model never touches one an admin decided.

SET search_path = resume_extractor, public;

CREATE TABLE certificates (
  id            text PRIMARY KEY,                 -- cert:aws-certified-cloud-practitioner
  name          text NOT NULL,                    -- its official name, in English
  short         text,                             -- its usual short name: "AZ-900", "CCNA", "TOEIC"
  issuer        text NOT NULL,                    -- "Amazon Web Services"
  issuer_short  text,                             -- "AWS"
  kind          text NOT NULL CHECK (kind IN ('exam', 'course', 'language', 'licence')),
  description   text NOT NULL,
  aliases       text[] NOT NULL DEFAULT '{}',     -- other names it goes by
  status        text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'rejected')),
  reason        text NOT NULL,
  model         text NOT NULL,                    -- the proposing model, or 'seed'
  proposed_at   timestamptz NOT NULL DEFAULT now(),
  reviewed_by   text,
  reviewed_at   timestamptz,
  review_reason text
);
CREATE INDEX certificates_status ON certificates (status);

-- The skills a certificate attests, by their usual names, linked to the ontology where a name is a concept's.
CREATE TABLE certificate_skills (
  certificate  text NOT NULL REFERENCES certificates(id) ON DELETE CASCADE,
  label        text NOT NULL,
  concept_uri  text REFERENCES concepts(uri) ON DELETE SET NULL,
  PRIMARY KEY (certificate, label)
);

-- Every certificate name students wrote, normalised, as it was settled: never asked twice.
-- outcome: seed (one of the seed's names) | alias (one of a certificate's names) | same | new | not_a_certificate.
CREATE TABLE certificate_names (
  key          text PRIMARY KEY,
  written      text NOT NULL,
  issuer       text,
  certificate  text REFERENCES certificates(id) ON DELETE SET NULL,
  outcome      text NOT NULL CHECK (outcome IN ('seed', 'alias', 'same', 'new', 'not_a_certificate')),
  reason       text,
  model        text,
  asked_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX certificate_names_certificate ON certificate_names (certificate);

CREATE VIEW admin_certificates AS
  SELECT c.id, c.name, c.short, c.issuer, c.issuer_short, c.kind, c.description, c.aliases, c.status, c.reason, c.model,
         c.proposed_at, c.reviewed_by, c.reviewed_at, c.review_reason,
         coalesce((SELECT array_agg(s.label ORDER BY s.label) FROM certificate_skills s WHERE s.certificate = c.id),
                  '{}') AS skills,
         (SELECT array_agg(n.written ORDER BY n.written) FROM certificate_names n WHERE n.certificate = c.id) AS written
  FROM certificates c;

-- The catalogue is public knowledge (what AZ-900 is): nothing about a student. Names students wrote are only names.
GRANT SELECT ON admin_certificates TO pyfac_admin;
GRANT SELECT, UPDATE (status, reviewed_by, reviewed_at, review_reason) ON certificates TO pyfac_admin;
GRANT SELECT ON certificates, certificate_skills, certificate_names TO pyfac_retrieval;
