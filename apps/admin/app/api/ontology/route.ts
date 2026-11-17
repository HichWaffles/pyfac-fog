import { requireAdmin } from "@/lib/auth";
import { getOntology } from "@/lib/ontology";

// GET /api/ontology — the whole ontology as a graph, for the Ontology page. Admins only.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  await requireAdmin();
  try {
    return Response.json(await getOntology(), { headers: { "Cache-Control": "private, max-age=120" } });
  } catch {
    return Response.json({ error: "The ontology can't be read right now." }, { status: 503 });
  }
}
