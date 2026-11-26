"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type Graph from "graphology";
import type Sigma from "sigma";
import { glass } from "@/components/ui";
import { EDGE_SOURCES, type ConceptDetails, type OntologyData } from "@/lib/ontology-shared";
import { layOut, path, type Concept, type Source } from "./layout";

// The whole ontology as nested circles (layout.ts), drawn with sigma.js (WebGL: ~18 000 concepts stay smooth). Zoom
// into a circle to go down the tree; click a concept to open it: the view flies to it, its broader and narrower
// concepts light up and the panel shows what it is. The open concept is in the address (?c=…), so the browser's back
// button goes back and a link opens the same view. Search with "/", Esc closes.

// Colour says where a concept comes from, the one thing the shape doesn't (dataviz palette, dark steps, first three
// slots: they stay apart for every kind of colour vision). Always next to a word in the legend and the panel.
const COLOUR: Record<Source, string> = { esco: "#3987e5", model: "#d95926", vocabulary: "#199e70", cluster: "#64748b" };
const SOURCE_WORD: Record<Source, string> = {
  esco: "ESCO",
  vocabulary: "Our IT vocabulary",
  model: "Added by the model",
  cluster: "Group of the page",
};
const EDGE_WORD: Record<(typeof EDGE_SOURCES)[number], string> = {
  esco: "ESCO",
  vocabulary: "our vocabulary",
  "model link": "model link",
  "model group": "model group",
};
const KIND_WORD: Record<string, string> = {
  Skill: "Skill",
  Knowledge: "Knowledge",
  SkillGroup: "Group of skills",
  Occupation: "Occupation",
  ISCOGroup: "Group of occupations",
  Cluster: "Group",
};
const CLUSTER_NOTE: Record<string, string> = {
  "cluster:occupations": "ESCO's occupations, not filed in a tree here. Open one to see the skills it needs.",
  "cluster:unfiled": "Concepts no link files under anything, and nothing under them.",
  "cluster:loop": "Concepts whose links only lead back to each other.",
};
// Out of focus: the same colour a quarter strong on the page's background (solid: sigma's WebGL lightens alpha), so the
// map keeps its shape around what's open.
const DIM: Record<Source, string> = { esco: "#162e4e", model: "#3e221f", vocabulary: "#0e3431", cluster: "#212938" };
const LINK = "rgba(148, 178, 222, 0.22)";
const MODEL_LINK = "rgba(217, 89, 38, 0.6)";
const FOCUS_LINK = "rgba(203, 217, 238, 0.85)";
const RELATION_WORD: Record<string, string> = {
  "RELATED_ESSENTIAL out": "Goes with (essential)",
  "RELATED_OPTIONAL out": "Goes with (optional)",
  "RELATED_ESSENTIAL in": "Needed with (essential)",
  "RELATED_OPTIONAL in": "Needed with (optional)",
  "REQUIRES_ESSENTIAL out": "Needs (essential)",
  "REQUIRES_OPTIONAL out": "Needs (optional)",
  "REQUIRES_ESSENTIAL in": "Needed by occupations (essential)",
  "REQUIRES_OPTIONAL in": "Needed by occupations (optional)",
  "IMPLIES out": "Implies",
  "IMPLIES in": "Implied by",
};
const SHOWN = 40;

type Details = { uri: string; state: "error" } | ({ uri: string; state: "ok" } & ConceptDetails);

const fold = (s: string) => s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

