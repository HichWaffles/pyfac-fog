import Link from "next/link";
import { reviewCertificateAction } from "@/app/certificates-actions";
import Shell from "@/components/Shell";
import { Empty, Panel, Status, type Tone } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import { listCertificates, listNotCertificates, type Certificate, type NotACertificate } from "@/lib/certificates";

export const dynamic = "force-dynamic";

const date = (ts: string | null) =>
  ts ? new Date(ts).toLocaleDateString("en-GB", { timeZone: "Africa/Tunis", day: "numeric", month: "short" }) : "";

const TONE: Record<Certificate["status"], Tone> = { proposed: "warn", approved: "ok", rejected: "idle" };
const KIND: Record<Certificate["kind"], string> = {
  exam: "exam",
  course: "course",
  language: "language test",
  licence: "licence",
};

/** Who decided: the seed, approved as proposed ("auto"), the reviewing model ("model:<name>") or an admin (final). */
function decider(c: Certificate): string {
  if (c.model === "seed" && c.reviewed_by === "seed") return "from the seed";
  if (!c.reviewed_by) return `proposed by ${c.model}, ${date(c.proposed_at)} · waiting for the reviewer`;
  const by =
    c.reviewed_by === "auto"
      ? `${c.status} as proposed`
      : c.reviewed_by.startsWith("model:")
        ? `${c.status} by ${c.reviewed_by.slice(6)}`
        : `${c.status} by ${c.reviewed_by} (final)`;
  return c.model === "seed" ? `from the seed · ${by}` : `proposed by ${c.model}, ${date(c.proposed_at)} · ${by}`;
}

function Decisions({ c }: { c: Certificate }) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <Status showWord text={c.status === "proposed" ? "waiting" : c.status} tone={TONE[c.status]} />
      {(["approved", "rejected"] as const)
        .filter((to) => to !== c.status)
        .map((to) => (
          <form action={reviewCertificateAction} key={to}>
            <input name="id" type="hidden" value={c.id} />
            <input name="status" type="hidden" value={to} />
            <button
              className={`cursor-pointer rounded-md px-2.5 py-1 text-sm ${
                to === "approved"
                  ? "border border-emerald-300/25 text-emerald-100 hover:bg-emerald-300/10"
                  : "border border-rose-300/20 text-rose-100 hover:bg-rose-300/10"
              }`}
              type="submit"
            >
              {to === "approved" ? "Approve" : "Reject"}
            </button>
          </form>
        ))}
    </div>
  );
}

function Rows({ certs }: { certs: Certificate[] }) {
  return (
    <ul className="divide-y divide-white/5">
      {certs.map((c) => (
        <li className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2 py-3" key={c.id}>
          <div className="min-w-0 flex-1">
            <p className="text-blue-50">
              {c.name}
              {c.short && <span className="text-blue-100/70"> ({c.short})</span>}{" "}
              <span className="text-[var(--muted)]">
                · {KIND[c.kind]} · {c.issuer}
              </span>
            </p>
            <p className="mt-0.5 text-sm text-blue-100/80">{c.description}</p>
            <p className="mt-0.5 text-sm text-blue-100/70">
              {c.skills.length ? <>Attests {c.skills.join(", ")}</> : "Attests no skills"}
            </p>
            {c.written.length > 0 && (
              <p className="mt-0.5 text-sm text-blue-100/70">
                <span className="text-[var(--muted)]">Students wrote</span> {c.written.map((w) => `“${w}”`).join(", ")}
              </p>
            )}
            {c.model !== "seed" && c.reason && <p className="mt-0.5 text-sm text-blue-100/55">Model: {c.reason}</p>}
            {c.review_reason && c.reviewed_by !== "seed" && c.reviewed_by !== "auto" && (
              <p className="mt-0.5 text-sm text-blue-100/55">Review: {c.review_reason}</p>
            )}
            <p className="mt-0.5 text-xs text-[var(--muted)]">{decider(c)}</p>
          </div>
          <Decisions c={c} />
        </li>
      ))}
    </ul>
  );
}

