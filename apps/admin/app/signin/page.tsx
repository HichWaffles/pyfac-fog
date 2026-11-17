import { redirect } from "next/navigation";
import { glass } from "@/components/ui";
import { auth, isAllowed, signIn } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function SignIn({ searchParams }: { searchParams: Promise<{ error?: string }> }) {
  const { error } = await searchParams;
  const session = await auth();
  if (session?.user?.email && (await isAllowed(session.user.email))) redirect("/");

  async function google() {
    "use server";
    await signIn("google", { redirectTo: "/" });
  }

  return (
    <main className="grid min-h-dvh place-items-center px-4">
      <div className="w-full max-w-sm rounded-2xl p-8" style={glass(0.05, 18)}>
        <div className="flex items-baseline gap-3">
          <span className="text-xl font-medium text-blue-50" style={{ fontFamily: "var(--font-space-grotesk)" }}>PYFAC 12</span>
          <span className="text-sm uppercase tracking-[0.2em] text-cyan-300/80">Admin</span>
        </div>
        <h1 className="mt-6 text-2xl font-light text-blue-50">Sign in</h1>
        <p className="mt-2 text-sm leading-6 text-[var(--muted)]">For the people looking after the resume pipeline. Your Google email must be on the admin list.</p>
        {error && (
          <p role="alert" className="mt-4 rounded-lg border border-rose-300/20 bg-rose-300/5 px-3 py-2 text-sm text-rose-100">
            {error === "AccessDenied" ? "This Google account is not on the admin list. Ask an admin to add it." : "Sign-in did not complete. Try again."}
          </p>
        )}
        <form action={google} className="mt-6">
          <button type="submit" className="h-11 w-full cursor-pointer rounded-lg bg-white/10 text-blue-50 transition-colors hover:bg-white/15">
            Continue with Google
          </button>
        </form>
      </div>
    </main>
  );
}
