import { AuthError, CredentialsSignin } from "next-auth";
import { redirect } from "next/navigation";
import { glass } from "@/components/ui";
import { auth, isAllowed, signIn } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function SignIn({ searchParams }: { searchParams: Promise<{ error?: string }> }) {
  const { error } = await searchParams;
  const session = await auth();
  if (session?.user?.email && (await isAllowed(session.user.email))) redirect("/");

  async function login(formData: FormData) {
    "use server";
    try {
      await signIn("credentials", {
        username: String(formData.get("username") ?? ""),
        password: String(formData.get("password") ?? ""),
        redirectTo: "/",
      });
    } catch (err) {
      // A successful sign-in redirects by throwing too: only Auth.js's own errors become a message here.
      if (err instanceof AuthError) {
        const reason =
          err.type === "AccessDenied"
            ? "AccessDenied"
            : err instanceof CredentialsSignin && err.code === "locked"
              ? "Locked"
              : "CredentialsSignin";
        redirect(`/signin?error=${reason}`);
      }
      throw err;
    }
  }

  return (
    <main className="grid min-h-dvh place-items-center px-4">
      <div className="w-full max-w-sm rounded-2xl p-8" style={glass(0.05, 18)}>
        <div className="flex items-baseline gap-3">
          <span className="text-xl font-medium text-blue-50" style={{ fontFamily: "var(--font-space-grotesk)" }}>
            PYFAC 12
          </span>
          <span className="text-sm uppercase tracking-[0.2em] text-cyan-300/80">Admin</span>
        </div>
        <h1 className="mt-6 text-2xl font-light text-blue-50">Sign in</h1>
        <p className="mt-2 text-sm leading-6 text-[var(--muted)]">
          With the username and password the host gave you. Your account must be on the admin list.
        </p>
        {error && (
          <p
            role="alert"
            className="mt-4 rounded-lg border border-rose-300/20 bg-rose-300/5 px-3 py-2 text-sm text-rose-100"
          >
            {error === "AccessDenied"
              ? "This account is not on the admin list. Ask an admin to add it."
              : error === "Locked"
                ? "Too many wrong passwords. Wait a few minutes, then try again."
                : error === "CredentialsSignin"
                  ? "Wrong username or password."
                  : "Sign-in did not complete. Try again."}
          </p>
        )}
        <form action={login} className="mt-6 space-y-4">
          <label className="block text-sm text-[var(--muted)]">
            Username
            <input
              name="username"
              required
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              maxLength={40}
              className="mt-1.5 h-11 w-full rounded-lg border border-white/10 bg-white/5 px-3 text-blue-50 outline-none focus:border-cyan-300/50"
            />
          </label>
          <label className="block text-sm text-[var(--muted)]">
            Password
            <input
              name="password"
              type="password"
              required
              autoComplete="current-password"
              maxLength={256}
              className="mt-1.5 h-11 w-full rounded-lg border border-white/10 bg-white/5 px-3 text-blue-50 outline-none focus:border-cyan-300/50"
            />
          </label>
          <button
            type="submit"
            className="h-11 w-full cursor-pointer rounded-lg bg-white/10 text-blue-50 transition-colors hover:bg-white/15"
          >
            Sign in
          </button>
        </form>
      </div>
    </main>
  );
}
