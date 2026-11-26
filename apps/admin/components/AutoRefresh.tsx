"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

// Each refresh reads the database (never the extractor, which stays asleep). Refreshing still stops after IDLE_MS
// without anyone using the page: a forgotten tab shouldn't keep querying all day.
const IDLE_MS = 10 * 60 * 1000;

/** Re-reads the page's server data every `seconds` while the tab is visible and someone is using it. */
export default function AutoRefresh({ seconds = 15, generatedAt }: { seconds?: number; generatedAt: string }) {
  const router = useRouter();
  const [now, setNow] = useState(() => Date.now());
  const [paused, setPaused] = useState(false);
  const lastActivity = useRef(0); // set on mount (below): no impure call during render

  useEffect(() => {
    const touch = () => {
      lastActivity.current = Date.now();
    };
    if (!lastActivity.current) touch();
    const events = ["pointermove", "keydown", "scroll", "focus"] as const;
    events.forEach((e) => window.addEventListener(e, touch, { passive: true }));
    const refresh = setInterval(() => {
      if (Date.now() - lastActivity.current > IDLE_MS) {
        setPaused(true);
        return;
      }
      if (!paused && document.visibilityState === "visible") router.refresh();
    }, seconds * 1000);
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => {
      events.forEach((e) => window.removeEventListener(e, touch));
      clearInterval(refresh);
      clearInterval(tick);
    };
  }, [router, seconds, paused]);

  if (paused) {
    return (
      <span className="inline-flex items-center gap-2">
        Paused after 10 min idle
        <button
          type="button"
          className="cursor-pointer rounded-md border border-white/10 px-2 py-0.5 text-blue-100 hover:bg-white/5"
          onClick={() => {
            lastActivity.current = Date.now();
            setPaused(false);
            router.refresh();
          }}
        >
          Resume
        </button>
      </span>
    );
  }
  const age = Math.max(0, Math.round((now - new Date(generatedAt).getTime()) / 1000));
  return (
    <span className="tabular" aria-live="off">
      Updated {age < 2 ? "just now" : `${age} s ago`} · every {seconds} s
    </span>
  );
}