export default function OntologyGraph() {
  const [concepts, setConcepts] = useState<Concept[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [selected, setSelected] = useState<number>(-1);
  const [details, setDetails] = useState<Details | null>(null);
  const [showLinks, setShowLinks] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [expanded, setExpanded] = useState(false);

  const stage = useRef<HTMLDivElement>(null);
  const rings = useRef<HTMLCanvasElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const sigma = useRef<Sigma | null>(null);
  const view = useRef({ selected: -1, hovered: -1, showLinks: false, focus: new Set<number>() });
  const refocusRef = useRef<() => void>(() => {});

  const byUri = useMemo(() => new Map((concepts ?? []).map((c, i) => [c.uri, i])), [concepts]);
  const folded = useMemo(() => (concepts ?? []).map((c) => fold(c.label)), [concepts]);

  // Load and lay out once.
  useEffect(() => {
    let gone = false;
    fetch("/api/ontology")
      .then(async (r) => {
        const body = await r.json();
        if (!r.ok) throw new Error(body.error ?? "The ontology can't be read right now.");
        if (!gone) setConcepts(layOut(body as OntologyData));
      })
      .catch((e: Error) => !gone && setFailed(e.message));
    return () => {
      gone = true;
    };
  }, []);

  // Fly so that a concept's circle (or, for a leaf, the circle it's in) fills most of the view.
  const flyTo = useCallback(
    (i: number) => {
      const s = sigma.current;
      if (!s || !concepts || i < 0) return;
      const c = concepts[i];
      const home = c.cr > 0 ? c : (concepts[c.parent] ?? c);
      const [x, y, r] =
        c.cr > 0
          ? [c.cx, c.cy, c.cr]
          : [c.x, c.y, home !== c ? Math.max(Math.min(home.cr, c.r * 14), c.r * 5) : c.r * 6];
      const centre = s.graphToViewport({ x, y });
      const edge = s.graphToViewport({ x: x + r, y });
      const radius = Math.hypot(edge.x - centre.x, edge.y - centre.y) || 1;
      const { width, height } = s.getDimensions();
      const camera = s.getCamera();
      const target = s.viewportToFramedGraph(centre);
      camera.animate(
        { x: target.x, y: target.y, ratio: camera.ratio * (radius / (0.42 * Math.min(width, height))) },
        { duration: 650, easing: "cubicInOut" },
      );
    },
    [concepts],
  );

  const select = useCallback(
    (i: number, how: "push" | "replace" | "none" = "push") => {
      setSelected(i);
      setExpanded(false);
      if (how !== "none" && concepts) {
        const url = new URL(window.location.href);
        if (i >= 0) url.searchParams.set("c", concepts[i].uri);
        else url.searchParams.delete("c");
        window.history[how === "push" ? "pushState" : "replaceState"]({ c: i >= 0 ? concepts[i].uri : null }, "", url);
      }
      if (i >= 0) flyTo(i);
    },
    [concepts, flyTo],
  );

  // The graph: built once the layout is ready.
  useEffect(() => {
    if (!concepts || !stage.current) return;
    let killed = false;
    let instance: Sigma | null = null;
    const font = getComputedStyle(document.body).fontFamily;
    (async () => {
      const [{ default: GraphClass }, { default: SigmaClass }] = await Promise.all([
        import("graphology"),
        import("sigma"),
      ]);
      if (killed || !stage.current) return;
      const graph: Graph = new GraphClass({ type: "directed", multi: false });
      concepts.forEach((c, i) =>
        graph.addNode(i, { x: c.x, y: c.y, size: c.r, label: c.label, color: COLOUR[c.source] }),
      );
      // Links aren't sigma's edges: its edge widths grow with the zoom like the discs. drawRings draws them.
      instance = new SigmaClass(graph, stage.current, {
        itemSizesReference: "positions",
        zoomToSizeRatioFunction: (ratio) => ratio,
        minCameraRatio: 0.0008,
        maxCameraRatio: 1.6,
        labelFont: font,
        labelSize: 13,
        labelWeight: "500",
        labelColor: { color: "#dbe7f7" },
        labelDensity: 0.9,
        labelGridCellSize: 110,
        labelRenderedSizeThreshold: 9,
        zIndex: true,
        defaultDrawNodeHover: drawHover,
        nodeReducer: (node, data) => {
          const i = Number(node);
          const v = view.current;
          if (i === v.selected || i === v.hovered) return { ...data, forceLabel: true, highlighted: true, zIndex: 2 };
          if (v.focus.size && !v.focus.has(i))
            return { ...data, color: DIM[concepts[i].source], label: null, zIndex: 0 };
          if (v.focus.has(i)) return { ...data, forceLabel: v.focus.size <= 40, zIndex: 1 };
          return data;
        },
      });
      sigma.current = instance;

      instance.on("clickNode", ({ node }) => select(Number(node)));
      instance.on("clickStage", () => select(-1));
      instance.on("enterNode", ({ node }) => {
        view.current.hovered = Number(node);
        refocus();
        stage.current!.style.cursor = "pointer";
      });
      instance.on("leaveNode", () => {
        view.current.hovered = -1;
        refocus();
        stage.current!.style.cursor = "";
      });
      instance.on("afterRender", drawRings);
      drawRings(); // sigma's first frame came before the listener

      // Open what the address names, or the whole map.
      const start = new URL(window.location.href).searchParams.get("c");
      const at = start ? (byUri.get(start) ?? -1) : -1;
      if (at >= 0) {
        setSelected(at);
        setTimeout(() => flyTo(at), 250);
      } // once the stage has its size
    })();

    // Who lights up: the selected (or hovered) concept, everything it's a kind of, and what's under it.
    function refocus() {
      const v = view.current;
      v.focus = new Set<number>();
      for (const x of [v.selected, v.hovered]) {
        if (x < 0) continue;
        v.focus.add(x);
        concepts![x].parents.forEach((p) => v.focus.add(p.i));
        concepts![x].children.forEach((ch) => v.focus.add(ch));
        if (concepts![x].parent >= 0) v.focus.add(concepts![x].parent);
      }
      instance?.refresh({ skipIndexation: true });
    }
    refocusRef.current = refocus;

    // The circles: what's under each concept, drawn behind the discs, brighter for the open one and its path.
    function drawRings() {
      const s = instance,
        canvas = rings.current;
      if (!s || !canvas || !concepts) return;
      const { width, height } = s.getDimensions();
      const dpr = window.devicePixelRatio || 1;
      if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
        canvas.width = Math.round(width * dpr);
        canvas.height = Math.round(height * dpr);
      }
      const ctx = canvas.getContext("2d")!;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);
      const lit = new Set(view.current.selected >= 0 ? path(concepts, view.current.selected) : []);
      const zero = s.graphToViewport({ x: 0, y: 0 }),
        one = s.graphToViewport({ x: 1, y: 0 });
      const unit = Math.hypot(one.x - zero.x, one.y - zero.y); // pixels per unit of the layout
      const named: [number, number, number, number][] = [];
      for (let i = 0; i < concepts.length; i++) {
        const c = concepts[i];
        if (!c.cr) continue;
        const r = c.cr * unit;
        if (r < 7) continue;
        const p = s.graphToViewport({ x: c.cx, y: c.cy });
        if (p.x + r < 0 || p.x - r > width || p.y + r < 0 || p.y - r > height) continue;
        ctx.beginPath();
        ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(147, 197, 253, 0.025)";
        ctx.fill();
        ctx.lineWidth = lit.has(i) ? 1.5 : 1;
        ctx.strokeStyle = lit.has(i) ? "rgba(125, 211, 252, 0.55)" : "rgba(147, 197, 253, 0.14)";
        ctx.stroke();
        named.push([i, p.x, p.y, r]);
      }
      // Links, at the same width at any zoom: every one when asked, and always the open or hovered concept's.
      const at = (i: number) => s.graphToViewport({ x: concepts[i].x, y: concepts[i].y });
      const line = (a: number, b: number, colour: string, w: number) => {
        const pa = at(a),
          pb = at(b);
        ctx.beginPath();
        ctx.moveTo(pa.x, pa.y);
        ctx.lineTo(pb.x, pb.y);
        ctx.strokeStyle = colour;
        ctx.lineWidth = w;
        ctx.stroke();
      };
      const { selected, hovered, showLinks } = view.current;
      if (showLinks) {
        concepts.forEach((c, i) => c.parents.forEach((p) => line(i, p.i, p.source >= 2 ? MODEL_LINK : LINK, 0.6)));
      }
      for (const x of new Set([selected, hovered])) {
        if (x < 0) continue;
        concepts[x].parents.forEach((p) => line(x, p.i, p.source >= 2 ? COLOUR.model : FOCUS_LINK, 1.6));
        concepts[x].children.forEach((ch) => {
          const link = concepts[ch].parents.find((p) => p.i === x)!;
          line(ch, x, link.source >= 2 ? COLOUR.model : FOCUS_LINK, 1.2);
        });
      }
      // A circle big enough on screen carries its concept's name at its top, so the map reads before any click.
      const focus = view.current.focus;
      for (const [i, x, y, r] of named) {
        if (r < 42) continue;
        const size = Math.min(17, 10 + r / 40);
        ctx.font = `600 ${size}px ${font}`;
        const label = concepts[i].label;
        if (ctx.measureText(label).width > r * 1.7) continue;
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        ctx.fillStyle =
          focus.size && !focus.has(i) && !lit.has(i) ? "rgba(191, 219, 254, 0.25)" : "rgba(219, 234, 254, 0.85)";
        ctx.fillText(label, x, y - r + Math.max(6, r * 0.06));
      }
    }

    return () => {
      killed = true;
      instance?.kill();
      sigma.current = null;
    };
    // byUri, flyTo and select follow `concepts`: the graph is built once per layout.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [concepts]);

  useEffect(() => {
    view.current.selected = selected;
    view.current.showLinks = showLinks;
    refocusRef.current();
  }, [selected, showLinks]);

  // The browser's back and forward buttons.
  useEffect(() => {
    const back = () => {
      const uri = new URL(window.location.href).searchParams.get("c");
      select(uri ? (byUri.get(uri) ?? -1) : -1, "none");
    };
    window.addEventListener("popstate", back);
    return () => window.removeEventListener("popstate", back);
  }, [byUri, select]);

  // "/" searches, Esc closes.
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement;
      if (e.key === "/" && !typing) {
        e.preventDefault();
        searchBox.current?.focus();
      }
      if (e.key === "Escape" && !typing && selected >= 0) select(-1);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [select, selected]);

  // The open concept's description, names and ESCO's other links (until they come, the panel says it's reading).
  useEffect(() => {
    if (!concepts || selected < 0 || concepts[selected].source === "cluster") return;
    const uri = concepts[selected].uri;
    const abort = new AbortController();
    fetch(`/api/ontology/concept?uri=${encodeURIComponent(uri)}`, { signal: abort.signal })
      .then(async (r) =>
        r.ok ? setDetails({ uri, state: "ok", ...(await r.json()) }) : setDetails({ uri, state: "error" }),
      )
      .catch(() => !abort.signal.aborted && setDetails({ uri, state: "error" }));
    return () => abort.abort();
  }, [concepts, selected]);

  const matches = useMemo(() => {
    const q = fold(query.trim());
    if (!concepts || q.length < 2) return [];
    const found: number[] = [];
    folded.forEach((label, i) => {
      if (label.includes(q)) found.push(i);
    });
    const rank = (i: number) => (folded[i] === q ? 0 : folded[i].startsWith(q) ? 1 : 2);
    return found
      .sort(
        (a, b) =>
          rank(a) - rank(b) || concepts[b].descendants - concepts[a].descendants || folded[a].length - folded[b].length,
      )
      .slice(0, 10);
  }, [concepts, folded, query]);

  const pick = (i: number) => {
    setQuery("");
    setActive(0);
    searchBox.current?.blur();
    select(i);
  };

  const zoom = (how: "in" | "out" | "fit") => {
    const camera = sigma.current?.getCamera();
    if (!camera) return;
    if (how === "fit") camera.animatedReset({ duration: 500 });
    else if (how === "in") camera.animatedZoom({ duration: 300 });
    else camera.animatedUnzoom({ duration: 300 });
  };

  const tops = useMemo(
    () =>
      (concepts ?? [])
        .map((c, i) => [c, i] as const)
        .filter(([c]) => c.parent < 0)
        .sort(([a], [b]) => b.descendants - a.descendants),
    [concepts],
  );
  const counts = useMemo(
    () =>
      concepts && {
        concepts: concepts.filter((c) => c.source !== "cluster").length,
        links: concepts.reduce((n, c) => n + c.parents.length, 0),
        model: concepts.filter((c) => c.source === "model").length,
      },
    [concepts],
  );

  const c = concepts && selected >= 0 ? concepts[selected] : null;

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_24rem]">
      <div
        className="relative overflow-hidden rounded-2xl"
        style={{ ...glass(0.02), height: "calc(100dvh - 9.5rem)", minHeight: 480 }}
      >
        <canvas aria-hidden className="pointer-events-none absolute inset-0 h-full w-full" ref={rings} />
        <div aria-label="The ontology as a graph" className="absolute inset-0" ref={stage} role="img" />

        {/* Search */}
        <div className="absolute left-3 right-3 top-3 sm:right-auto sm:w-80">
          <label className="sr-only" htmlFor="ontology-search">
            Find a concept
          </label>
          <input
            aria-activedescendant={matches.length ? `match-${active}` : undefined}
            aria-autocomplete="list"
            aria-controls="ontology-matches"
            aria-expanded={matches.length > 0}
            autoComplete="off"
            className="w-full rounded-xl border border-white/10 bg-[#070b14]/90 px-3.5 py-2.5 text-sm text-blue-50 placeholder:text-blue-200/40 backdrop-blur focus:border-sky-300/40 focus:outline-none"
            disabled={!concepts}
            id="ontology-search"
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setActive((a) => Math.min(a + 1, matches.length - 1));
              }
              if (e.key === "ArrowUp") {
                e.preventDefault();
                setActive((a) => Math.max(a - 1, 0));
              }
              if (e.key === "Enter" && matches[active] !== undefined) pick(matches[active]);
              if (e.key === "Escape") {
                setQuery("");
                e.currentTarget.blur();
              }
            }}
            placeholder={concepts ? "Find a skill, a tool, an occupation…  ( / )" : "Loading the ontology…"}
            ref={searchBox}
            role="combobox"
            type="search"
            value={query}
          />
          {query.trim().length >= 2 && concepts && (
            <ul
              className="mt-1.5 overflow-hidden rounded-xl border border-white/10 bg-[#070b14]/95 py-1 text-sm backdrop-blur"
              id="ontology-matches"
              role="listbox"
            >
              {matches.length === 0 && <li className="px-3.5 py-2 text-[var(--muted)]">Nothing by that name.</li>}
              {matches.map((i, n) => (
                <li
                  aria-selected={n === active}
                  className={`flex cursor-pointer items-center gap-2.5 px-3.5 py-2 ${n === active ? "bg-white/10" : ""}`}
                  id={`match-${n}`}
                  key={i}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    pick(i);
                  }}
                  onMouseEnter={() => setActive(n)}
                  role="option"
                >
                  <Dot source={concepts[i].source} />
                  <span className="min-w-0 flex-1 truncate text-blue-50">{concepts[i].label}</span>
                  <span className="shrink-0 text-xs text-[var(--muted)]">
                    {KIND_WORD[concepts[i].kind] ?? concepts[i].kind}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Legend and links */}
        <div className="absolute bottom-3 left-3 flex flex-col gap-1.5 rounded-xl border border-white/10 bg-[#070b14]/85 px-3.5 py-2.5 text-xs text-blue-100/80 backdrop-blur">
          {(["esco", "vocabulary", "model"] as const).map((s) => (
            <span className="flex items-center gap-2" key={s}>
              <Dot source={s} />
              {SOURCE_WORD[s]}
            </span>
          ))}
          <label className="mt-1 flex cursor-pointer items-center gap-2 border-t border-white/10 pt-2">
            <input
              checked={showLinks}
              className="accent-sky-400"
              onChange={(e) => setShowLinks(e.target.checked)}
              type="checkbox"
            />
            Show every link
          </label>
        </div>

        {/* Zoom */}
        <div className="absolute bottom-3 right-3 flex flex-col overflow-hidden rounded-xl border border-white/10 bg-[#070b14]/85 text-blue-50 backdrop-blur">
          <ZoomButton label="Zoom in" onClick={() => zoom("in")}>
            +
          </ZoomButton>
          <ZoomButton label="Zoom out" onClick={() => zoom("out")}>
            −
          </ZoomButton>
          <ZoomButton label="See everything" onClick={() => zoom("fit")}>
            ⤢
          </ZoomButton>
        </div>

        {!concepts && (
          <div className="absolute inset-0 grid place-items-center text-sm text-[var(--muted)]">
            {failed ?? "Laying out the ontology…"}
          </div>
        )}
      </div>

      <aside className="rounded-2xl p-5 lg:overflow-y-auto" style={{ ...glass(), maxHeight: "calc(100dvh - 9.5rem)" }}>
        {!c ? (
          <Overview counts={counts} onPick={(i) => select(i)} tops={tops} />
        ) : (
          <div className="space-y-5">
            <nav aria-label="Where it sits" className="flex flex-wrap items-center gap-1 text-xs text-[var(--muted)]">
              {path(concepts!, selected)
                .slice(0, -1)
                .map((i) => (
                  <span className="flex items-center gap-1" key={i}>
                    <button
                      className="cursor-pointer rounded px-1 py-0.5 text-left hover:bg-white/10 hover:text-blue-50"
                      onClick={() => select(i)}
                      type="button"
                    >
                      {concepts![i].label}
                    </button>
                    <span aria-hidden>›</span>
                  </span>
                ))}
            </nav>
            <div>
              <h2 className="text-xl font-medium leading-snug text-blue-50">{c.label}</h2>
              <p className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--muted)]">
                <span className="flex items-center gap-1.5">
                  <Dot source={c.source} />
                  {SOURCE_WORD[c.source]}
                </span>
                <span>{KIND_WORD[c.kind] ?? c.kind}</span>
                {c.children.length > 0 && <span>{c.children.length.toLocaleString("en")} directly under it</span>}
              </p>
              <div className="mt-3 flex gap-2">
                {c.parent >= 0 && <SmallButton onClick={() => select(c.parent)}>↑ Up a level</SmallButton>}
                <SmallButton onClick={() => select(-1)}>Close (Esc)</SmallButton>
              </div>
            </div>

            {c.source === "cluster" ? (
              <p className="text-sm text-blue-100/80">{CLUSTER_NOTE[c.uri]}</p>
            ) : details?.uri === c.uri && details.state === "ok" ? (
              <>
                {details.description && (
                  <p className="text-sm leading-relaxed text-blue-100/85">{details.description}</p>
                )}
                <Names labels={details.labels} title={c.label} />
              </>
            ) : details?.uri === c.uri && details.state === "error" ? (
              <p className="text-sm text-[var(--muted)]">Its description can&rsquo;t be read right now.</p>
            ) : (
              <p className="text-sm text-[var(--muted)]">Reading…</p>
            )}

            {c.parents.length > 0 && (
              <Section title="Is a kind of">
                {c.parents.map((p) => (
                  <Item
                    concept={concepts![p.i]}
                    key={p.i}
                    note={EDGE_WORD[EDGE_SOURCES[p.source]]}
                    model={p.source >= 2}
                    onPick={() => select(p.i)}
                  />
                ))}
              </Section>
            )}
            {c.children.length > 0 && (
              <Section title={`Under it · ${c.children.length.toLocaleString("en")}`}>
                {[...c.children]
                  .sort(
                    (a, b) =>
                      concepts![b].descendants - concepts![a].descendants ||
                      concepts![a].label.localeCompare(concepts![b].label),
                  )
                  .slice(0, expanded ? undefined : SHOWN)
                  .map((i) => {
                    const link = concepts![i].parents.find((p) => p.i === selected);
                    return (
                      <Item
                        concept={concepts![i]}
                        key={i}
                        model={(link?.source ?? 0) >= 2}
                        onPick={() => select(i)}
                        note={concepts![i].descendants ? `${concepts![i].descendants}` : undefined}
                      />
                    );
                  })}
                {c.children.length > SHOWN && !expanded && (
                  <li>
                    <SmallButton onClick={() => setExpanded(true)}>
                      Show all {c.children.length.toLocaleString("en")}
                    </SmallButton>
                  </li>
                )}
              </Section>
            )}
            {c.source === "cluster" && c.children.length === 0 && (
              <Section title="In it">
                {concepts!
                  .map((x, i) => [x, i] as const)
                  .filter(([x]) => x.parent === selected)
                  .slice(0, expanded ? undefined : SHOWN)
                  .map(([x, i]) => (
                    <Item concept={x} key={i} onPick={() => select(i)} />
                  ))}
                {c.descendants > SHOWN && !expanded && (
                  <li>
                    <SmallButton onClick={() => setExpanded(true)}>
                      Show all {c.descendants.toLocaleString("en")}
                    </SmallButton>
                  </li>
                )}
              </Section>
            )}
            {details?.uri === c.uri && details.state === "ok" && (
              <Relations byUri={byUri} concepts={concepts!} details={details} onPick={select} />
            )}
          </div>
        )}
      </aside>
    </div>
  );
}

