import { requireRecruiter } from "@/lib/auth";
import { seeOther } from "@/lib/redirect";
import { send } from "@/lib/retrieval";

// POST /api/offers/books/<id>/hide — removes a document and its offers from the sponsor's list (kept on record).
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(_request: Request, { params }: { params: Promise<{ id: string }> }) {
  const who = await requireRecruiter();
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/i.test(id)) return new Response("Not found", { status: 404 });
  const res = await send(`/internal/recruit/offers/books/${id}`, who.email, { method: "DELETE" });
  return seeOther(`/offers${res.ok ? "?removed=1" : "?error=remove"}`);
}
