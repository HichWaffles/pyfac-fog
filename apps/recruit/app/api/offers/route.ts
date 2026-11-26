import { requireRecruiter } from "@/lib/auth";
import { seeOther } from "@/lib/redirect";
import { send, Unavailable } from "@/lib/retrieval";

// POST /api/offers — a job posting or a PFE book (PDF or Word), or a posting pasted as text, sent to be read into
// offers. A plain form post: the page comes back with how it went (?sent, or ?error=…).
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_BYTES = 50 * 1024 * 1024; // as the retrieval service's OFFER_MAX_BYTES
const back = (query: string) => seeOther(`/offers?${query}`);

export async function POST(request: Request) {
  const who = await requireRecruiter();
  let form: FormData;
  try {
    form = await request.formData();
  } catch {
    return back("error=unreadable");
  }
  const file = form.get("file");
  const text = String(form.get("text") ?? "").trim();
  const body = new FormData();
  if (file instanceof File && file.size > 0) {
    if (file.size > MAX_BYTES) return back("error=too_large");
    body.append("file", file, file.name.slice(-200));
  } else if (text) {
    if (text.length > 40_000) return back("error=too_long");
    body.append("text", text);
    body.append(
      "name",
      String(form.get("name") ?? "")
        .trim()
        .slice(0, 200) || "Pasted posting",
    );
  } else {
    return back("error=empty");
  }
  try {
    const res = await send("/internal/recruit/offers", who.email, { method: "POST", body });
    if (res.ok) return back("sent=1");
    return back(
      `error=${res.status === 400 ? "type" : res.status === 413 ? "too_large" : res.status === 429 ? "limit" : "unavailable"}`,
    );
  } catch (err) {
    if (err instanceof Unavailable) return back("error=unavailable");
    throw err;
  }
}