/** Sigma's hover label, on the page's dark glass instead of a white box. */
function drawHover(
  ctx: CanvasRenderingContext2D,
  data: { x: number; y: number; size: number; label?: string | null },
  settings: { labelSize: number; labelFont: string; labelWeight: string },
) {
  const label = data.label ?? "";
  ctx.beginPath();
  ctx.arc(data.x, data.y, data.size + 2.5, 0, Math.PI * 2);
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = "#e6edf7";
  ctx.stroke();
  if (!label) return;
  ctx.font = `${settings.labelWeight} ${settings.labelSize}px ${settings.labelFont}`;
  const w = ctx.measureText(label).width;
  const x = data.x + data.size + 8,
    y = data.y;
  ctx.beginPath();
  ctx.roundRect(x - 7, y - settings.labelSize / 2 - 6, w + 14, settings.labelSize + 12, 7);
  ctx.fillStyle = "rgba(7, 11, 20, 0.94)";
  ctx.fill();
  ctx.strokeStyle = "rgba(147, 197, 253, 0.3)";
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.fillStyle = "#e6edf7";
  ctx.textBaseline = "middle";
  ctx.fillText(label, x, y + 1);
}

function Dot({ source }: { source: Source }) {
  return <span aria-hidden className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: COLOUR[source] }} />;
}

