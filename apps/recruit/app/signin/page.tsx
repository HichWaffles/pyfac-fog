import { redirect } from "next/navigation";
import { auth, signIn } from "@/lib/auth";
import { me } from "@/lib/retrieval";

export const dynamic = "force-dynamic";

export default async function SignIn({ searchParams }: { searchParams: Promise<{ error?: string }> }) {
  const { error } = await searchParams;
  const session = await auth();
  const email = session?.user?.email?.toLowerCase();
  if (email && (await me(email).catch(() => null))) redirect("/");

  async function google() {
    "use server";
    await signIn("google", { redirectTo: "/" });
  }

  return (
    <main className="grid min-h-dvh place-items-center px-4 py-16">
      <div className="glass rise w-full max-w-md rounded-3xl p-8 sm:p-10">
        <div className="flex items-center gap-3">
          {/* eslint-disable-next-line @next/next/no-img-element -- a static SVG: nothing for next/image to optimise */}
          <img alt="PYFAC 12" className="h-9 w-auto" height={960} src="/brand/pf12-black-short.svg" width={4999} />
          <span className="caption">Talent</span>
        </div>
        <h1 className="display mt-8 text-3xl font-semibold leading-tight text-ink">Meet the students who shared their resume with you.</h1>
        <p className="mt-3 leading-relaxed text-ink-2">Sign in with the Google account the PYFAC team registered for your company.</p>
        {error && (
          <p className="mt-5 rounded-xl border border-[var(--rule-strong)] bg-accent-soft/60 px-4 py-3 text-[0.9375rem] text-ink" role="alert">
            {error === "AccessDenied"
              ? "This Google account has no access. Ask your PYFAC contact to add it."
              : "Sign-in did not complete. Try again."}
          </p>
        )}
        <form action={google} className="mt-8">
          <button className="glass inline-flex h-12 w-full cursor-pointer items-center justify-center gap-3 rounded-xl text-base font-semibold text-ink transition-transform duration-300 hover:-translate-y-px"
            type="submit">
            <svg aria-hidden height="18" viewBox="0 0 24 24" width="18">
              <path d="M21.6 12.2c0-.7-.1-1.4-.2-2H12v3.8h5.4a4.6 4.6 0 0 1-2 3v2.5h3.2c1.9-1.7 3-4.3 3-7.3z" fill="#4285F4" />
              <path d="M12 22c2.7 0 5-.9 6.6-2.4l-3.2-2.5c-.9.6-2 1-3.4 1-2.6 0-4.8-1.8-5.6-4.1H3.1v2.6A10 10 0 0 0 12 22z" fill="#34A853" />
              <path d="M6.4 14c-.2-.6-.3-1.3-.3-2s.1-1.4.3-2V7.4H3.1a10 10 0 0 0 0 9.2L6.4 14z" fill="#FBBC05" />
              <path d="M12 6c1.5 0 2.8.5 3.8 1.5l2.9-2.9A10 10 0 0 0 3.1 7.4L6.4 10C7.2 7.7 9.4 6 12 6z" fill="#EA4335" />
            </svg>
            Continue with Google
          </button>
        </form>
      </div>
    </main>
  );
}
