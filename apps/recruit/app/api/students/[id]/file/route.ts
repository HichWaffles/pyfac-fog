import { requireRecruiter } from "@/lib/auth";
import { call, Unavailable } from "@/lib/retrieval";

// GET /api/students/<job id>/file — the student's CV, if they are among the students this recruiter sees (the
// retrieval service checks, and records the read). PDFs open in the browser; ?download=1 (and DOCX) download.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const problem = (message: string, status: number) =>
  new Response(message, {
    status,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
  });

export async function GET(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const who = await requireRecruiter();
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/i.test(id)) return problem("No such file.", 404);
  let res: Response | null;
  try {
    res = await call(`/internal/recruit/students/${id}/file`, who.email, { timeoutMs: 60_000 });
  } catch (err) {
    if (err instanceof Unavailable) return problem("CVs aren't available right now. Try again in a minute.", 503);
    throw err;
  }
  if (!res || res.status === 410) return problem("This CV isn't available.", 404);
  if (res.status === 429)
    return problem("You have opened a lot of CVs in the last hour. Try again a little later.", 429);
  const type = (res.headers.get("content-type") ?? "").split(";")[0].trim();
  const download = type !== "application/pdf" || new URL(request.url).searchParams.has("download");
  const disposition = res.headers.get("content-disposition") ?? "attachment";
  return new Response(res.body, {
    headers: {
      "Content-Type": type,
      "Content-Disposition": download ? disposition : disposition.replace(/^attachment/, "inline"),
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
    },
  });
}
