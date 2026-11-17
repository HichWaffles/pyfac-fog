"use client";

import { useEffect } from "react";

/** Filters apply as soon as one is ticked: the form named `formId` is sent on any checkbox change. Without
 * JavaScript, the Search button sends the same form. */
export default function AutoSubmit({ formId }: { formId: string }) {
  useEffect(() => {
    const form = document.getElementById(formId) as HTMLFormElement | null;
    if (!form) return;
    const onChange = (e: Event) => {
      const target = e.target as HTMLInputElement;
      if (target.type === "checkbox" && target.name) form.requestSubmit();
    };
    form.addEventListener("change", onChange);
    return () => form.removeEventListener("change", onChange);
  }, [formId]);
  return null;
}
