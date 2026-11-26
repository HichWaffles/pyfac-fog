import { hierarchy, pack } from "d3-hierarchy";
import type { NodeSource, OntologyData } from "@/lib/ontology-shared";

// The ontology laid out as nested circles: each concept sits inside its broader concept's circle, so zooming into a
// circle is going down the tree. A concept with several broader ones (ESCO files many skills twice) is drawn under the
// most specific (fewest children) of those nearer the top; its other links show when it's selected. Concepts outside
// the tree go into clusters of their own: ESCO's occupations (not filed in a tree here), concepts filed under nothing,
// and the rare loop.

export type Source = NodeSource | "cluster";

export type Concept = {
  uri: string;
  label: string;
  kind: string;
  source: Source;
  x: number;
  y: number;
  r: number; // its own disc
  cx: number;
  cy: number;
  cr: number; // the circle of what's under it (cr 0: nothing is)
  parent: number; // the circle it's drawn in (-1: the top)
  parents: { i: number; source: number }[]; // every broader concept, with the link's source (EDGE_SOURCES)
  children: number[]; // every narrower concept
  descendants: number;
};

const CLUSTERS = {
  occupations: "Occupations",
  unfiled: "Filed under nothing",
  loop: "In a loop of links",
} as const;

export function layOut(data: OntologyData): Concept[] {
  const concepts: Concept[] = data.nodes.map(([uri, label, kind, source]) => ({
    uri,
    label,
    kind,
    source,
    x: 0,
    y: 0,
    r: 0,
    cx: 0,
    cy: 0,
    cr: 0,
    parent: -1,
    parents: [],
    children: [],
    descendants: 0,
  }));
  for (const [s, o, source] of data.edges) {
    concepts[s].parents.push({ i: o, source });
    concepts[o].children.push(s);
  }

  // Depth from the top, shortest path: a concept is drawn under a broader one nearer the top, so never in a loop.
  const n = concepts.length;
  const depth = new Int32Array(n).fill(-1);
  const queue: number[] = [];
  concepts.forEach((c, i) => {
    if (c.parents.length === 0 && c.children.length > 0) {
      depth[i] = 0;
      queue.push(i);
    }
  });
  for (let h = 0; h < queue.length; h++) {
    for (const c of concepts[queue[h]].children) {
      if (depth[c] < 0) {
        depth[c] = depth[queue[h]] + 1;
        queue.push(c);
      }
    }
  }

  const clusters = new Map<keyof typeof CLUSTERS, number>();
  const cluster = (key: keyof typeof CLUSTERS) => {
    if (!clusters.has(key)) {
      clusters.set(key, concepts.length);
      concepts.push({
        uri: `cluster:${key}`,
        label: CLUSTERS[key],
        kind: "Cluster",
        source: "cluster",
        x: 0,
        y: 0,
        r: 0,
        cx: 0,
        cy: 0,
        cr: 0,
        parent: -1,
        parents: [],
        children: [],
        descendants: 0,
      });
    }
    return clusters.get(key)!;
  };
  for (let i = 0; i < n; i++) {
    const c = concepts[i];
    if (depth[i] === 0) continue;
    if (depth[i] > 0) {
      let best = -1;
      for (const p of c.parents) {
        if (
          depth[p.i] >= 0 &&
          depth[p.i] < depth[i] &&
          (best < 0 || concepts[p.i].children.length < concepts[best].children.length)
        )
          best = p.i;
      }
      c.parent = best;
    } else {
      c.parent = cluster(
        c.parents.length === 0 && c.children.length === 0
          ? c.kind === "Occupation"
            ? "occupations"
            : "unfiled"
          : "loop",
      );
    }
  }

  const under: number[][] = concepts.map(() => []);
  const top: number[] = [];
  concepts.forEach((c, i) => (c.parent < 0 ? top : under[c.parent]).push(i));

  // A circle holds its concept's own disc ("self", weighted by how much is under it) and its narrower concepts.
  type Datum = { i: number; self?: boolean };
  const root = hierarchy<Datum>({ i: -1 }, (d) => {
    if (d.self) return undefined;
    const kids = d.i < 0 ? top : under[d.i];
    if (!kids.length) return undefined;
    return [...(d.i < 0 ? [] : [{ i: d.i, self: true }]), ...kids.map((k) => ({ i: k }))];
  });
  root.sum((d) => (d.self ? 1 + Math.sqrt(under[d.i].length) : d.i >= 0 && under[d.i].length === 0 ? 1 : 0));
  const laid = pack<Datum>().size([4000, 4000]).padding(2)(root);
  for (const node of laid.descendants()) {
    const { i, self } = node.data;
    if (i < 0) continue;
    const c = concepts[i];
    if (self || !node.children) {
      c.x = node.x;
      c.y = node.y;
      c.r = node.r;
    } else {
      c.cx = node.x;
      c.cy = node.y;
      c.cr = node.r;
      c.descendants = node.leaves().length - 1;
    }
  }
  return concepts;
}

/** The chain of circles from the top down to `i`. */
export function path(concepts: Concept[], i: number): number[] {
  const out: number[] = [];
  for (let at = i; at >= 0 && out.length < 32; at = concepts[at].parent) out.unshift(at);
  return out;
}
