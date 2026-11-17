import "server-only";
import { headers } from "next/headers";

// The fog's sign-in (pyfac-fog: a patch over pyfac-12's app): a username and password instead of Google, which can't
// send people back to a classroom address. The host's dashboard server checks them (pyfac_fog/accounts.py) and
// answers with the account's identity: the email-style name this app already decides on (its admin list, the
// recruiters). So an account only proves who someone is; what they may do is unchanged.

export type FogAccount = { id: string; email: string; name: string };

/** Too many wrong passwords for this username (or from this browser): refused for a while, whatever the password. */
export class TooManyAttempts extends Error {}

export async function verifyAccount(username: unknown, password: unknown): Promise<FogAccount | null> {
  if (typeof username !== "string" || typeof password !== "string" || !username.trim() || !password) return null;
  const url = process.env.FOG_AUTH_URL;
  const secret = process.env.FOG_AUTH_SECRET;
  if (!url || !secret) {
    console.error("[fog] FOG_AUTH_URL or FOG_AUTH_SECRET is missing: nobody can sign in");
    return null;
  }
  const h = await headers();
  const client = (h.get("x-forwarded-for") ?? "").split(",")[0].trim() || h.get("x-real-ip") || "";
  const res = await fetch(`${url}/internal/auth/verify`, {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json", "X-Fog-Auth-Secret": secret },
    body: JSON.stringify({ username: username.slice(0, 64), password: password.slice(0, 256), client }),
    signal: AbortSignal.timeout(10_000),
  });
  if (res.status === 429) throw new TooManyAttempts();
  if (!res.ok) return null;
  const account = (await res.json()) as { username: string; identity: string };
  return { id: account.identity, email: account.identity, name: account.username };
}
