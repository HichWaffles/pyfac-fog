import { requireAdmin } from "@/lib/auth";
import { getStudent } from "@/lib/content";
import { fetchResumeProfile } from "@/lib/files";

// GET /api/students/<id>/extracted — everything resume_extractor read from the student's current CV (its structured
// profile), for the student page. Admins only, read through pyfac-data-api with the admin's email on record; loaded
// only when an admin opens it.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const NO_STORE = { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" };

export async function GET(_: Request, { params }: { params: Promise<{ id: string }> }) {
  const email = await requireAdmin();
  const id = decodeURIComponent((await params).id);
  const student = await getStudent(id).catch(() => null);
  const jobId = student?.resume?.job_id;
  if (!jobId) return Response.json({ error: "No resume." }, { status: 404, headers: NO_STORE });
  const profile = await fetchResumeProfile(jobId, email);
  if (profile.status !== "ok") {
    const [message, status] =
      profile.status === "missing"
        ? ["No extracted data: the review hasn't finished, or failed.", 404]
        : profile.status === "limited"
          ? ["Too many reads in the last hour. Try again later.", 429]
          : ["Extracted data isn't available right now.", 503];
    return Response.json({ error: message }, { status: status as number, headers: NO_STORE });
  }
  return Response.json({ job_id: jobId, profile: profile.value }, { headers: NO_STORE });
}
