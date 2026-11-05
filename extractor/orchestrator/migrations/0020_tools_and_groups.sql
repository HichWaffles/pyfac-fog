-- Tools the ontology doesn't know and groups of alike skills, proposed by a model and reviewed by another
-- (orchestrator/groups.py), 2026-10-26.
--
-- Tools: a name students write that links to nothing ("Vercel") becomes a local concept (custom:tool:…) once approved.
-- The trigger below adds it to the ontology on approval and takes its names out again when an approval is withdrawn,
-- so an admin's decision on the Skill links page counts the same as the reviewer's.
--
-- Groups: skills that do the same job, so one can stand in for another (Firebase, Supabase: backend-as-a-service).
-- A group is a local concept (custom:group:…) and its members its children: skills under the same specific parent are
-- near each other in matching (retrieval/skills.py). A member counts once both the group and the membership are
-- approved. skill_hierarchy is every BROADER link matching uses: ESCO's, approved broader links, approved members.

SET search_path = resume_extractor, public;

CREATE TABLE tool_proposals (
  key           text PRIMARY KEY,                -- the name as students write it, normalised
  uri           text NOT NULL UNIQUE,            -- custom:tool:…, a concept once approved
  label         text NOT NULL,                   -- its English name
  labels        jsonb NOT NULL,                  -- [{language, label, label_type, normalized}]: what approval adds
  description   text NOT NULL,
  written       text[] NOT NULL,                 -- how students and offers wrote it
  uses          int NOT NULL,                    -- students and offers, when proposed
  status        text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'rejected')),
  reason        text NOT NULL,
  model         text NOT NULL,
  proposed_at   timestamptz NOT NULL DEFAULT now(),
  reviewed_by   text,
  reviewed_at   timestamptz,
  review_reason text
);
CREATE INDEX tool_proposals_status ON tool_proposals (status);

-- Every name the model was asked about: a run never asks twice. outcome: new_tool | known | not_a_tool.
CREATE TABLE tools_asked (
  key      text PRIMARY KEY,
  model    text NOT NULL,
  outcome  text NOT NULL,
  asked_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE skill_groups (
  uri           text PRIMARY KEY REFERENCES concepts(uri) ON DELETE CASCADE,     -- custom:group:…
  status        text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'rejected')),
  reason        text NOT NULL,
  model         text NOT NULL,
  proposed_at   timestamptz NOT NULL DEFAULT now(),
  reviewed_by   text,
  reviewed_at   timestamptz,
  review_reason text
);

CREATE TABLE group_members (
  subject       text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  group_uri     text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  status        text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'rejected')),
  reason        text NOT NULL,
  model         text NOT NULL,
  proposed_at   timestamptz NOT NULL DEFAULT now(),
  reviewed_by   text,
  reviewed_at   timestamptz,
  review_reason text,
  PRIMARY KEY (subject, group_uri),
  CHECK (subject <> group_uri)
);
CREATE INDEX group_members_status ON group_members (status);

CREATE TABLE groups_asked (
  concept_uri text PRIMARY KEY REFERENCES concepts(uri) ON DELETE CASCADE,
  model       text NOT NULL,
  proposed    int NOT NULL,
  asked_at    timestamptz NOT NULL DEFAULT now()
);

-- A group from the local vocabulary file (it_skills.json) has no skill_groups row: it counts as approved.
CREATE VIEW skill_hierarchy AS
  SELECT subject, object FROM concept_relations WHERE predicate = 'BROADER'
  UNION SELECT subject, object FROM broader_proposals WHERE status = 'approved'
  UNION SELECT m.subject, m.group_uri FROM group_members m LEFT JOIN skill_groups g ON g.uri = m.group_uri
        WHERE m.status = 'approved' AND coalesce(g.status, 'approved') = 'approved';

-- A tool approved: its concept and names join the ontology. Withdrawn: its names go (the concept stays, nameless, for
-- the CVs already linked to it). Either way a new ontology revision, which pyfac-retrieval notices within a minute.
-- SECURITY DEFINER: an admin's UPDATE on the Skill links page may add concepts without the admin role writing to them.
CREATE FUNCTION apply_tool_proposal() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = resume_extractor, public AS $$
DECLARE
  rev int;
BEGIN
  IF NEW.status = 'approved' AND (TG_OP = 'INSERT' OR OLD.status <> 'approved') THEN
    INSERT INTO ontology_revisions(sources) VALUES (jsonb_build_array(jsonb_build_object(
      'kind', 'tool', 'uri', NEW.uri, 'status', 'approved', 'by', coalesce(NEW.reviewed_by, NEW.model)))) RETURNING id INTO rev;
    INSERT INTO concepts(uri, namespace, kind, description, revision_id)
      VALUES (NEW.uri, 'custom', 'Skill', jsonb_build_object('en', NEW.description), rev)
      ON CONFLICT (uri) DO UPDATE SET description = EXCLUDED.description, revision_id = rev;
    INSERT INTO concept_labels(concept_uri, language, label, label_type, normalized, source_id)
      SELECT NEW.uri, l.language, l.label, l.label_type, l.normalized, 'model:tools'
      FROM jsonb_to_recordset(NEW.labels) AS l(language text, label text, label_type text, normalized text)
      ON CONFLICT DO NOTHING;
  ELSIF TG_OP = 'UPDATE' AND OLD.status = 'approved' AND NEW.status <> 'approved' THEN
    INSERT INTO ontology_revisions(sources) VALUES (jsonb_build_array(jsonb_build_object(
      'kind', 'tool', 'uri', NEW.uri, 'status', NEW.status, 'by', coalesce(NEW.reviewed_by, NEW.model))));
    DELETE FROM concept_labels WHERE concept_uri = NEW.uri AND source_id = 'model:tools';
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER tool_proposals_apply AFTER INSERT OR UPDATE OF status ON tool_proposals
  FOR EACH ROW EXECUTE FUNCTION apply_tool_proposal();

-- What the admin app lists.
CREATE VIEW admin_tool_proposals AS
  SELECT key, uri, label, description, written, uses, status, reason, model, proposed_at, reviewed_by, reviewed_at,
         review_reason
  FROM tool_proposals;

CREATE VIEW admin_group_members AS
  SELECT m.subject, m.group_uri, m.status, m.reason, m.model, m.proposed_at, m.reviewed_by, m.reviewed_at, m.review_reason,
         (SELECT label FROM concept_labels WHERE concept_uri = m.subject AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS subject_label,
         (SELECT label FROM concept_labels WHERE concept_uri = m.group_uri AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS group_label,
         coalesce(g.status, 'approved') AS group_status
  FROM group_members m LEFT JOIN skill_groups g ON g.uri = m.group_uri;

CREATE VIEW admin_skill_groups AS
  SELECT g.uri, g.status, g.reason, g.model, g.proposed_at, g.reviewed_by, g.reviewed_at, g.review_reason,
         (SELECT label FROM concept_labels WHERE concept_uri = g.uri AND label_type = 'preferred'
          ORDER BY language <> 'en' LIMIT 1) AS label,
         c.description->>'en' AS description
  FROM skill_groups g JOIN concepts c ON c.uri = g.uri;

GRANT SELECT ON admin_tool_proposals, admin_group_members, admin_skill_groups TO pyfac_admin;
GRANT SELECT, UPDATE (status, reviewed_by, reviewed_at, review_reason) ON tool_proposals, skill_groups, group_members
  TO pyfac_admin;
GRANT SELECT ON skill_hierarchy, skill_groups, group_members TO pyfac_retrieval;
