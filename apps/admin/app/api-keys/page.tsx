import { revokeApiKeyAction } from "@/app/actions";
import ApiKeyForm from "@/components/ApiKeyForm";
import ConfirmButton from "@/components/ConfirmButton";
import LogView from "@/components/LogView";
import Shell from "@/components/Shell";
import { Empty, Panel, Status, type Tone } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import { parseFilter, readLogOrError } from "@/lib/logs";
import { listApiKeys, type ApiKey } from "@/lib/data";

export const dynamic = "force-dynamic";

const date = (ts: string | null) =>
  ts
    ? new Date(ts).toLocaleDateString("en-GB", {
        timeZone: "Africa/Tunis",
        day: "numeric",
        month: "short",
        year: "numeric",
      })
    : "never";

function state(k: ApiKey): { tone: Tone; text: string } {
  if (k.revoked_at) return { tone: "idle", text: "revoked" };
  if (new Date(k.expires_at).getTime() <= Date.now()) return { tone: "idle", text: "expired" };
  const days = Math.ceil((new Date(k.expires_at).getTime() - Date.now()) / 86_400_000);
  return days <= 14
    ? { tone: "warn", text: `expires in ${days} day${days === 1 ? "" : "s"}` }
    : { tone: "ok", text: "active" };
}

const SCOPE: Record<string, string> = {
  profiles: "Structured",
  files: "Files",
  match: "Matching",
  relevant: "Relevance",
  similar: "Similarity",
};

// What a key opens, for the team that gets it (resume_extractor/data_api/app.py).
const ENDPOINTS: { path: string; scope: string; what: string }[] = [
  {
    path: "GET /v1/resumes",
    scope: "Structured",
    what: 'Each student\'s latest reviewed resume, oldest first. ?since= (ISO date), ?limit= (up to 200), and ?cursor= from "next" for the following page.',
  },
  {
    path: "GET /v1/resumes/search?q=",
    scope: "Structured",
    what: "A specific student: their name or email as they signed in (Google), on their profile or on their resume. One string, any word order, no case or accents; their latest reviewed resume. ?limit= up to 50.",
  },
  { path: "GET /v1/resumes/{job_id}", scope: "Structured", what: "One reviewed resume." },
  { path: "GET /v1/resumes/{job_id}/file", scope: "Files", what: "Its original PDF or DOCX." },
  {
    path: "GET /v1/resumes/{job_id}/relevant",
    scope: "Relevance",
    what: "The sponsors and the offers (from their PFE books and job postings) closest to that student, each with a score (0–1) and the skills they share. ?limit= up to 50 of each (10).",
  },
  {
    path: "POST /v1/relevant",
    scope: "Relevance",
    what: 'The same for a resume of your own: {"text": the resume as text} (read by the model) or {"resume": {headline, summary, skills: [names]}}.',
  },
  {
    path: "POST /v1/match/job",
    scope: "Matching",
    what: 'Every student ranked against a posting of your own: {"text": the posting} (read like a PFE book\'s offer) or {"job": {title, summary, must, nice, topics}}. ?limit and offset in the body.',
  },
  {
    path: "POST /v1/similar",
    scope: "Similarity",
    what: 'How similar two things are (0–1): {"a": …, "b": …}, each one of {"text"}, {"resume"}, {"job"}, {"job_id"}, {"offer_id"} or {"sponsor_id"}.',
  },
];

export default async function ApiKeys({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const email = await requireAdmin();
  const filter = parseFilter(await searchParams);
  const reading = readLogOrError("api", filter);
  let keys: ApiKey[] = [];
  let error: string | null = null;
  try {
    keys = await listApiKeys();
  } catch (e) {
    error = (e as Error).message;
  }
  const log = await reading;
  return (
    <Shell current="/api-keys" email={email}>
      <h1 className="mb-6 text-3xl font-light text-blue-50">API keys</h1>
      <div className="space-y-6">
        <Panel title="New key" meta="read access to the reviewed resumes, for another team">
          <ApiKeyForm />
        </Panel>
        <Panel title="Using a key" meta="https://api.pyfac.com">
          <p className="mb-4 text-sm text-blue-100/80">
            Send the key in each request&rsquo;s <code className="text-blue-50">Authorization: Bearer pfk_…</code>{" "}
            header. Every request is recorded against the key (its uses below).
          </p>
          <dl className="divide-y divide-white/5">
            {ENDPOINTS.map((e) => (
              <div className="grid gap-1 py-2.5 sm:grid-cols-[18rem_1fr]" key={e.path}>
                <dt className="font-mono text-xs text-blue-50">
                  {e.path}
                  <span className="ml-2 font-sans text-[var(--muted)]">{e.scope}</span>
                </dt>
                <dd className="text-sm text-blue-100/75">{e.what}</dd>
              </div>
            ))}
          </dl>
          <pre className="mt-4 overflow-x-auto rounded-lg bg-black/40 p-3 text-xs text-blue-100">
            curl -H &quot;Authorization: Bearer pfk_…&quot; &quot;https://api.pyfac.com/v1/resumes/search?q=trigui&quot;
          </pre>
        </Panel>
        <Panel title="Keys" meta={error ?? `${keys.filter((k) => state(k).tone !== "idle").length} active`}>
          {error ? (
            <Empty>
              {error.includes("api_keys")
                ? "The extractor hasn't set up API keys yet: it does on its next start."
                : "The database can't be reached right now."}
            </Empty>
          ) : keys.length === 0 ? (
            <Empty>No keys yet.</Empty>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[46rem] text-sm">
                <thead className="text-left text-[var(--muted)]">
                  <tr>
                    <th className="py-1.5 font-normal">For</th>
                    <th className="font-normal">Reads</th>
                    <th className="font-normal">Status</th>
                    <th className="font-normal">Expires</th>
                    <th className="font-normal">Last used</th>
                    <th className="font-normal">Uses (7 d)</th>
                    <th />
                  </tr>
                </thead>
                <tbody className="tabular divide-y divide-white/5">
                  {keys.map((k) => {
                    const s = state(k);
                    return (
                      <tr key={k.id}>
                        <td className="py-2.5 text-blue-50">
                          {k.name}
                          <div className="text-xs text-[var(--muted)]">
                            pfk_{k.prefix}_… · by {k.created_by}, {date(k.created_at)}
                          </div>
                        </td>
                        <td>{k.scopes.map((x) => SCOPE[x] ?? x).join(" + ")}</td>
                        <td>
                          <Status
                            showWord
                            text={k.revoked_at ? `revoked by ${k.revoked_by ?? "?"}` : s.text}
                            tone={s.tone}
                          />
                        </td>
                        <td>{date(k.expires_at)}</td>
                        <td>{date(k.last_used_at)}</td>
                        <td>{k.uses_7d}</td>
                        <td className="text-right">
                          {s.tone !== "idle" && (
                            <form action={revokeApiKeyAction}>
                              <input name="id" type="hidden" value={k.id} />
                              <ConfirmButton question={`Revoke the key for ${k.name}? It stops working at once.`}>
                                Revoke
                              </ConfirmButton>
                            </form>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
        <LogView error={log.error} filter={filter} page={log.page} path="/api-keys" source="api" title="Requests" />
      </div>
    </Shell>
  );
}
