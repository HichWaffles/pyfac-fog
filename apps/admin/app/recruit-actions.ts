"use server";

import { revalidatePath } from "next/cache";
import { requireAdmin } from "@/lib/auth";
import { sponsorPath } from "@/lib/paths";
import { getSponsor, TIERS, type Tier } from "@/lib/content";
import {
  addDomain,
  addRecruiter,
  audit,
  refreshDescription,
  removeDomain,
  removeRecruiter,
  saveRecruitSponsor,
  saveSkillTags,
  setSeatCap,
  setTierShare,
  unblock,
} from "@/lib/recruit";

// Every action is reachable by a direct POST: each one checks the admin itself, first, and leaves an audit row.

export type RecruitResult = { error?: string; ok?: string };

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** The share of students each tier sees: a percentage (0 < p ≤ 100), or empty for nobody. */
export async function saveTierSharesAction(_: RecruitResult, form: FormData): Promise<RecruitResult> {
  const me = await requireAdmin();
  const shares: [Tier, number | null][] = [];
  for (const tier of TIERS) {
    const raw = String(form.get(tier) ?? "")
      .trim()
      .replace(",", ".")
      .replace(/%$/, "");
    const value = raw === "" ? null : Number(raw);
    if (value !== null && !(Number.isFinite(value) && value > 0 && value <= 100)) {
      return { error: `${tier}: a percentage above 0 and up to 100, or empty for nobody.` };
    }
    shares.push([tier, value]);
  }
  try {
    for (const [tier, value] of shares) await setTierShare(tier, value, me);
  } catch {
    return { error: "The database did not answer. Try again in a moment." };
  }
  await audit(me, "recruit.tier_shares", null, Object.fromEntries(shares));
  revalidatePath("/recruiting");
  return { ok: "Saved. Recruiters see the new pools at their next click." };
}

/** A sponsor's description, which draws its pool. Admins only: the sponsor never sees it. */
export async function saveDescriptionAction(_: RecruitResult, form: FormData): Promise<RecruitResult> {
  const me = await requireAdmin();
  const id = Number(form.get("sponsor_id"));
  const description = String(form.get("description") ?? "").trim();
  // Skills, one per comma or line, as written; duplicates (any case) once.
  const tags: string[] = [];
  for (const raw of String(form.get("skill_tags") ?? "").split(/[,\n;]/)) {
    const tag = raw.trim().replace(/\s+/g, " ");
    if (tag && !tags.some((t) => t.toLowerCase() === tag.toLowerCase())) tags.push(tag);
  }
  if (!Number.isInteger(id) || id <= 0) return { error: "Unknown sponsor." };
  if (description.length > 4000) return { error: "Keep it under 4,000 characters." };
  if (tags.length > 12) return { error: "Up to 12 skills: the few that matter most." };
  if (tags.some((t) => t.length > 60)) return { error: "A skill is a few words: one per comma." };
  try {
    const sponsor = await getSponsor(id);
    if (!sponsor) return { error: "That sponsor no longer exists." };
    await saveRecruitSponsor(id, sponsor.name, sponsor.tier, description, me);
    await saveSkillTags(id, tags, me);
  } catch {
    return { error: "The database did not answer. Try again in a moment." };
  }
  await audit(me, "recruit.description", String(id), { length: description.length, skill_tags: tags });
  const embedded = description ? await refreshDescription(id, me) : true;
  revalidatePath("/recruiting");
  revalidatePath(sponsorPath(id));
  if (!description) return { ok: "Cleared. Without a description, this sponsor's recruiters see nobody." };
  return {
    ok: embedded ? "Saved. The pool follows it now." : "Saved. The pool follows it at the recruiters' next visit.",
  };
}

export async function addRecruiterAction(_: RecruitResult, form: FormData): Promise<RecruitResult> {
  const me = await requireAdmin();
  const id = Number(form.get("sponsor_id"));
  const email = String(form.get("email") ?? "")
    .trim()
    .toLowerCase();
  if (!EMAIL.test(email) || email.length > 254) return { error: "That is not an email address." };
  if (!Number.isInteger(id) || id <= 0) return { error: "Unknown sponsor." };
  try {
    const sponsor = await getSponsor(id);
    if (!sponsor) return { error: "That sponsor no longer exists." };
    await saveRecruitSponsor(id, sponsor.name, sponsor.tier, null, me);
    const elsewhere = await addRecruiter(email, id, me);
    if (elsewhere) return { error: `${email} already recruits for another sponsor: remove them there first.` };
  } catch {
    return { error: "The database did not answer. Try again in a moment." };
  }
  await audit(me, "recruit.add_recruiter", email, { sponsor_id: id });
  revalidatePath(sponsorPath(id));
  revalidatePath("/recruiting");
  return { ok: `${email} can sign in to the recruiting site now.` };
}

