import "server-only";
import NextAuth, { CredentialsSignin } from "next-auth";
import Credentials from "next-auth/providers/credentials";
import { redirect } from "next/navigation";
import { TooManyAttempts, verifyAccount } from "@/lib/fog-auth";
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

/** Too many wrong passwords: the sign-in page says to wait instead of "wrong password". */
class Locked extends CredentialsSignin {
  code = "locked";
}

// The fog's sign-in: a username and password (lib/fog-auth.ts), not Google. An account's identity is the email-style
// name the admin list and the recruiters use, so who may sign in is decided exactly as before (isAllowed).
export const { auth, handlers, signIn, signOut } = NextAuth({
  providers: [
    Credentials({
      credentials: { username: { label: "Username" }, password: { label: "Password", type: "password" } },
      async authorize(credentials) {
        try {
          return await verifyAccount(credentials?.username, credentials?.password);
        } catch (err) {
          if (err instanceof TooManyAttempts) throw new Locked();
          console.error("[fog] sign-in check failed", err);
          return null;
        }
      },
    }),
  ],
  secret: process.env.AUTH_SECRET,
  session: { strategy: "jwt", maxAge: 8 * 60 * 60 },           // a working day, then sign in again
  pages: { signIn: "/signin", error: "/signin" },
  callbacks: {
    // Only accounts whose identity is on the allowlist get a session at all. Every attempt with a right password is
    // on record (admin_events); wrong passwords never reach here (the dashboard server counts those).
    async signIn({ user }) {
      const email = user?.email?.trim().toLowerCase() ?? "unknown";
      const allowed = await isAllowed(email);
      await audit(email, allowed ? "admin.signin" : "admin.signin_refused", null, allowed ? {} : { via: "password" });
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
