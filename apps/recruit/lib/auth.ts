import "server-only";
import NextAuth, { CredentialsSignin } from "next-auth";
import Credentials from "next-auth/providers/credentials";
import { redirect } from "next/navigation";
import { TooManyAttempts, verifyAccount } from "@/lib/fog-auth";
import { me, type Me } from "@/lib/retrieval";

// The fog's sign-in: a username and password (lib/fog-auth.ts), not Google. An account's identity is the email-style
// name an admin adds as a recruiter in the admin app (Recruiting). Who may sign in is pyfac-retrieval's answer, asked
// at sign-in and again on every page and request: those recruiters, and admins. A removed recruiter loses access at
// their next click. Sessions last 8 hours.

/** Too many wrong passwords: the sign-in page says to wait instead of "wrong password". */
class Locked extends CredentialsSignin {
  code = "locked";
}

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
  session: { strategy: "jwt", maxAge: 8 * 60 * 60 },
  pages: { signIn: "/signin", error: "/signin" },
  callbacks: {
    // Only accounts the retrieval service knows get a session at all (it records the sign-in). No sponsor email
    // domain joins anyone here: that came with Google's verified Workspace domain, which an account doesn't have.
    async signIn({ user }) {
      if (!user?.email) return false;
      try {
        return Boolean(await me(user.email.trim().toLowerCase(), true, ""));
      } catch (err) {
        console.error("[recruit] sign-in check failed", err);
        return false;
      }
    },
  },
});

/** Every page and request starts here: the signed-in recruiter (or admin), still allowed. */
export async function requireRecruiter(): Promise<Me> {
  const session = await auth();
  const email = session?.user?.email?.toLowerCase();
  if (!email) redirect("/signin");
  const who = await me(email);         // can't answer: the error page (try again), not "access denied"
  if (!who) redirect("/signin?error=AccessDenied");
  return who;
}
