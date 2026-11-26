"use client";

/** A submit button that asks first: for actions that are hard to undo (revoking a laptop, removing an admin). */
export default function ConfirmButton({ question, children }: { question: string; children: React.ReactNode }) {
  return (
    <button
      type="submit"
      onClick={(e) => {
        if (!window.confirm(question)) e.preventDefault();
      }}
      className="cursor-pointer rounded-md border border-rose-300/20 px-2.5 py-1 text-sm text-rose-100 hover:bg-rose-300/10"
    >
      {children}
    </button>
  );
}
