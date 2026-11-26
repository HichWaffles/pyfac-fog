"use client";

import { useFormStatus } from "react-dom";
import { buttonPrimary } from "@/components/ui";

// While a search (or a ticked filter) is on its way, the page says so in place: the button turns into "Searching…"
// and the results dim under a veil, instead of the page sitting still until the answer lands. Both read the form's
// pending state (next/form navigates inside a transition, which useFormStatus follows).

const Spinner = () => (
  <svg
    aria-hidden
    className="h-[18px] w-[18px] animate-spin motion-reduce:animate-none"
    fill="none"
    viewBox="0 0 24 24"
  >
    <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity="0.3" strokeWidth="2.5" />
    <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeLinecap="round" strokeWidth="2.5" />
  </svg>
);

export function SearchButton() {
  const { pending } = useFormStatus();
  return (
    <button
      aria-disabled={pending}
      className={`${buttonPrimary} min-w-[8.5rem] shrink-0 justify-center ${pending ? "cursor-progress" : "cursor-pointer"}`}
      disabled={pending}
      type="submit"
    >
      {pending ? (
        <>
          <Spinner /> Searching…
        </>
      ) : (
        "Search"
      )}
    </button>
  );
}

/** The results, dimmed and marked busy while the next ones are on their way. */
export function Results({ children }: { children: React.ReactNode }) {
  const { pending } = useFormStatus();
  return (
    <div aria-busy={pending} className="relative">
      <div className={`transition-opacity duration-300 ${pending ? "opacity-40" : ""}`}>{children}</div>
      {pending && (
        <div className="absolute inset-x-0 top-0 z-10 flex justify-center pt-16" role="status">
          <span className="glass inline-flex items-center gap-2.5 rounded-xl px-4 py-2.5 text-[0.9375rem] font-semibold text-ink">
            <span className="text-accent">
              <Spinner />
            </span>{" "}
            Reading your search…
          </span>
        </div>
      )}
    </div>
  );
}
