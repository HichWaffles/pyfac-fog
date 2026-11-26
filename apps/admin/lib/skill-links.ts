import "server-only";
import { DataUnavailable, q } from "@/lib/data";

// Skill links (migration 0016, resume_extractor/orchestrator/broader.py): where ESCO files a skill only under a
// catch-all group, the model proposes what it is a kind or a part of ("optical character recognition software" →
// "computer vision") and a second model call reviews each one (migration 0017). An admin may overrule it here; the
// model never touches a link an admin decided. Approved links count in recruiting's matching (a narrower skill implies
// the broader one; skills under the same parent rank near each other) within 10 minutes.

export type SkillLink = {
  subject: string;
  object: string;
  status: "proposed" | "approved" | "rejected";
  reason: string;
  model: string;
  proposed_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_reason: string | null;
  subject_label: string | null;
  object_label: string | null;
};

export async function listSkillLinks(): Promise<SkillLink[]> {
  return q<SkillLink>(
    `SELECT subject, object, status, reason, model, proposed_at, reviewed_by, reviewed_at, review_reason, subject_label, object_label
     FROM admin_broader_proposals
     ORDER BY status <> 'proposed', subject_label, object_label`,
  );
}

/** An admin's decision on one link, final (the model only reviews links still proposed). Returns whether it changed:
 * approving is refused when the opposite link is approved (a skill can't be both a kind of another and its parent). */
export async function reviewSkillLink(
  subject: string,
  object: string,
  status: SkillLink["status"],
  by: string,
): Promise<boolean> {
  const rows = await q<{ subject: string }>(
    `UPDATE broader_proposals SET status = $3, reviewed_by = $4, reviewed_at = now(), review_reason = NULL
     WHERE subject = $1 AND object = $2
       AND NOT ($3 = 'approved' AND EXISTS (SELECT 1 FROM broader_proposals r
                                            WHERE r.subject = $2 AND r.object = $1 AND r.status = 'approved'))
     RETURNING subject`,
    [subject, object, status, by],
  );
  return rows.length > 0;
}

// Implies links (migration 0022, resume_extractor/orchestrator/implies.py): having one skill means having another
// without being a kind of it (React is built on JavaScript, Flutter apps are written in Dart). In matching they count
// exactly like a narrower skill: asked for JavaScript, a student with React has it, at React's strength. Proposed by the
// model, or added here by hand; an admin's decision is final.

export type ImpliesLink = SkillLink;

export async function listImpliesLinks(): Promise<ImpliesLink[]> {
  return q<ImpliesLink>(
    `SELECT subject, object, status, reason, model, proposed_at, reviewed_by, reviewed_at, review_reason, subject_label, object_label
     FROM admin_implies_proposals
     ORDER BY status <> 'proposed', subject_label, object_label`,
  );
}

/** An admin's decision on one implies link, final. Approving is refused when the opposite link is approved. */
export async function reviewImpliesLink(
  subject: string,
  object: string,
  status: SkillLink["status"],
  by: string,
): Promise<boolean> {
  const rows = await q<{ subject: string }>(
    `UPDATE implies_proposals SET status = $3, reviewed_by = $4, reviewed_at = now(), review_reason = NULL
     WHERE subject = $1 AND object = $2
       AND NOT ($3 = 'approved' AND EXISTS (SELECT 1 FROM implies_proposals r
                                            WHERE r.subject = $2 AND r.object = $1 AND r.status = 'approved'))
     RETURNING subject`,
    [subject, object, status, by],
  );
  return rows.length > 0;
}

/** The one skill a name means: by its preferred name, else another of its names; an error when it means none or
 * several. */
async function conceptNamed(name: string): Promise<{ uri: string; label: string } | string> {
  const rows = await q<{ uri: string; label: string; label_type: string }>(
    `SELECT DISTINCT l.concept_uri AS uri, l.label_type,
            (SELECT label FROM concept_labels p WHERE p.concept_uri = l.concept_uri AND p.label_type = 'preferred'
             ORDER BY p.language <> 'en' LIMIT 1) AS label
     FROM concept_labels l JOIN concepts c ON c.uri = l.concept_uri
     WHERE lower(l.label) = lower($1) AND c.kind IN ('Skill', 'Knowledge') AND l.label_type IN ('preferred', 'alternative')`,
    [name.trim()],
  );
  const preferred = rows.filter((r) => r.label_type === "preferred");
  const found = [...new Map((preferred.length ? preferred : rows).map((r) => [r.uri, r])).values()];
  if (found.length === 1) return found[0];
  if (!found.length) return `No skill is called “${name.trim()}”.`;
  return `“${name.trim()}” names ${found.length} skills: write the full name (${found
    .slice(0, 3)
    .map((r) => r.label)
    .join(", ")}).`;
}

/** An admin's own implies link, approved at once (final like any of their decisions). Returns an error, or what it
 * added. */
