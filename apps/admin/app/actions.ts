"use server";

import { revalidatePath } from "next/cache";
import { isOwner, requireAdmin } from "@/lib/auth";
import {
  addAdmin as add,
  API_KEY_SCOPES,
  createApiKey,
  createEnrollmentToken as createToken,
  removeAdmin as remove,
  revokeApiKey,
  revokeNode,
} from "@/lib/data";
import { audit } from "@/lib/recruit";

// Every action is reachable by a direct POST: each one checks the admin itself, first.

export type TokenResult = { token?: string; name?: string; expiresInS?: number; error?: string };

export async function createEnrollmentToken(_: TokenResult, form: FormData): Promise<TokenResult> {
  const me = await requireAdmin();
  const name = String(form.get("name") ?? "").trim();
  const tier = form.get("tier") === "standard" ? "standard" : "trusted";
  if (!name || name.length > 80) return { error: "Give the laptop a name (up to 80 characters)." };
  try {
    const { token, expiresInS } = await createToken(name, tier, me);
    await audit(me, "laptop.enrollment_token", name, { tier });
    return { token, name, expiresInS };
  } catch {
    return { error: "The database did not answer. Try again in a moment." };
  }
}

export async function revokeLaptop(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const id = String(form.get("id") ?? "");
  if (/^[0-9a-f-]{36}$/i.test(id)) {
    await revokeNode(id); // wakes the extractor: it drops the live session
    await audit(me, "laptop.revoke", id);
  }
  revalidatePath("/laptops");
}

export type AdminResult = { error?: string; added?: string };

/** Admin accounts: the owner only (recruiters, on the Recruiting page, are any admin's to manage). */
export async function addAdmin(_: AdminResult, form: FormData): Promise<AdminResult> {
  const me = await requireAdmin();
  if (!isOwner(me)) {
    await audit(me, "admin.add_refused", null);
    return { error: "Only the owner can add admins." };
  }
  const email = String(form.get("email") ?? "")
    .trim()
    .toLowerCase();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return { error: "That is not an email address." };
  try {
    await add(email, me);
  } catch {
    return { error: "The database did not answer. Try again in a moment." };
  }
  await audit(me, "admin.add", email);
  revalidatePath("/admins");
  return { added: email };
}

export async function removeAdmin(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const email = String(form.get("email") ?? "").toLowerCase();
  if (!isOwner(me)) {
    await audit(me, "admin.remove_refused", email || null);
    revalidatePath("/admins");
    return;
  }
  if (email && email !== me) {
    // the owner can't remove themself
    await remove(email);
    await audit(me, "admin.remove", email);
  }
  revalidatePath("/admins");
}

export type KeyResult = { key?: string; name?: string; months?: number; error?: string };

/** A data API key for another team. Lifetime: 6 months unless chosen otherwise (1 to 12). */
export async function createApiKeyAction(_: KeyResult, form: FormData): Promise<KeyResult> {
  const me = await requireAdmin();
  const name = String(form.get("name") ?? "").trim();
  const scopes = API_KEY_SCOPES.filter((s) => form.get(`scope_${s}`) === "on");
  const months = Number(form.get("months") ?? 6);
  if (!name || name.length > 120) return { error: "Say who the key is for (up to 120 characters)." };
  if (!scopes.length) return { error: "Choose what the key may read." };
  if (!Number.isInteger(months) || months < 1 || months > 12) return { error: "A key lives 1 to 12 months." };
  try {
    const key = await createApiKey(name, [...scopes], months, me);
    await audit(me, "api_key.create", name, { scopes, months });
    revalidatePath("/api-keys");
    return { key, name, months };
  } catch (err) {
    const message = (err as Error).message ?? "";
    return {
      error:
        message.includes("api_keys") && message.includes("does not exist")
          ? "The extractor hasn't set up API keys yet (it does on its next start)."
          : "The database did not answer. Try again in a moment.",
    };
  }
}

export async function revokeApiKeyAction(form: FormData): Promise<void> {
  const me = await requireAdmin();
  const id = String(form.get("id") ?? "");
  if (/^[0-9a-f-]{36}$/i.test(id)) {
    await revokeApiKey(id, me);
    await audit(me, "api_key.revoke", id);
  }
  revalidatePath("/api-keys");
}
