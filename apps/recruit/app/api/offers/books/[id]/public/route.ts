import { requireRecruiter } from "@/lib/auth";
import { seeOther } from "@/lib/redirect";
import { send } from "@/lib/retrieval";

// POST /api/offers/books/<id>/public — whether students see a document on the PYFAC site's dashboard (public=1) or
// not (public=0). A recruiter's uploads start private; an admin's public (migration 0030).
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const who = await requireRecruiter();
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/i.test(id)) return new Response("Not found", { status: 404 });
  let isPublic: boolean;
  try {
    isPublic = (await request.formData()).get("public") === "1";
  } catch {
    return seeOther("/offers?error=visibility");
  }
  const res = await send(`/internal/recruit/offers/books/${id}/public`, who.email, {
    method: "PUT",
    json: { public: isPublic },
  });
  return seeOther(`/offers${res.ok ? `?made=${isPublic ? "public" : "private"}` : "?error=visibility"}`);
}
