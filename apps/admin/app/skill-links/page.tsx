import { reviewImpliesAction, reviewProposalAction, reviewSkillLinkAction } from "@/app/skill-links-actions";
import AddImpliesForm from "@/components/AddImpliesForm";
import ProposeLinksButton from "@/components/ProposeLinksButton";
import Shell from "@/components/Shell";
import { Empty, Panel, Status, type Tone } from "@/components/ui";
import { requireAdmin } from "@/lib/auth";
import {
  listImpliesLinks,
  listSkillGroups,
  listSkillLinks,
  listToolProposals,
  type GroupMember,
  type SkillGroup,
  type SkillLink,
  type ToolProposal,
} from "@/lib/skill-links";

export const dynamic = "force-dynamic";

const date = (ts: string | null) =>
  ts ? new Date(ts).toLocaleDateString("en-GB", { timeZone: "Africa/Tunis", day: "numeric", month: "short" }) : "";

const TONE: Record<SkillLink["status"], Tone> = { proposed: "warn", approved: "ok", rejected: "idle" };

type Decided = Pick<SkillLink, "status" | "reviewed_by"> & { model?: string };

/** Who decided: approved as proposed ("auto"), the reviewing model ("model:<name>") or an admin, whose decision is final. */
function decider(l: Decided): string {
  if (!l.reviewed_by) return "waiting for the reviewer";
  if (l.model === "by hand") return `added by ${l.reviewed_by} (final)`;
  if (l.reviewed_by === "auto") return l.status === "approved" ? "approved as proposed" : `${l.status} as proposed`;
  return l.reviewed_by.startsWith("model:")
    ? `${l.status} by ${l.reviewed_by.slice(6)}`
    : `${l.status} by ${l.reviewed_by} (final)`;
}

function DecideButton({ to }: { to: "approved" | "rejected" }) {
  return (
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
  );
}

type LinkAction = (form: FormData) => Promise<void>;

function Decide({ link, to, action }: { link: SkillLink; to: "approved" | "rejected"; action: LinkAction }) {
  return (
    <form action={action}>
      <input name="subject" type="hidden" value={link.subject} />
      <input name="object" type="hidden" value={link.object} />
      <input name="status" type="hidden" value={to} />
      <DecideButton to={to} />
    </form>
  );
}

/** Approve or reject a tool, a group or a membership: the buttons its status leaves. */
function Decisions({
  kind,
  id,
  group,
  row,
}: {
  kind: "tool" | "group" | "member";
  id: string;
  group?: string;
  row: Decided;
}) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <Status showWord text={row.status === "proposed" ? "waiting" : row.status} tone={TONE[row.status]} />
      {(["approved", "rejected"] as const)
        .filter((to) => to !== row.status)
        .map((to) => (
          <form action={reviewProposalAction} key={to}>
            <input name="kind" type="hidden" value={kind} />
            <input name="id" type="hidden" value={id} />
            {group && <input name="group" type="hidden" value={group} />}
            <input name="status" type="hidden" value={to} />
            <DecideButton to={to} />
          </form>
        ))}
    </div>
  );
}

function Review({
  row,
}: {
  row: Pick<SkillLink, "review_reason" | "model" | "proposed_at" | "status" | "reviewed_by">;
}) {
  return (
    <>
      {row.review_reason && <p className="mt-0.5 text-sm text-blue-100/55">Review: {row.review_reason}</p>}
      {row.model === "by hand" ? (
        <p className="mt-0.5 text-xs text-[var(--muted)]">
          {decider(row)}, {date(row.proposed_at)}
        </p>
      ) : (
        row.model && (
          <p className="mt-0.5 text-xs text-[var(--muted)]">
            proposed by {row.model}, {date(row.proposed_at)} · {decider(row)}
          </p>
        )
      )}
    </>
  );
}