function ZoomButton({ label, onClick, children }: { label: string; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      aria-label={label}
      className="grid h-10 w-10 cursor-pointer place-items-center text-lg hover:bg-white/10 [&+&]:border-t [&+&]:border-white/10"
      onClick={onClick}
      title={label}
      type="button"
    >
      {children}
    </button>
  );
}

function SmallButton({ onClick, children }: { onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      className="cursor-pointer rounded-md border border-white/10 px-2.5 py-1 text-xs text-blue-100 hover:bg-white/10"
      onClick={onClick}
      type="button"
    >
      {children}
    </button>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section>
      <h3 className="mb-1.5 text-xs font-medium uppercase tracking-[0.14em] text-cyan-300/70">{title}</h3>
      <ul className="-mx-2 space-y-0.5">{children}</ul>
    </section>
  );
}

function Item({
  concept,
  note,
  model = false,
  onPick,
}: {
  concept: Concept;
  note?: string;
  model?: boolean;
  onPick: () => void;
}) {
  return (
    <li>
      <button
        className="flex w-full cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-left text-sm hover:bg-white/[0.07]"
        onClick={onPick}
        type="button"
      >
        <Dot source={concept.source} />
        <span className="min-w-0 flex-1 truncate text-blue-50">{concept.label}</span>
        {note && (
          <span className={`shrink-0 text-xs ${model ? "text-orange-300/90" : "text-[var(--muted)]"}`}>{note}</span>
        )}
      </button>
    </li>
  );
}

