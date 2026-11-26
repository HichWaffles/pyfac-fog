import { requireAdmin } from "@/lib/auth";
import { getStudent } from "@/lib/content";
import { fetchResumeFile, FILE_TYPES } from "@/lib/files";

// GET /api/students/<id>/resume — the student's current CV file, for the student page's preview (PDF shown in the
// page, DOCX downloaded). Admins only; the file is the one the student's resume row names, read through
// pyfac-data-api with the admin's email on record. Never cached, never embeddable by another site.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const problem = (message: string, status: number) =>
  new Response(message, {
    status,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
  });

export async function GET(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const email = await requireAdmin();
  const id = decodeURIComponent((await params).id);
  const student = await getStudent(id).catch(() => null);
  const jobId = student?.resume?.job_id;
  if (!jobId) return problem("No resume.", 404);
  const file = await fetchResumeFile(jobId, email);
  if (file.status !== "ok") {
    if (file.status === "missing") return problem("The file isn't available: not scanned yet, or no longer kept.", 404);
    if (file.status === "limited") return problem("Too many files opened in the last hour. Try again later.", 429);
    return problem("Previews aren't available right now.", 503);
  }
  const ext = FILE_TYPES[file.value.contentType];
  const download = ext === "docx" || new URL(request.url).searchParams.has("download");
  const name = `${(student?.account?.email ?? id).replace(/[^\w.@-]/g, "_")}-resume.${ext}`;
  return new Response(file.value.body, {
    headers: {
      "Content-Type": file.value.contentType,
      "Content-Disposition": `${download ? "attachment" : "inline"}; filename="${name}"`,
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "frame-ancestors 'self'",
      "X-Frame-Options": "SAMEORIGIN",
      "Referrer-Policy": "no-referrer",
    },
  });
}
