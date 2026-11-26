"use client";

import axios from "axios";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

const mb = (n: number) => (n / 1024 / 1024).toFixed(n < 10 * 1024 * 1024 ? 1 : 0);

/** How far a file is on its way: the form named `formId` is sent by axios, which reports its upload progress, then
 * the page goes where the route's answer sends it (?sent, ?error=…), as the plain post does. A pasted posting is
 * small and goes as before. Without JavaScript the form posts itself, as before. */
export default function UploadProgress({ formId }: { formId: string }) {
  const router = useRouter();
  const [sent, setSent] = useState<{ loaded: number; total: number } | null>(null);

  useEffect(() => {
    const form = document.getElementById(formId) as HTMLFormElement | null;
    if (!form) return;
    const onSubmit = async (e: SubmitEvent) => {
      const data = new FormData(form);
      const file = data.get("file");
      if (!(file instanceof File) || file.size === 0) return;
      e.preventDefault();
      setSent({ loaded: 0, total: file.size });
      try {
        const res = await axios.post(form.action, data, {
          onUploadProgress: (p) => setSent({ loaded: p.loaded, total: p.total ?? file.size }),
        });
        const where = new URL((res.request as XMLHttpRequest).responseURL || "/offers?sent=1", window.location.href);
        router.replace(`${where.pathname}${where.search}`);
      } catch {
        router.replace("/offers?error=unavailable");
      }
      router.refresh();
      setSent(null);
    };
    form.addEventListener("submit", onSubmit);
    return () => form.removeEventListener("submit", onSubmit);
  }, [formId, router]);

  if (!sent) return null;
  const share = sent.total ? Math.min(1, sent.loaded / sent.total) : 0;
  const done = share >= 1;
  return (
    <div aria-live="polite" className="grid gap-1.5 md:col-span-2" role="status">
      <div
        aria-label="Upload"
        aria-valuemax={100}
        aria-valuemin={0}
        aria-valuenow={Math.round(share * 100)}
        className="h-1.5 overflow-hidden rounded-full bg-accent-soft"
        role="progressbar"
      >
        <div
          className={`h-full rounded-full bg-accent transition-[width] duration-200 ${done ? "animate-pulse motion-reduce:animate-none" : ""}`}
          style={{ width: `${share * 100}%` }}
        />
      </div>
      <p className="num text-sm text-ink-2">
        {done
          ? "Uploaded. Handing it over to be read…"
          : `Uploading ${Math.round(share * 100)} % · ${mb(sent.loaded)} of ${mb(sent.total)} MB`}
      </p>
    </div>
  );
}
