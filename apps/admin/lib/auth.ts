import "server-only";
import NextAuth from "next-auth";
import Google from "next-auth/providers/google";
import { redirect } from "next/navigation";
import { isAdmin } from "@/lib/data";
import { audit } from "@/lib/recruit";

/** Emails always allowed (ADMIN_BOOTSTRAP_EMAILS), so the allowlist can never lock everyone out. */
export function bootstrapEmails(): string[] {
  return (process.env.ADMIN_BOOTSTRAP_EMAILS ?? "")
    .split(",")
    .map((e) => e.trim().toLowerCase())
    .filter(Boolean);
}

/**
 * The owner: the only admin who may re-extract a CV. OWNER_EMAIL, or else the single email in ADMIN_BOOTSTRAP_EMAILS.
 * With several bootstrap emails and no OWNER_EMAIL, nobody is the owner (set OWNER_EMAIL), rather than all of them.
 */
export function ownerEmail(): string | null {
  const explicit = process.env.OWNER_EMAIL?.trim().toLowerCase();
  if (explicit) return explicit;
  const bootstrap = bootstrapEmails();
  return bootstrap.length === 1 ? bootstrap[0] : null;
}

export function isOwner(email: string | null | undefined): boolean {
  const owner = ownerEmail();
  return Boolean(owner && email && email.trim().toLowerCase() === owner);
}

/** A bootstrap email, or one in the allowlist (the database). Database unreachable: only bootstrap emails pass. */
export async function isAllowed(email: string | null | undefined): Promise<boolean> {
  const normal = email?.trim().toLowerCase();
  if (!normal) return false;
  if (bootstrapEmails().includes(normal)) return true;
  try {
    return await isAdmin(normal);
  } catch {
    return false;
  }
}

export const { auth, handlers, signIn, signOut } = NextAuth({
  providers: [Google({ clientId: process.env.AUTH_GOOGLE_ID, clientSecret: process.env.AUTH_GOOGLE_SECRET })],
  secret: process.env.AUTH_SECRET,
  session: { strategy: "jwt", maxAge: 8 * 60 * 60 },           // a working day, then sign in again
  pages: { signIn: "/signin", error: "/signin" },
  callbacks: {
    // Only verified Google emails on the allowlist get a session at all. Every attempt is on record (admin_events).
    async signIn({ profile }) {
      const email = profile?.email?.trim().toLowerCase() ?? "unknown";
      const allowed = profile?.email_verified === true && (await isAllowed(email));
      await audit(email, allowed ? "admin.signin" : "admin.signin_refused", null,
        allowed ? {} : { verified: profile?.email_verified === true });
      return allowed;
    },
  },
});

/** Every page and action starts here: a session whose email is still allowed (a removed admin loses access at once). */
export async function requireAdmin(): Promise<string> {
  const session = await auth();
  const email = session?.user?.email?.toLowerCase();
  if (!email) redirect("/signin");                                     // not signed in: no error to show
  if (!(await isAllowed(email))) redirect("/signin?error=AccessDenied"); // signed in, but taken off the list
  return email;
}
