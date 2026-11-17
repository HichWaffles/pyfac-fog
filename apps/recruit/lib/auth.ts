import "server-only";
import NextAuth from "next-auth";
import Google from "next-auth/providers/google";
import { redirect } from "next/navigation";
import { me, type Me } from "@/lib/retrieval";

// Google sign-in. Who may sign in is pyfac-retrieval's answer, asked at sign-in and again on every page and request:
// recruiters an admin added in the admin app (Recruiting), those whose email domain a sponsor allows (joining at their
// first sign-in), and admins. A removed recruiter loses access at their next click. Sessions last 8 hours.

export const { auth, handlers, signIn, signOut } = NextAuth({
  providers: [Google({ clientId: process.env.AUTH_GOOGLE_ID, clientSecret: process.env.AUTH_GOOGLE_SECRET })],
  secret: process.env.AUTH_SECRET,
  session: { strategy: "jwt", maxAge: 8 * 60 * 60 },
  pages: { signIn: "/signin", error: "/signin" },
  callbacks: {
    // Only verified Google emails the retrieval service knows get a session at all (it records the sign-in).
    async signIn({ profile }) {
      if (profile?.email_verified !== true || !profile.email) return false;
      try {
        const hd = typeof profile.hd === "string" ? profile.hd : "";   // set only for Google Workspace accounts
        return Boolean(await me(profile.email.trim().toLowerCase(), true, hd));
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
