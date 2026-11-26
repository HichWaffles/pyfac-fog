import { requireRecruiter } from "@/lib/auth";
import { seeOther } from "@/lib/redirect";
import { send } from "@/lib/retrieval";

// POST /api/offers/<id>/wants — a recruiter's corrections of what an offer asks for (comma-separated must-haves,
// nice-to-haves, topics), or `reset` to go back to what was read in the document. Back to the offer's page.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const items = (v: FormDataEntryValue | null, max: number) =>
  String(v ?? "")
    .split(/[,;\n]/)
    .map((x) => x.trim().slice(0, 80))
    .filter(Boolean)
    .slice(0, max);

export async function POST(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const who = await requireRecruiter();
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/i.test(id)) return new Response("Not found", { status: 404 });
  const form = await request.formData();
  const path = `/internal/recruit/offers/${id}/wants`;
  const res = form.get("reset")
    ? await send(path, who.email, { method: "DELETE" })
    : await send(path, who.email, {
        method: "PUT",
        json: {
          must: items(form.get("must"), 8),
          nice: items(form.get("nice"), 8),
          topics: items(form.get("topics"), 6),
        },
      });
  return seeOther(`/offers/${id}${res.ok ? "?saved=1" : "?error=save"}`);
}