export async function removeRecruiterAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const email = String(form.get("email") ?? "").toLowerCase();
  const id = Number(form.get("sponsor_id"));
  if (email && (await removeRecruiter(email, me)))
    await audit(me, "recruit.remove_recruiter", email, { sponsor_id: id });
  revalidatePath(sponsorPath(id));
  revalidatePath("/recruiting");
}

// ── Email domains: whoever signs in from one joins the sponsor (migration 0026) ──

const DOMAIN = /^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$/;

// Anyone can have an address there: allowing one would let the whole world in.
const FREE_MAIL = new Set([
  "gmail.com",
  "googlemail.com",
  "outlook.com",
  "outlook.fr",
  "hotmail.com",
  "hotmail.fr",
  "live.com",
  "live.fr",
  "msn.com",
  "yahoo.com",
  "yahoo.fr",
  "ymail.com",
  "icloud.com",
  "me.com",
  "mac.com",
  "aol.com",
  "proton.me",
  "protonmail.com",
  "pm.me",
  "gmx.com",
  "gmx.fr",
  "gmx.de",
  "mail.com",
  "zoho.com",
  "yandex.com",
  "yandex.ru",
  "tutanota.com",
  "tuta.io",
  "laposte.net",
  "orange.fr",
  "free.fr",
  "sfr.fr",
  "wanadoo.fr",
  "topnet.tn",
  "planet.tn",
]);

export async function addDomainAction(_: RecruitResult, form: FormData): Promise<RecruitResult> {
  const me = await requireAdmin();
  const id = Number(form.get("sponsor_id"));
  const clean = (v: FormDataEntryValue | null) =>
    String(v ?? "")
      .trim()
      .toLowerCase()
      .replace(/^@/, "");
  const domain = clean(form.get("domain"));
  const workspaceOnly = form.get("any_address") !== "on";
  if (!Number.isInteger(id) || id <= 0) return { error: "Unknown sponsor." };
  if (!DOMAIN.test(domain) || domain.length > 253)
    return { error: "A domain like company.com, without the @ or a name." };
  if (FREE_MAIL.has(domain)) return { error: `${domain} is a free mail provider: anyone can have an address there.` };
  if (clean(form.get("confirm")) !== domain)
    return { error: "The two domains differ: type it again, letter by letter." };
  try {
    const sponsor = await getSponsor(id);
    if (!sponsor) return { error: "That sponsor no longer exists." };
    await saveRecruitSponsor(id, sponsor.name, sponsor.tier, null, me);
    const elsewhere = await addDomain(domain, id, workspaceOnly, me);
    if (elsewhere) return { error: `${domain} belongs to another sponsor: remove it there first.` };
  } catch {
    return { error: "The database did not answer. Try again in a moment." };
  }
  await audit(me, "recruit.add_domain", domain, { sponsor_id: id, workspace_only: workspaceOnly });
  revalidatePath(sponsorPath(id));
  return {
    ok: workspaceOnly
      ? `Google Workspace accounts @${domain} join at their first sign-in.`
      : `Any verified Google sign-in @${domain} joins at its first sign-in.`,
  };
}

export async function removeDomainAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const domain = String(form.get("domain") ?? "").toLowerCase();
  const id = Number(form.get("sponsor_id"));
  if (domain && Number.isInteger(id)) {
    const gone = await removeDomain(domain, id);
    await audit(me, "recruit.remove_domain", domain, { sponsor_id: id, recruiters: gone });
  }
  revalidatePath(sponsorPath(id));
  revalidatePath("/recruiting");
}

export async function saveSeatCapAction(_: RecruitResult, form: FormData): Promise<RecruitResult> {
  const me = await requireAdmin();
  const id = Number(form.get("sponsor_id"));
  const raw = String(form.get("seat_cap") ?? "").trim();
  const cap = raw === "" ? null : Number(raw);
  if (!Number.isInteger(id) || id <= 0) return { error: "Unknown sponsor." };
  if (cap !== null && !(Number.isInteger(cap) && cap >= 1 && cap <= 1000))
    return { error: "A whole number from 1 to 1,000, or empty for no cap." };
  try {
    const sponsor = await getSponsor(id);
    if (!sponsor) return { error: "That sponsor no longer exists." };
    await saveRecruitSponsor(id, sponsor.name, sponsor.tier, null, me);
    await setSeatCap(id, cap, me);
  } catch {
    return { error: "The database did not answer. Try again in a moment." };
  }
  await audit(me, "recruit.seat_cap", String(id), { seat_cap: cap });
  revalidatePath(sponsorPath(id));
  return { ok: cap === null ? "No cap: anyone from the domains joins." : `Domain sign-ins stop at ${cap} recruiters.` };
}

export async function unblockAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const email = String(form.get("email") ?? "").toLowerCase();
  const id = Number(form.get("sponsor_id"));
  if (email && (await unblock(email))) await audit(me, "recruit.unblock", email, { sponsor_id: id });
  revalidatePath(sponsorPath(id));
}
