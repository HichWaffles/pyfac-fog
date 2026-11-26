import "server-only";
import { q } from "@/lib/data";
import {
  EDGE_SOURCES,
  type ConceptDetails,
  type ConceptRelation,
  type EdgeSource,
  type NodeSource,
  type OntologyData,
} from "@/lib/ontology-shared";

// The whole ontology for the Ontology page (migration 0021): every named concept (ESCO, the local IT vocabulary, what
// the model added) and every "is a kind of" link matching counts (skill_hierarchy), with where each comes from. Public
// data, nothing about a student. One concept's details are read when an admin opens it, with its implies links
// (migration 0022: React → JavaScript), which aren't drawn: they'd tangle the tree.

export type { ConceptDetails, OntologyData } from "@/lib/ontology-shared";

export async function getOntology(): Promise<OntologyData> {
  const [nodes, edges] = await Promise.all([
    q<{ uri: string; label: string; kind: string; source: NodeSource }>(
      "SELECT uri, label, kind, source FROM admin_ontology_nodes",
    ),
    q<{ subject: string; object: string; source: EdgeSource }>(
      "SELECT subject, object, source FROM admin_ontology_edges",
    ),
  ]);
  const index = new Map(nodes.map((n, i) => [n.uri, i]));
  const out: OntologyData = { nodes: nodes.map((n) => [n.uri, n.label, n.kind, n.source]), edges: [] };
  for (const e of edges) {
    const s = index.get(e.subject),
      o = index.get(e.object);
    if (s !== undefined && o !== undefined && s !== o) out.edges.push([s, o, EDGE_SOURCES.indexOf(e.source)]);
  }
  return out;
}

const SHOWN = 60;

export async function getConcept(uri: string): Promise<ConceptDetails | null> {
  const [concept] = await q<{ description: Record<string, string> }>(
    "SELECT description FROM concepts WHERE uri = $1",
    [uri],
  );
  if (!concept) return null;
  const [labels, relations] = await Promise.all([
    q<ConceptDetails["labels"][number]>(
      `SELECT language, label, label_type FROM concept_labels WHERE concept_uri = $1 AND label_type <> 'hidden'
       ORDER BY language <> 'en', label_type <> 'preferred', label`,
      [uri],
    ),
    q<ConceptRelation>(
      `WITH r AS (SELECT predicate, 'out' AS dir, object AS uri FROM concept_relations WHERE subject = $1 AND predicate <> 'BROADER'
                  UNION ALL
                  SELECT predicate, 'in', subject FROM concept_relations WHERE object = $1 AND predicate <> 'BROADER'
                  UNION ALL
                  SELECT 'IMPLIES', 'out', object FROM skill_implications WHERE subject = $1
                  UNION ALL
                  SELECT 'IMPLIES', 'in', subject FROM skill_implications WHERE object = $1),
            named AS (SELECT r.*, (SELECT label FROM concept_labels WHERE concept_uri = r.uri AND label_type = 'preferred'
                                   ORDER BY language <> 'en' LIMIT 1) AS label FROM r),
            ranked AS (SELECT named.*, count(*) OVER w AS total, row_number() OVER (w ORDER BY label) AS i
                       FROM named WINDOW w AS (PARTITION BY predicate, dir))
       SELECT predicate, dir, uri, label, total::int FROM ranked WHERE i <= $2 ORDER BY predicate, dir, label`,
      [uri, SHOWN],
    ),
  ]);
  const d = concept.description ?? {};
  return { description: d.en || d.fr || null, labels, relations };
}
