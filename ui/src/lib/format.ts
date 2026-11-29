// Formatting shared by every page.

/** A Postgres or ISO timestamp ("2026-11-07 12:19:43.390743+00:00") as epoch ms, or null. */
export function ts(s?: string | null): number | null {
  if (!s) return null;
  const t = Date.parse(
    String(s)
      .replace(" ", "T")
      .replace(/(\.\d{3})\d+/, "$1"),
  );
  return Number.isNaN(t) ? null : t;
}

/** Milliseconds, short. */
export function dur(ms?: number | null): string {
  if (ms == null || Number.isNaN(ms)) return "-";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`;
}

/** Seconds, rounder (status pages). */
export function secs(s?: number | null): string {
  if (s == null) return "";
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} h`;
}

export const ago = (s?: number | null) => (s == null ? "-" : secs(s));

export function clock(t?: number | null): string {
  return t ? new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "-";
}

export const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export interface Model {
  model?: string;
  name?: string;
  quantization?: string;
  parameters?: string;
  digest?: string;
}
export interface Hardware {
  gpu?: { vendor?: string; name?: string; vram_mb?: number } | null;
  cpu_cores?: number;
  ram_mb?: number;
  os?: string;
}

/** "qwen3:4b-thinking-2507-q4_K_M" already says Q4_K_M: the quantisation is added only when the tag doesn't. */
export function modelText(m?: Model | string | null): string {
  if (!m) return "";
  if (typeof m === "string") return m;
  const name = m.model || m.name || "";
  return m.quantization && !name.toLowerCase().includes(m.quantization.toLowerCase())
    ? `${name} ${m.quantization}`
    : name;
}

export function machine(h?: Hardware | null, withRam = false): string {
  if (!h) return "";
  const gpu =
    h.gpu && h.gpu.vram_mb
      ? `${h.gpu.name || "GPU"} ${Math.round(h.gpu.vram_mb / 1024)} GB`
      : h.gpu && h.gpu.vendor === "apple"
        ? "Apple GPU"
        : h.cpu_cores
          ? "no GPU"
          : "";
  return [gpu, h.cpu_cores && `${h.cpu_cores} cores`, withRam && h.ram_mb && `${Math.round(h.ram_mb / 1024)} GB RAM`]
    .filter(Boolean)
    .join(" · ");
}

const STEP: Record<string, string> = {
  ingest: "read file",
  segment: "split",
  one_shot: "read",
  merge: "merge",
  cleanup: "clean",
  review: "review",
  place: "place skills",
  link_skills: "link skills",
  link_embed: "skill vectors",
};
/** A task type as a short step name (the projector's chips). */
export const stepLabel = (t: string) =>
  STEP[t] ||
  (t.startsWith("extract.")
    ? t.slice(8).replace(/_/g, " ")
    : t.startsWith("summarize.")
      ? "summary"
      : t.startsWith("embed.")
        ? "vectors"
        : t);

const TASK: Record<string, string> = {
  ingest: "reading a CV file",
  segment: "splitting a CV into sections",
  one_shot: "reading a CV in one pass",
  merge: "merging a profile",
  cleanup: "cleaning a profile",
  review: "checking a profile against its CV",
  place: "placing skills under jobs",
  link_skills: "linking skills to ESCO",
  link_embed: "making vectors for skill links",
};
/** A task type as a sentence (the laptop's status page). */
export const taskLabel = (t: string) =>
  TASK[t] ||
  (t.startsWith("extract.")
    ? "extracting " + t.slice(8).replace(/_/g, " ")
    : t.startsWith("summarize.")
      ? "writing a summary"
      : t.startsWith("embed")
        ? "making search vectors"
        : t);

/** A worker that only makes vectors (the rest read CVs). */
export const embedOnly = (types?: string[]) => (types || []).every((t) => t === "link_embed" || t.startsWith("embed"));

/** A release (the commit an image was built from) as people read it: its first 7 characters; none = a local build. */
export function releaseText(release?: string | null): string {
  return release ? release.slice(0, 7) : "local build";
}

/** A worker version (a fingerprint of the laptop worker's code): its first 7 characters; none = a local build. */
export function versionText(version?: string | null): string {
  return version ? version.slice(0, 7) : "local build";
}