function Rows({
  links,
  verb = "is a kind of",
  action = reviewSkillLinkAction,
}: {
  links: SkillLink[];
  verb?: string;
  action?: LinkAction;
}) {
  return (
    <ul className="divide-y divide-white/5">
      {links.map((l) => (
        <li
          className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2 py-3"
          key={`${l.subject} ${l.object}`}
        >
          <div className="min-w-0 flex-1">
            <p className="text-blue-50">
              {l.subject_label ?? l.subject} <span className="text-[var(--muted)]">{verb}</span>{" "}
              {l.object_label ?? l.object}
            </p>
            <p className="mt-0.5 text-sm text-blue-100/70">{l.reason}</p>
            <Review row={l} />
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Status showWord text={l.status === "proposed" ? "waiting" : l.status} tone={TONE[l.status]} />
            {l.status !== "approved" && <Decide action={action} link={l} to="approved" />}
            {l.status !== "rejected" && <Decide action={action} link={l} to="rejected" />}
          </div>
        </li>
      ))}
    </ul>
  );
}

function Tools({ tools }: { tools: ToolProposal[] }) {
  return (
    <ul className="divide-y divide-white/5">
      {tools.map((t) => (
        <li className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2 py-3" key={t.key}>
          <div className="min-w-0 flex-1">
            <p className="text-blue-50">
              {t.label}{" "}
              <span className="text-[var(--muted)]">
                · {t.uses} students and offers · written {t.written.join(", ")}
              </span>
            </p>
            <p className="mt-0.5 text-sm text-blue-100/80">{t.description}</p>
            <p className="mt-0.5 text-sm text-blue-100/70">{t.reason}</p>
            <Review row={t} />
          </div>
          <Decisions id={t.key} kind="tool" row={t} />
        </li>
      ))}
    </ul>
  );
}

function Member({ m, g }: { m: GroupMember; g: SkillGroup }) {
  return (
    <li className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2 py-2.5">
      <div className="min-w-0 flex-1">
        <p className="text-blue-50">{m.subject_label ?? m.subject}</p>
        <p className="mt-0.5 text-sm text-blue-100/70">{m.reason}</p>
        <Review row={m} />
      </div>
      <Decisions group={g.uri} id={m.subject} kind="member" row={m} />
    </li>
  );
}

function Groups({ groups }: { groups: SkillGroup[] }) {
  return (
    <ul className="divide-y divide-white/10">
      {groups.map((g) => (
        <li className="py-4" key={g.uri}>
          <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2">
            <div className="min-w-0 flex-1">
              <p className="text-lg text-blue-50">{g.label ?? g.uri}</p>
              {g.description && <p className="mt-0.5 text-sm text-blue-100/80">{g.description}</p>}
              <p className="mt-0.5 text-sm text-blue-100/70">{g.reason}</p>
              <Review row={g} />
            </div>
            {g.model ? <Decisions id={g.uri} kind="group" row={g} /> : <Status showWord text="vocabulary" tone="ok" />}
          </div>
          {g.members.length > 0 && (
            <ul className="mt-3 divide-y divide-white/5 border-l border-white/10 pl-4">
              {g.members.map((m) => (
                <Member g={g} key={m.subject} m={m} />
              ))}
            </ul>
          )}
          {g.status !== "approved" && g.members.length > 0 && (
            <p className="mt-2 text-xs text-[var(--muted)]">Members count only once the group is approved.</p>
          )}
        </li>
      ))}
    </ul>
  );
}