function NotCertificates({ names }: { names: NotACertificate[] }) {
  return (
    <ul className="divide-y divide-white/5">
      {names.map((n) => (
        <li className="py-2.5" key={n.written}>
          <p className="text-blue-50">
            “{n.written}”{n.issuer && <span className="text-[var(--muted)]"> · {n.issuer}</span>}
          </p>
          {n.reason && <p className="mt-0.5 text-sm text-blue-100/70">{n.reason}</p>}
        </li>
      ))}
    </ul>
  );
}

/** A long list folded under its title: open on demand. */
function Folded({ title, count, children }: { title: string; count: number; children: React.ReactNode }) {
  return (
    <details className="group">
      <summary className="cursor-pointer list-none text-sm font-semibold text-blue-100/80 hover:text-blue-50">
        <span aria-hidden className="mr-1.5 inline-block transition-transform group-open:rotate-90">
          ›
        </span>
        {title} · {count}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}

export default async function Certificates() {
  const email = await requireAdmin();
  let certs: Certificate[] = [];
  let rejectedNames: NotACertificate[] = [];
  let error: string | null = null;
  try {
    [certs, rejectedNames] = await Promise.all([listCertificates(), listNotCertificates()]);
  } catch (e) {
    error = (e as Error).message;
  }
  const waiting = certs.filter((c) => c.status === "proposed");
  const byModel = certs.filter((c) => c.status !== "proposed" && c.model !== "seed");
  const seeded = certs.filter((c) => c.status !== "proposed" && c.model === "seed");
  const counting = certs.filter((c) => c.status === "approved").length;
  return (
    <Shell current="/certificates" email={email}>
      <h1 className="mb-6 text-3xl font-light text-blue-50">Certificates</h1>
      <div className="space-y-6">
        <Panel meta={error ? undefined : `${counting} counting`} title="What these are">
          <p className="max-w-3xl text-sm text-blue-100/80">
            Every certificate students hold, once, however they wrote it: &ldquo;MS900 certificate&rdquo; and
            &ldquo;MS-900 : Fondamentaux Microsoft 365&rdquo; are both Microsoft 365 Fundamentals. A recruiter asking
            for a certificate finds every spelling of it, and the skills a certificate attests count as the
            student&rsquo;s, less than skills shown in their work (an exam more than a course; a language test none).
            The catalogue starts from a reviewed seed; a model settles every other name students write, and what it
            proposes counts at once. It runs with the skill links:{" "}
            <Link
              className="text-blue-200 underline decoration-blue-200/40 underline-offset-4 hover:text-blue-50"
              href="/skill-links"
            >
              Find new links
            </Link>
            . Reject what&rsquo;s wrong here: within a minute recruiting stops counting it, and your decision is final.
          </p>
        </Panel>
        {error ? (
          <Panel meta={error} title="Catalogue">
            <Empty>
              {error.includes("does not exist") || error.includes("permission")
                ? "The extractor hasn't set up the catalogue yet: it does on its next start."
                : "The database can't be reached right now."}
            </Empty>
          </Panel>
        ) : certs.length === 0 ? (
          <Panel meta="empty" title="Catalogue">
            <Empty>Nothing yet: the first skill-links run loads the seed and settles the names students wrote.</Empty>
          </Panel>
        ) : (
          <>
            {waiting.length > 0 && (
              <Panel meta={`${waiting.length}`} title="Waiting for the reviewer">
                <Rows certs={waiting} />
              </Panel>
            )}
            <Panel meta={`${byModel.length}`} title="Added by the model">
              {byModel.length ? (
                <Rows certs={byModel} />
              ) : (
                <Empty>None yet: every certificate so far is the seed&rsquo;s.</Empty>
              )}
            </Panel>
            <Panel meta={`${seeded.length}`} title="From the seed">
              <Folded count={seeded.length} title="Show all">
                <Rows certs={seeded} />
              </Folded>
            </Panel>
            <Panel meta={`${rejectedNames.length}`} title="Not certificates">
              {rejectedNames.length ? (
                <Folded count={rejectedNames.length} title="Show the names the model found not to be certificates">
                  <NotCertificates names={rejectedNames} />
                </Folded>
              ) : (
                <Empty>None yet.</Empty>
              )}
            </Panel>
          </>
        )}
      </div>
    </Shell>
  );
}
