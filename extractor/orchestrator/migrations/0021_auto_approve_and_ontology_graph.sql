-- Skill links, new tools and groups approved as the model proposes them (SKILL_LINKS_AUTO_APPROVE, orchestrator/
-- broader.py, groups.py), and the admin app's Ontology page, which draws the whole ontology as a graph, 2026-10-26.

SET search_path = resume_extractor, public;

-- What waits today counts at once, as a run would approve it: a link whose opposite counts (or was proposed first)
-- is rejected instead. Approving a tool adds it to the ontology (its trigger, migration 0020).
UPDATE broader_proposals p SET status = 'approved', reviewed_by = 'auto', reviewed_at = now(),
       review_reason = 'Approved as proposed.'
WHERE p.status = 'proposed'
  AND NOT EXISTS (SELECT 1 FROM broader_proposals r WHERE r.subject = p.object AND r.object = p.subject
                  AND (r.status = 'approved' OR (r.status = 'proposed' AND (r.proposed_at, r.subject) < (p.proposed_at, p.subject))));
UPDATE broader_proposals SET status = 'rejected', reviewed_by = 'auto', reviewed_at = now(),
       review_reason = 'The opposite link counts already.'
WHERE status = 'proposed';
UPDATE tool_proposals SET status = 'approved', reviewed_by = 'auto', reviewed_at = now(),
       review_reason = 'Approved as proposed.' WHERE status = 'proposed';
UPDATE skill_groups SET status = 'approved', reviewed_by = 'auto', reviewed_at = now(),
       review_reason = 'Approved as proposed.' WHERE status = 'proposed';
UPDATE group_members SET status = 'approved', reviewed_by = 'auto', reviewed_at = now(),
       review_reason = 'Approved as proposed.' WHERE status = 'proposed';

-- Every concept with a name (a withdrawn tool keeps its concept, nameless: left out), named in English if it can be.
-- source: esco, vocabulary (it_skills.json) or model (an approved tool, or a group the model made).
CREATE VIEW admin_ontology_nodes AS
  SELECT DISTINCT ON (c.uri) c.uri, l.label, c.kind,
         CASE WHEN c.namespace <> 'custom' THEN 'esco'
              WHEN EXISTS (SELECT 1 FROM tool_proposals t WHERE t.uri = c.uri)
                OR EXISTS (SELECT 1 FROM skill_groups g WHERE g.uri = c.uri) THEN 'model'
              ELSE 'vocabulary' END AS source
  FROM concepts c JOIN concept_labels l ON l.concept_uri = c.uri AND l.label_type = 'preferred'
  ORDER BY c.uri, l.language <> 'en';

-- Every link matching counts as "is a kind of" (skill_hierarchy), with where it comes from.
CREATE VIEW admin_ontology_edges AS
  SELECT r.subject, r.object, CASE WHEN c.namespace = 'custom' THEN 'vocabulary' ELSE 'esco' END AS source
  FROM concept_relations r JOIN concepts c ON c.uri = r.subject WHERE r.predicate = 'BROADER'
  UNION SELECT subject, object, 'model link' FROM broader_proposals WHERE status = 'approved'
  UNION SELECT m.subject, m.group_uri, 'model group' FROM group_members m LEFT JOIN skill_groups g ON g.uri = m.group_uri
        WHERE m.status = 'approved' AND coalesce(g.status, 'approved') = 'approved';

-- The ontology is public data (ESCO and our own vocabulary): nothing about a student.
GRANT SELECT ON admin_ontology_nodes, admin_ontology_edges, concepts, concept_labels, concept_relations TO pyfac_admin;
