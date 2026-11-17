import { requireAdmin } from "@/lib/auth";
import { getConcept } from "@/lib/ontology";

// GET /api/ontology/concept?uri=… — one concept's description, names and ESCO's other links. Admins only.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  await requireAdmin();
  const uri = new URL(request.url).searchParams.get("uri");
  if (!uri) return Response.json({ error: "No concept." }, { status: 400 });
  try {
    const concept = await getConcept(uri);
    if (!concept) return Response.json({ error: "No such concept." }, { status: 404 });
    return Response.json(concept, { headers: { "Cache-Control": "private, max-age=120" } });
  } catch {
    return Response.json({ error: "The ontology can't be read right now." }, { status: 503 });
  }
}
