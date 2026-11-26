// What the Ontology page's server and browser code share (lib/ontology.ts reads it from the database).

export type NodeSource = "esco" | "vocabulary" | "model";
export const EDGE_SOURCES = ["esco", "vocabulary", "model link", "model group"] as const;
export type EdgeSource = (typeof EDGE_SOURCES)[number];

/** Compact, for ~18 000 concepts: nodes as [uri, label, kind, source], edges as [narrower, broader, source] indexes. */
export type OntologyData = {
  nodes: [string, string, string, NodeSource][];
  edges: [number, number, number][];
};

export type ConceptRelation = {
  predicate: string;
  dir: "out" | "in";
  uri: string;
  label: string | null;
  total: number;
};
export type ConceptDetails = {
  description: string | null;
  labels: { language: string; label: string; label_type: string }[];
  /** ESCO's other links (RELATED_*: skill to skill, REQUIRES_*: occupation to skill) and implies links (IMPLIES), the
   * first of each kind. */
  relations: ConceptRelation[];
};
