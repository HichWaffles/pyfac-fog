/** 45 → "45 s", 300 → "5 min", 7200 → "2 h", 259200 → "3 d". */
export function duration(seconds: number | null | undefined): string {
  if (seconds == null) return "—";
  if (seconds < 90) return `${Math.round(seconds)} s`;
  if (seconds < 90 * 60) return `${Math.round(seconds / 60)} min`;
  if (seconds < 48 * 3600) return `${Math.round(seconds / 3600)} h`;
  return `${Math.round(seconds / 86400)} d`;
}

/** Task and check names as people read them: "embed" → "Embeddings", "link_skills" → "Link skills". */
export function label(name: string): string {
  const known: Record<string, string> = {
    llm: "LLM",
    clamav: "ClamAV",
    embed: "Embeddings",
    embeddings: "Embeddings",
    ollama: "Ollama",
    database: "Database",
    ontology: "Ontology index",
    extract: "Extraction",
    summarize: "Summaries",
  };
  return known[name] ?? (name.charAt(0).toUpperCase() + name.slice(1)).replaceAll("_", " ");
}