function Names({ labels, title }: { labels: ConceptDetails["labels"]; title: string }) {
  const other = labels.filter((l) => l.label !== title);
  if (!other.length) return null;
  const french = other.filter((l) => l.language === "fr" && l.label_type === "preferred").map((l) => l.label);
  const also = other.filter((l) => l.label_type !== "preferred").map((l) => l.label);
  return (
    <dl className="space-y-1.5 text-sm">
      {french.length > 0 && (
        <div>
          <dt className="inline text-[var(--muted)]">In French: </dt>
          <dd className="inline text-blue-100/85">{french.join(", ")}</dd>
        </div>
      )}
      {also.length > 0 && (
        <div>
          <dt className="inline text-[var(--muted)]">Also called: </dt>
          <dd className="inline text-blue-100/85">
            {also.slice(0, 14).join(", ")}
            {also.length > 14 ? ` and ${also.length - 14} more` : ""}
          </dd>
        </div>
      )}
    </dl>
  );
}

function Relations({
  details,
  concepts,
  byUri,
  onPick,
}: {
  details: ConceptDetails;
  concepts: Concept[];
  byUri: Map<string, number>;
  onPick: (i: number) => void;
}) {
  const groups = new Map<string, ConceptDetails["relations"]>();
  for (const r of details.relations) {
    const key = `${r.predicate} ${r.dir}`;
    groups.set(key, [...(groups.get(key) ?? []), r]);
  }
  return (
    <>
      {[...groups].map(([key, rows]) => (
        <Section key={key} title={`${RELATION_WORD[key] ?? key} · ${rows[0].total.toLocaleString("en")}`}>
          {rows.map((r) => {
            const i = byUri.get(r.uri);
            return i === undefined ? (
              <li className="px-2 py-1.5 text-sm text-[var(--muted)]" key={r.uri}>
                {r.label ?? r.uri}
              </li>
            ) : (
              <Item concept={concepts[i]} key={r.uri} onPick={() => onPick(i)} />
            );
          })}
          {rows[0].total > rows.length && (
            <li className="px-2 py-1 text-xs text-[var(--muted)]">and {rows[0].total - rows.length} more</li>
          )}
        </Section>
      ))}
    </>
  );
}

