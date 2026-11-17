import { requireRecruiter } from "@/lib/auth";
import { skillSuggestions, Unavailable } from "@/lib/retrieval";

// GET /api/skills?prefix=… — skills to add to a search as it is typed: the students' own, of those this recruiter sees
// (the retrieval service picks them). An empty list when it can't answer: adding a skill still works by typing it.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const who = await requireRecruiter();
  const prefix = (new URL(request.url).searchParams.get("prefix") ?? "").trim().slice(0, 60);
  let skills: string[] = [];
  if (prefix) {
    try {
      skills = await skillSuggestions(who.email, prefix);
    } catch (err) {
      if (!(err instanceof Unavailable)) throw err;
    }
  }
  return Response.json({ skills }, { headers: { "Cache-Control": "no-store" } });
}
