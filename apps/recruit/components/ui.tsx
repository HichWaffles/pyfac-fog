import type { ReactNode, SVGProps } from "react";

// The recruiting site's pieces: the PYFAC site's glass in daylight (app/globals.css `.glass`). One accent, royal blue,
// for what acts or matches; everything else is navy at three strengths.

export const buttonPrimary =
  "inline-flex h-11 items-center gap-2 rounded-xl bg-accent px-4 text-[0.9375rem] font-semibold text-white " +
  "shadow-[inset_0_1px_0_rgb(255_255_255/0.2),0_10px_24px_-12px_rgb(29_78_216/0.7)] transition-[background-color,transform] " +
  "duration-300 hover:-translate-y-px hover:bg-[var(--accent-hover)] active:translate-y-0";

export const buttonQuiet =
  "glass inline-flex h-11 items-center gap-2 rounded-xl px-4 text-[0.9375rem] font-semibold text-ink transition-transform " +
  "duration-300 hover:-translate-y-px";

/** A glass panel with a caps label: the student page's blocks. */
export function Section({
  title,
  aside,
  children,
  className = "",
  i = 0,
}: {
  title: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
  i?: number;
}) {
  return (
    <section className={`glass rise rounded-2xl p-5 sm:p-6 ${className}`} style={{ ["--i" as string]: i }}>
      <div className="mb-4 flex items-baseline justify-between gap-3">
        <h2 className="caption">{title}</h2>
        {aside && <span className="num text-sm text-ink-3">{aside}</span>}
      </div>
      {children}
    </section>
  );
}

const icon = (path: ReactNode) =>
  function Icon(props: SVGProps<SVGSVGElement>) {
    return (
      <svg
        aria-hidden
        fill="none"
        height="18"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="1.8"
        viewBox="0 0 24 24"
        width="18"
        {...props}
      >
        {path}
      </svg>
    );
  };

export const DownloadIcon = icon(<path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19h14" />);
export const OpenIcon = icon(
  <>
    <path d="M14 4h6v6" />
    <path d="M20 4 11 13" />
    <path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />
  </>,
);
export const ChevronIcon = icon(<path d="m9 6 6 6-6 6" />);
export const BackIcon = icon(<path d="m15 6-6 6 6 6" />);
export const SearchIcon = icon(
  <>
    <circle cx="11" cy="11" r="6.5" />
    <path d="m20 20-4.2-4.2" />
  </>,
);
export const FilterIcon = icon(<path d="M4 6h16M7 12h10M10 18h4" />);
export const MailIcon = icon(
  <>
    <rect height="14" rx="1.5" width="18" x="3" y="5" />
    <path d="m3.5 6.5 8.5 6 8.5-6" />
  </>,
);
export const GlobeIcon = icon(
  <>
    <circle cx="12" cy="12" r="8.5" />
    <path d="M3.5 12h17M12 3.5c2.3 2.4 3.4 5.2 3.4 8.5s-1.1 6.1-3.4 8.5c-2.3-2.4-3.4-5.2-3.4-8.5S9.7 5.9 12 3.5" />
  </>,
);

// Brand marks (Simple Icons, CC0), filled in the text colour.
const mark = (d: string) =>
  function Mark(props: SVGProps<SVGSVGElement>) {
    return (
      <svg aria-hidden fill="currentColor" height="18" viewBox="0 0 24 24" width="18" {...props}>
        <path d={d} />
      </svg>
    );
  };

export const GitHubIcon = mark(
  "M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12",
);
export const LinkedInIcon = mark(
  "M20.45 20.45h-3.56v-5.57c0-1.33-.02-3.04-1.85-3.04-1.85 0-2.13 1.45-2.13 2.94v5.67H9.35V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.13 2.06 2.06 0 0 1 0 4.13zm1.78 13.02H3.56V9h3.56v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.73v20.54C0 23.23.79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.73V1.73C24 .77 23.2 0 22.22 0z",
);