export default async function SkillLinks() {
  const email = await requireAdmin();
  let links: SkillLink[] = [];
  let tools: ToolProposal[] = [];
  let alike: SkillGroup[] = [];
  let implying: SkillLink[] = [];
  let impliesError: string | null = null;
  let error: string | null = null;
  let alikeError: string | null = null;
  try {
    links = await listSkillLinks();
  } catch (e) {
    error = (e as Error).message;
  }
  try {
    [tools, alike] = await Promise.all([listToolProposals(), listSkillGroups()]);
  } catch (e) {
    alikeError = (e as Error).message;
  }
  try {
    implying = await listImpliesLinks();
  } catch (e) {
    impliesError = (e as Error).message;
  }
  const groups: [string, SkillLink[]][] = [
    ["Kind-of links · approved", links.filter((l) => l.status === "approved")],
    ["Kind-of links · rejected", links.filter((l) => l.status === "rejected")],
    ["Kind-of links · waiting for the reviewer", links.filter((l) => l.status === "proposed")],
  ];
  return (
    <Shell current="/skill-links" email={email}>
      <h1 className="mb-6 text-3xl font-light text-blue-50">Skill links</h1>
      <div className="space-y-6">
        <Panel title="What these are" meta="recruiting's matching">
          <p className="mb-4 max-w-3xl text-sm text-blue-100/80">
            ESCO misses what recruiting needs about IT skills, so a model fills four gaps, and what it proposes counts
            at once. <strong className="font-medium text-blue-50">New tools</strong>: a name students write that the
            ontology doesn&rsquo;t know (Vercel) becomes a skill of its own.{" "}
            <strong className="font-medium text-blue-50">Groups of alike skills</strong>: skills that do the same job,
            so one can stand in for another (Firebase, Supabase), rank near each other.{" "}
            <strong className="font-medium text-blue-50">Kind-of links</strong>: what a skill is a kind or a part of
            (OCR is computer vision), so a student with the narrower skill has the broader one.{" "}
            <strong className="font-medium text-blue-50">Implies</strong>: what a skill can&rsquo;t be used without
            (React is built on JavaScript), so a student with React has JavaScript, at full score. Nothing waits on you:
            reject what&rsquo;s wrong here, within 10 minutes it stops counting, and your decision is final. The
            Ontology page shows all of it in place. A run also starts by itself when a CV is uploaded after many new CVs
            (10&nbsp;% more, at least 20) or more than a week since the last run.
          </p>
          <ProposeLinksButton />
        </Panel>
        {alikeError ? (
          <Panel meta={alikeError} title="New tools and groups">
            <Empty>
              {alikeError.includes("does not exist")
                ? "The extractor hasn't set up tools and groups yet: it does on its next start."
                : "The database can't be reached right now."}
            </Empty>
          </Panel>
        ) : (
          <>
            {tools.length > 0 && (
              <Panel meta={`${tools.length}`} title="New tools">
                <Tools tools={tools} />
              </Panel>
            )}
            {alike.length > 0 && (
              <Panel meta={`${alike.length}`} title="Groups of alike skills">
                <Groups groups={alike} />
              </Panel>
            )}
          </>
        )}
        <Panel
          meta={impliesError ?? `${implying.filter((l) => l.status === "approved").length} counting`}
          title="Implies"
        >
          {impliesError ? (
            <Empty>
              {impliesError.includes("implies")
                ? "The extractor hasn't set up implies links yet: it does on its next start."
                : "The database can't be reached right now."}
            </Empty>
          ) : (
            <>
              <div className="mb-4">
                <AddImpliesForm />
              </div>
              {implying.length === 0 ? (
                <Empty>No implies links yet: add one above, or find new links.</Empty>
              ) : (
                <Rows action={reviewImpliesAction} links={implying} verb="implies" />
              )}
            </>
          )}
        </Panel>
        {error ? (
          <Panel meta={error} title="Links">
            <Empty>
              {error.includes("broader")
                ? "The extractor hasn't set up skill links yet: it does on its next start."
                : "The database can't be reached right now."}
            </Empty>
          </Panel>
        ) : links.length === 0 ? (
          <Panel meta="none yet" title="Links">
            <Empty>No links yet: find new links above.</Empty>
          </Panel>
        ) : (
          groups
            .filter(([, g]) => g.length > 0)
            .map(([title, g]) => (
              <Panel key={title} meta={`${g.length}`} title={title}>
                <Rows links={g} />
              </Panel>
            ))
        )}
      </div>
    </Shell>
  );
}
