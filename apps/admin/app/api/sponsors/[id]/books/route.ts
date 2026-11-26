import { requireAdmin } from "@/lib/auth";
import { MAX_BOOK_BYTES, uploadBook } from "@/lib/books";
import { CURRENT_EDITION, getSponsor } from "@/lib/content";
import { audit, saveRecruitSponsor } from "@/lib/recruit";
import { sponsorPath } from "@/lib/paths";

// POST /api/sponsors/<id>/books — a PFE book (PDF or Word, up to 50 MB) or a pasted posting, uploaded by an admin for
// one of this year's sponsors and sent to be read into offers. A plain form post (a server action caps its body at
// 2 MB): the sponsor's page comes back with how it went (?book=sent or ?book=<error>#books). Public unless unticked.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const me = await requireAdmin();
  const id = Number((await params).id);
  if (!Number.isInteger(id) || id <= 0) return new Response("Not found", { status: 404 });
  // A form on this app only (the session cookie is SameSite=Lax already; this also refuses other sites' scripts).
  const origin = request.headers.get("origin");
  if (origin && new URL(origin).host !== request.headers.get("host")) return new Response("Forbidden", { status: 403 });
  const back = (outcome: string) =>
    new Response(null, { status: 303, headers: { Location: `${sponsorPath(id)}?book=${outcome}#books` } });

  const sponsor = await getSponsor(id).catch(() => null);
  if (!sponsor) return back("unavailable");
  if (sponsor.edition !== CURRENT_EDITION && !sponsor.is_current) return back("not_this_year");
  let form: FormData;
  try {
    form = await request.formData();
  } catch {
    return back("unreadable");
  }
  const file = form.get("file");
  const text = String(form.get("text") ?? "").trim();
  const body = new FormData();
  if (file instanceof File && file.size > 0) {
    if (file.size > MAX_BOOK_BYTES) return back("too_large");
    body.append("file", file, file.name.slice(-200));
  } else if (text) {
    if (text.length > 40_000) return back("too_long");
    body.append("text", text);
    body.append(
      "name",
      String(form.get("name") ?? "")
        .trim()
        .slice(0, 200) || "Pasted posting",
    );
  } else {
    return back("empty");
  }
  const isPublic = form.get("public") === "on";
  body.append("public", isPublic ? "true" : "false");
  try {
    // Its recruiting record (name, tier) exists before its first book, which belongs to it.
    await saveRecruitSponsor(id, sponsor.name, sponsor.tier, null, me);
  } catch {
    return back("unavailable");
  }
  const outcome = await uploadBook(id, me, body);
  if (outcome === "sent")
    await audit(me, "book.upload", String(id), {
      name: file instanceof File && file.size > 0 ? file.name : "pasted",
      public: isPublic,
    });
  return back(outcome);
}