function Overview({
  counts,
  tops,
  onPick,
}: {
  counts: { concepts: number; links: number; model: number } | null;
  tops: (readonly [Concept, number])[];
  onPick: (i: number) => void;
}) {
  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-xl font-medium text-blue-50">The ontology</h2>
        {counts && (
          <p className="mt-1 text-sm text-[var(--muted)]">
            {counts.concepts.toLocaleString("en")} concepts · {counts.links.toLocaleString("en")} links · {counts.model}{" "}
            added by the model
          </p>
        )}
      </div>
      <ul className="space-y-1.5 text-sm text-blue-100/80">
        <li>Each circle holds what is a kind of the concept at its heart. Zoom into one to go down a level.</li>
        <li>
          Scroll or pinch to zoom, drag to move. Click a concept to open it: what it&rsquo;s a kind of and what&rsquo;s
          under it light up.
        </li>
        <li>
          Press <kbd className="rounded border border-white/20 px-1 text-xs">/</kbd> to search,{" "}
          <kbd className="rounded border border-white/20 px-1 text-xs">Esc</kbd> to close. The back button goes back.
        </li>
      </ul>
      {tops.length > 0 && (
        <Section title="Start from the top">
          {tops.map(([c, i]) => (
            <Item concept={c} key={i} note={c.descendants.toLocaleString("en")} onPick={() => onPick(i)} />
          ))}
        </Section>
      )}
    </div>
  );
}
