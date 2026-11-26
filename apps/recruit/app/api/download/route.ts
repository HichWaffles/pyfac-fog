import { requireRecruiter } from "@/lib/auth";
import { call, Unavailable } from "@/lib/retrieval";

// GET /api/download — every CV this recruiter sees, as one zip with a students.csv, streamed from the retrieval
// service as it is made (never held here). Limited to a few an hour per recruiter there.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const problem = (message: string, status: number) =>
  new Response(message, {
    status,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
  });

export async function GET(request: Request) {
  const who = await requireRecruiter();
  let res: Response | null;
  try {
    // No timeout on the body: a large zip takes a while. The browser leaving cancels it.
    res = await call("/internal/recruit/download", who.email, { signal: request.signal });
  } catch (err) {
    if (err instanceof Unavailable)
      return problem("The download isn't available right now. Try again in a minute.", 503);
    throw err;
  }
  if (!res) return problem("There are no CVs to download yet.", 404);
  if (res.status === 429)
    return problem("You have downloaded every CV several times in the last hour. Try again later.", 429);
  return new Response(res.body, {
    headers: {
      "Content-Type": "application/zip",
      "Content-Disposition": res.headers.get("content-disposition") ?? 'attachment; filename="PYFAC 12 CVs.zip"',
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
