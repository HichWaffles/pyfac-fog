import Link from "next/link";
import { notFound } from "next/navigation";
import DeleteStudentForm from "@/components/DeleteStudentForm";
import ProfileForm from "@/components/ProfileForm";
import ReextractButton from "@/components/ReextractButton";
import ResumeTools from "@/components/ResumeTools";
import Shell from "@/components/Shell";
import { Empty, Panel } from "@/components/ui";
import { isOwner, requireAdmin } from "@/lib/auth";
import { getStudent, type Student } from "@/lib/content";
import { previewsEnabled } from "@/lib/files";

export const dynamic = "force-dynamic";

const STATUS: Record<string, string> = {
  processing: "In review",
  ready: "Ready for sponsor matching",
  failed: "Refused",
};
const PREFILL: Record<string, string> = {
  firstName: "First name",
  lastName: "Last name",
  email: "Email",
  phone: "Phone",
  linkedinUrl: "LinkedIn",
  githubUrl: "GitHub",
  academicStatus: "Academic status",
  institution: "Institution",
  establishment: "School (matched)",
};

const when = (ts: string | null | undefined) =>
  ts
    ? new Date(ts).toLocaleString("en-GB", { timeZone: "Africa/Tunis", dateStyle: "medium", timeStyle: "short" })
    : "—";

/** The name on their profile, as the dashboard and sponsors show it; null when it has none. */
const profileName = (p: Student["profile"] | undefined) =>
  [p?.first_name, p?.last_name].filter(Boolean).join(" ").trim() || null;

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-1 py-2 sm:grid-cols-[12rem_1fr]">
      <dt className="text-sm text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 break-words text-sm text-blue-50">{children}</dd>
    </div>
  );
}

export default async function StudentPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ deleted?: string }>;
}) {
  const email = await requireAdmin();
  const [{ id: raw }, { deleted }] = await Promise.all([params, searchParams]);
  const id = decodeURIComponent(raw);
  let student: Student | null = null;
  let error: string | null = null;
  try {
    student = await getStudent(id);
  } catch (e) {
    error = (e as Error).message;
  }
  if (!student && !error) notFound();
  const r = student?.resume;

  return (
    <Shell current="/students" email={email}>
      <p className="mb-2 text-sm">
        <Link className="text-blue-200/70 hover:text-white" href="/students">
          ← Students
        </Link>
      </p>
      <h1 className="mb-6 break-words text-3xl font-light text-blue-50">
        {profileName(student?.profile) ?? student?.account?.email ?? r?.email ?? id}
        {profileName(student?.profile) && (student?.account?.email ?? r?.email) && (
          <span className="mt-1 block text-base text-[var(--muted)]">{student?.account?.email ?? r?.email}</span>
        )}
      </h1>
      {deleted && (
        <p className="mb-4 text-sm text-emerald-200">
          The resume was deleted, and resume_extractor was asked to erase it.
        </p>
      )}
      {error || !student ? (
        <Panel title="Not available" meta={error}>
          <Empty>The site&rsquo;s database can&rsquo;t be reached right now.</Empty>
        </Panel>
      ) : (
        <div className="space-y-6">
          <Panel title="Account" meta={id}>
            {student.account ? (
              <dl className="divide-y divide-white/5">
                <Row label="Google email">{student.account.email}</Row>
                <Row label="Google name">{student.account.name ?? "—"}</Row>
                <Row label="First sign-in">{when(student.account.created_at)}</Row>
                <Row label="Last sign-in">{when(student.account.last_sign_in_at)}</Row>
                <Row label="Uploads">
                  {student.uploads.total} in all, {student.uploads.last_day} in the last 24 h
                </Row>
              </dl>
            ) : (
              <Empty>
                No account: these rows are from an old sign-in id (before ids were tied to the Google account).
              </Empty>
            )}
          </Panel>

          <Panel
            title="Resume"
            meta={
              r?.job_id ? (
                <span className="flex flex-wrap items-center gap-3">
                  <span>job {r.job_id}</span>
                  {isOwner(email) && <ReextractButton filename={r.filename} id={id} jobId={r.job_id} />}
                </span>
              ) : undefined
            }
          >
            {!r?.job_id ? (
              <Empty>
                {student.profile?.resume_skipped_at
                  ? `No resume: skipped on ${when(student.profile.resume_skipped_at)}, profile filled in by hand.`
                  : "No resume."}
              </Empty>
            ) : (
              <>
                <dl className="divide-y divide-white/5">
                  <Row label="File">
                    {r.filename} {r.size_bytes ? `· ${Math.max(1, Math.round(r.size_bytes / 1024))} KB` : ""}
                  </Row>
                  <Row label="Status">
                    {STATUS[r.status ?? ""] ?? r.status}
                    {r.error_code ? ` (${r.error_code})` : ""}
                  </Row>
                  <Row label="Last report">{when(r.status_at)}</Row>
                  {r.kept && (
                    <Row label="Still in use">
                      {r.kept.filename}, until this one is reviewed (job {r.kept.jobId})
                    </Row>
                  )}
                  {r.replacement_failure && (
                    <Row label="Last refused file">
                      {r.replacement_failure.filename} ({r.replacement_failure.errorCode ?? "no reason"})
                    </Row>
                  )}
                  <Row label="Uploaded as">{r.email ?? "—"}</Row>
                  {r.extracted &&
                    Object.entries(r.extracted)
                      .filter(([, v]) => v)
                      .map(([k, v]) => (
                        <Row key={k} label={`From the resume: ${PREFILL[k] ?? k}`}>
                          {v}
                        </Row>
                      ))}
                </dl>
                <div className="mt-4 border-t border-white/5 pt-4">
                  <ResumeTools
                    canPreview={previewsEnabled()}
                    id={id}
                    isPdf={!r.filename?.toLowerCase().endsWith(".docx")}
                  />
                </div>
              </>
            )}
          </Panel>

          <Panel
            title="Profile"
            meta={
              !student.profile
                ? "none yet: filled when the resume is reviewed"
                : student.profile.confirmed_at
                  ? "confirmed by the student · what sponsors see with the resume"
                  : "filled from the resume · not confirmed by the student yet"
            }
          >
            <ProfileForm id={id} profile={student.profile} />
          </Panel>

          <Panel title="Deletion request" meta="only when the student asked, from their sign-in address">
            <DeleteStudentForm hasResume={Boolean(r?.job_id)} id={id} />
          </Panel>
        </div>
      )}
    </Shell>
  );
}
