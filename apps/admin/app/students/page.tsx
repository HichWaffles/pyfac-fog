import Link from "next/link";
import ReextractAllButton from "@/components/ReextractAllButton";
import Shell from "@/components/Shell";
import { inputClass } from "@/components/fields";
import { Empty, Panel } from "@/components/ui";
import { isOwner, requireAdmin } from "@/lib/auth";
import { currentResumeJobs, listStudents, type StudentRow } from "@/lib/content";
import { outdatedJobs } from "@/lib/data";
import { duration } from "@/lib/format";

export const dynamic = "force-dynamic";

const STATUS: Record<string, string> = { processing: "In review", ready: "Ready", failed: "Refused" };

function ago(ts: string | null): string {
  if (!ts) return "—";
  return `${duration(Math.max(0, Math.round((Date.now() - new Date(ts).getTime()) / 1000)))} ago`;
}

export default async function Students({ searchParams }: { searchParams: Promise<{ q?: string; deleted?: string }> }) {
  const email = await requireAdmin();
  const { q = "", deleted } = await searchParams;
  let rows: StudentRow[] = [];
  let error: string | null = null;
  // The owner's "re-extract all" needs how many current resumes there are, and how many were read with an older
  // pipeline version (it re-checks the chosen number when used).
  let jobs: string[] | null = null;
  try {
    [rows, jobs] = await Promise.all([
      listStudents(q.slice(0, 120)),
      isOwner(email) ? currentResumeJobs() : Promise.resolve(null),
    ]);
  } catch (e) {
    error = (e as Error).message;
  }
  const outdated = jobs
    ? await outdatedJobs(jobs)
        .then((old) => old?.length ?? null)
        .catch(() => null)
    : null;

  return (
    <Shell current="/students" email={email}>
      <div className="mb-6 flex flex-wrap items-center justify-between gap-4">
        <h1 className="text-3xl font-light text-blue-50">Students</h1>
        {jobs !== null && <ReextractAllButton count={jobs.length} outdated={outdated} />}
      </div>
      {deleted && <p className="mb-4 text-sm text-emerald-200">The account and everything in it were deleted.</p>}
      <Panel
        title="Accounts, resumes and profiles"
        meta={error ?? `${rows.length}${rows.length === 200 ? "+" : ""} shown`}
      >
        <form className="mb-5 flex flex-wrap items-end gap-3" role="search">
          <label className="flex min-w-[16rem] flex-1 flex-col gap-1.5 text-sm text-[var(--muted)]">
            Email, name or id
            <input className={inputClass} defaultValue={q} name="q" type="search" />
          </label>
          <button
            className="h-10 cursor-pointer rounded-lg bg-white/10 px-4 text-sm text-blue-50 hover:bg-white/15"
            type="submit"
          >
            Search
          </button>
        </form>
        {error ? (
          <Empty>
            The site&rsquo;s database can&rsquo;t be reached from the admin app
            {error.includes("not set") ? " yet: it needs STUDENT_DATABASE_URL" : ""}.
          </Empty>
        ) : rows.length === 0 ? (
          <Empty>{q ? "Nobody matches." : "Nobody has signed in yet."}</Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[40rem] text-sm">
              <thead className="text-left text-[var(--muted)]">
                <tr>
                  <th className="py-1.5 font-normal">Student</th>
                  <th className="font-normal">Resume</th>
                  <th className="font-normal">Profile</th>
                  <th className="font-normal">Last activity</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/5">
                {rows.map((r) => (
                  <tr key={r.id}>
                    <td className="py-2.5">
                      <Link
                        className="text-blue-50 underline decoration-blue-300/30 underline-offset-4 hover:text-white"
                        href={`/students/${encodeURIComponent(r.id)}`}
                      >
                        {r.email ?? r.name ?? r.id}
                      </Link>
                      {r.name && r.email && <div className="text-xs text-[var(--muted)]">{r.name}</div>}
                      {!r.id.startsWith("google:") && (
                        <div className="text-xs text-amber-200/80">old sign-in id, no account</div>
                      )}
                    </td>
                    <td>
                      {r.resume_status ? (
                        (STATUS[r.resume_status] ?? r.resume_status)
                      ) : (
                        <span className="text-[var(--muted)]">None</span>
                      )}
                    </td>
                    <td>
                      {r.profile_state === "confirmed" ? (
                        "Confirmed"
                      ) : r.profile_state === "resume" ? (
                        <span className="text-[var(--muted)]">From resume</span>
                      ) : (
                        <span className="text-[var(--muted)]">Not yet</span>
                      )}
                    </td>
                    <td className="tabular">{ago(r.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </Shell>
  );
}
