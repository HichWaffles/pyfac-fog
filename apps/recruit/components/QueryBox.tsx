"use client";

import { useEffect, useRef, useState } from "react";
import { type Mark, MarksLayer, sameWords } from "@/components/Marks";

const TEXT = "text-lg leading-7";

/** The search, as a short brief rather than keywords: a text area that grows with what is typed (2 to 5 lines).
 * Enter searches; Shift+Enter starts a new line. The count shows what is left of the limit only near it. While it holds
 * the words that were read (`read`), how they were read is underlined on them (components/Marks.tsx). */
export default function QueryBox({
  defaultValue,
  max,
  read,
  marks = [],
}: {
  defaultValue: string;
  max: number;
  read?: string;
  marks?: Mark[];
}) {
  const [text, setText] = useState(defaultValue);
  const [box, setBox] = useState<{ top: number; width?: number }>({ top: 0 });
  const area = useRef<HTMLTextAreaElement>(null);
  const shown = marks.length > 0 && read !== undefined && sameWords(text, read);

  const measure = () => {
    const el = area.current;
    if (el) setBox({ top: el.scrollTop, width: el.clientWidth });
  };
  useEffect(() => {
    const el = area.current;
    if (!el || !shown) return;
    measure();
    const seen = new ResizeObserver(measure);
    seen.observe(el);
    return () => seen.disconnect();
  }, [shown]);

  return (
    <div className="relative min-w-0 flex-1">
      <label className="sr-only" htmlFor="q">
        Describe who you are looking for
      </label>
      {shown && <MarksLayer className={TEXT} marks={marks} scrollTop={box.top} text={text} width={box.width} />}
      <textarea
        className={`relative block max-h-[9.5rem] min-h-[3.75rem] w-full resize-none bg-transparent ${TEXT} text-ink outline-none [field-sizing:content] placeholder:text-ink-3/80`}
        defaultValue={defaultValue}
        id="q"
        maxLength={max}
        name="q"
        ref={area}
        rows={2}
        placeholder="Describe who you are looking for: final-year engineering students who built a Flutter app with Firebase, ideally in Sfax…"
        onChange={(e) => setText(e.target.value)}
        onScroll={measure}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            e.currentTarget.form?.requestSubmit();
          }
        }}
      />
      {text.length > max - 60 && (
        <span aria-live="polite" className="num absolute -bottom-5 right-0 text-xs text-ink-3">
          {max - text.length} left
        </span>
      )}
    </div>
  );
}
