import { AuthError, CredentialsSignin } from "next-auth";
import { redirect } from "next/navigation";
import { auth, signIn } from "@/lib/auth";
import { me } from "@/lib/retrieval";

export const dynamic = "force-dynamic";

export default async function SignIn({ searchParams }: { searchParams: Promise<{ error?: string }> }) {
  const { error } = await searchParams;
  const session = await auth();
  const email = session?.user?.email?.toLowerCase();
  if (email && (await me(email).catch(() => null))) redirect("/");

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
    <main className="grid min-h-dvh place-items-center px-4 py-16">
      <div className="glass rise w-full max-w-md rounded-3xl p-8 sm:p-10">
        <div className="flex items-center gap-3">
          {/* eslint-disable-next-line @next/next/no-img-element -- a static SVG: nothing for next/image to optimise */}
          <img alt="PYFAC 12" className="h-9 w-auto" height={960} src="/brand/pf12-black-short.svg" width={4999} />
          <span className="caption">Talent</span>
        </div>
        <h1 className="display mt-8 text-3xl font-semibold leading-tight text-ink">
          Meet the students who shared their resume with you.
        </h1>
        <p className="mt-3 leading-relaxed text-ink-2">
          Sign in with the username and password the PYFAC team gave you.
        </p>
        {error && (
          <p
            className="mt-5 rounded-xl border border-[var(--rule-strong)] bg-accent-soft/60 px-4 py-3 text-[0.9375rem] text-ink"
            role="alert"
          >
            {error === "AccessDenied"
              ? "This account has no access. Ask your PYFAC contact to add it."
              : error === "Locked"
                ? "Too many wrong passwords. Wait a few minutes, then try again."
                : error === "CredentialsSignin"
                  ? "Wrong username or password."
                  : "Sign-in did not complete. Try again."}
          </p>
        )}
        <form action={login} className="mt-8 space-y-4">
          <label className="block text-[0.9375rem] text-ink-2">
            Username
            <input
              name="username"
              required
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              maxLength={40}
              className="glass mt-1.5 h-12 w-full rounded-xl px-4 text-base text-ink outline-none"
            />
          </label>
          <label className="block text-[0.9375rem] text-ink-2">
            Password
            <input
              name="password"
              type="password"
              required
              autoComplete="current-password"
              maxLength={256}
              className="glass mt-1.5 h-12 w-full rounded-xl px-4 text-base text-ink outline-none"
            />
          </label>
          <button
            className="glass inline-flex h-12 w-full cursor-pointer items-center justify-center rounded-xl text-base font-semibold text-ink transition-transform duration-300 hover:-translate-y-px"
            type="submit"
          >
            Sign in
          </button>
        </form>
      </div>
    </main>
  );
}
