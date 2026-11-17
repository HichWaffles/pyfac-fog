"use client";

import { startTransition, useActionState, type FormEvent } from "react";
import type { FormResult } from "@/app/content-actions";

/** useActionState for a form that keeps what was typed: a form's `action` prop resets its fields after every
 * submission (React 19), which would throw an admin's edits away whenever the server answers with an error. */
export function useKeptForm(
  action: (state: FormResult, form: FormData) => Promise<FormResult>,
  initial: FormResult,
) {
  const [state, dispatch, pending] = useActionState<FormResult, FormData>(action, initial);
  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    startTransition(() => dispatch(data));
  };
  return [state, onSubmit, pending] as const;
}