export async function addImpliesLink(
  subjectName: string,
  objectName: string,
  reason: string,
  by: string,
): Promise<{ error: string } | { subject: string; object: string; label: string }> {
  const [a, b] = await Promise.all([conceptNamed(subjectName), conceptNamed(objectName)]);
  if (typeof a === "string") return { error: a };
  if (typeof b === "string") return { error: b };
  if (a.uri === b.uri) return { error: "A skill can't imply itself." };
  const rows = await q<{ subject: string }>(
    `INSERT INTO implies_proposals(subject, object, status, reason, model, reviewed_by, reviewed_at)
     SELECT $1, $2, 'approved', $3, 'by hand', $4, now()
     WHERE NOT EXISTS (SELECT 1 FROM implies_proposals r WHERE r.subject = $2 AND r.object = $1 AND r.status = 'approved')
     ON CONFLICT (subject, object) DO UPDATE SET status = 'approved', reviewed_by = $4, reviewed_at = now(),
       review_reason = NULL
     RETURNING subject`,
    [a.uri, b.uri, reason.trim() || "Added by hand.", by],
  );
  if (!rows.length) return { error: `${b.label} already implies ${a.label}: reject that one first.` };
  return { subject: a.uri, object: b.uri, label: `${a.label} implies ${b.label}` };
}

// Tools the ontology doesn't know and groups of alike skills (migration 0020, resume_extractor/orchestrator/groups.py):
// a name students write that links to nothing ("Vercel") becomes a concept once approved, and skills that do the same
// job (Firebase, Supabase) share a group, so matching ranks them near each other. Reviewed by a second model call, like
// the links; an admin's decision here is final. A member counts once both it and its group are approved.

export type ToolProposal = {
  key: string;
  uri: string;
  label: string;
  description: string;
  written: string[];
  uses: number;
  status: SkillLink["status"];
  reason: string;
  model: string;
  proposed_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_reason: string | null;
};

export type GroupMember = {
  subject: string;
  group_uri: string;
  status: SkillLink["status"];
  reason: string;
  model: string;
  proposed_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_reason: string | null;
  subject_label: string | null;
  group_label: string | null;
  group_status: SkillLink["status"];
};

export type SkillGroup = {
  uri: string;
  status: SkillLink["status"];
  reason: string;
  model: string;
  proposed_at: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_reason: string | null;
  label: string | null;
  description: string | null;
  members: GroupMember[];
};

export async function listToolProposals(): Promise<ToolProposal[]> {
  return q<ToolProposal>(
    `SELECT key, uri, label, description, written, uses, status, reason, model, proposed_at, reviewed_by, reviewed_at, review_reason
     FROM admin_tool_proposals ORDER BY status <> 'proposed', uses DESC, label`,
  );
}

/** Every group with its members: the model's groups, and the vocabulary's own (no review row: they count as approved)
 * where the model proposed members for them. */
export async function listSkillGroups(): Promise<SkillGroup[]> {
  const [groups, members] = await Promise.all([
    q<Omit<SkillGroup, "members">>(
      `SELECT uri, status, reason, model, proposed_at, reviewed_by, reviewed_at, review_reason, label, description
       FROM admin_skill_groups`,
    ),
    q<GroupMember>(
      `SELECT subject, group_uri, status, reason, model, proposed_at, reviewed_by, reviewed_at, review_reason, subject_label,
              group_label, group_status
       FROM admin_group_members ORDER BY subject_label`,
    ),
  ]);
  const byGroup = new Map<string, SkillGroup>(groups.map((g) => [g.uri, { ...g, members: [] }]));
  for (const m of members) {
    if (!byGroup.has(m.group_uri)) {
      byGroup.set(m.group_uri, {
        uri: m.group_uri,
        status: "approved",
        reason: "From the local IT vocabulary.",
        model: "",
        proposed_at: "",
        reviewed_by: null,
        reviewed_at: null,
        review_reason: null,
        label: m.group_label,
        description: null,
        members: [],
      });
    }
    byGroup.get(m.group_uri)!.members.push(m);
  }
  return [...byGroup.values()].sort(
    (a, b) =>
      Number(a.status !== "proposed") - Number(b.status !== "proposed") ||
      (a.label ?? a.uri).localeCompare(b.label ?? b.uri),
  );
}

/** An admin's decision on a tool, a group or a membership, final like a link's. Approving a tool adds it to the
 * ontology and rejecting an approved one takes its names out (the database's trigger). Returns whether it changed. */
export async function reviewProposal(
  kind: "tool" | "group" | "member",
  id: string,
  group: string,
  status: SkillLink["status"],
  by: string,
): Promise<boolean> {
  const set = "SET status = $2, reviewed_by = $3, reviewed_at = now(), review_reason = NULL";
  const rows =
    kind === "tool"
      ? await q(`UPDATE tool_proposals ${set} WHERE key = $1 RETURNING key`, [id, status, by])
      : kind === "group"
        ? await q(`UPDATE skill_groups ${set} WHERE uri = $1 RETURNING uri`, [id, status, by])
        : await q(`UPDATE group_members ${set} WHERE subject = $1 AND group_uri = $4 RETURNING subject`, [
            id,
            status,
            by,
            group,
          ]);
  return rows.length > 0;
}

/** Asks the extractor for a run of proposals (in the background; it wakes the extractor). */
export async function proposeSkillLinks(): Promise<{ started: boolean; reason?: string }> {
  const base = process.env.ORCHESTRATOR_URL;
  if (!base) throw new DataUnavailable("ORCHESTRATOR_URL is not set");
  const res = await fetch(new URL("/admin/skill-links/propose", base), {
    method: "POST",
    cache: "no-store",
    signal: AbortSignal.timeout(60_000),
    headers: { Authorization: `Bearer ${process.env.ORCHESTRATOR_API_KEY ?? ""}` },
  });
  if (!res.ok) throw new DataUnavailable(`orchestrator answered ${res.status}`);
  return res.json();
}
