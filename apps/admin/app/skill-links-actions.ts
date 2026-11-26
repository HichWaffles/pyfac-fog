"use server";

import { revalidatePath } from "next/cache";
import { requireAdmin } from "@/lib/auth";
import { audit } from "@/lib/recruit";
import {
  addImpliesLink,
  proposeSkillLinks,
  reviewImpliesLink,
  reviewProposal,
  reviewSkillLink,
  type SkillLink,
} from "@/lib/skill-links";

// Every action is reachable by a direct POST: each one checks the admin itself, first, and leaves an audit row.

const STATUSES: SkillLink["status"][] = ["approved", "rejected"]; // an admin decides; "proposed" is the model's queue

export async function reviewSkillLinkAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const subject = String(form.get("subject") ?? "");
  const object = String(form.get("object") ?? "");
  const status = String(form.get("status") ?? "") as SkillLink["status"];
  if (!subject || !object || !STATUSES.includes(status)) return;
  if (await reviewSkillLink(subject, object, status, me)) {
    await audit(me, `skill_link.${status}`, subject, { object });
  }
  revalidatePath("/skill-links");
}

/** An admin's decision on an implies link (lib/skill-links.ts reviewImpliesLink). */
export async function reviewImpliesAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const subject = String(form.get("subject") ?? "");
  const object = String(form.get("object") ?? "");
  const status = String(form.get("status") ?? "") as SkillLink["status"];
  if (!subject || !object || !STATUSES.includes(status)) return;
  if (await reviewImpliesLink(subject, object, status, me)) {
    await audit(me, `skill_implies.${status}`, subject, { object });
  }
  revalidatePath("/skill-links");
}

export type AddImpliesResult = { error?: string; ok?: string };

/** An admin's own implies link, by the two skills' names (lib/skill-links.ts addImpliesLink). */
export async function addImpliesAction(_: AddImpliesResult, form: FormData): Promise<AddImpliesResult> {
  const me = await requireAdmin();
  const subject = String(form.get("subject") ?? "").trim();
  const object = String(form.get("object") ?? "").trim();
  const reason = String(form.get("reason") ?? "").slice(0, 200);
  if (!subject || !object) return { error: "Name both skills." };
  const r = await addImpliesLink(subject, object, reason, me);
  if ("error" in r) return { error: r.error };
  await audit(me, "skill_implies.add", r.subject, { object: r.object });
  revalidatePath("/skill-links");
  return { ok: `Added: ${r.label}. It counts in matching within 10 minutes.` };
}

const KINDS = ["tool", "group", "member"] as const;

/** An admin's decision on a new tool, a group of alike skills or a membership (lib/skill-links.ts reviewProposal). */
export async function reviewProposalAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const kind = String(form.get("kind") ?? "") as (typeof KINDS)[number];
  const id = String(form.get("id") ?? "");
  const group = String(form.get("group") ?? "");
  const status = String(form.get("status") ?? "") as SkillLink["status"];
  if (!KINDS.includes(kind) || !id || (kind === "member" && !group) || !STATUSES.includes(status)) return;
  if (await reviewProposal(kind, id, group, status, me)) {
    await audit(me, `skill_${kind}.${status}`, id, group ? { group } : undefined);
  }
  revalidatePath("/skill-links");
}

export type ProposeResult = { error?: string; ok?: string };

export async function proposeSkillLinksAction(): Promise<ProposeResult> {
  const me = await requireAdmin();
  try {
    const r = await proposeSkillLinks();
    if (!r.started) return { error: "A run is already going on. Its links appear here as they come." };
  } catch {
    return { error: "The extractor did not answer. Try again in a minute: the request has woken it." };
  }
  await audit(me, "skill_link.propose", null);
  return { ok: "Started. New tools, groups and links appear below, already reviewed: reload in a few minutes." };
}
