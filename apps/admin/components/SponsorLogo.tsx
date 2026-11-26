import type { Sponsor } from "@/lib/content";

const siteUrl = () => (process.env.SITE_URL || "https://pyfac.com").replace(/\/$/, "");

/** The sponsor's logo on the tile the site puts it on (light, or the site's dark glass). Decorative: its name is beside it. */
export default function SponsorLogo({
  sponsor,
  size = "sm",
}: {
  sponsor: Pick<Sponsor, "logo_url" | "logo_background">;
  size?: "sm" | "lg";
}) {
  const src = sponsor.logo_url.startsWith("/") ? `${siteUrl()}${sponsor.logo_url}` : sponsor.logo_url;
  const box = size === "lg" ? "h-16 w-28 p-2.5" : "h-10 w-16 p-1.5";
  return (
    <span
      aria-hidden
      className={`grid shrink-0 place-items-center overflow-hidden rounded-lg ${box} ${
        sponsor.logo_background === "light" ? "bg-slate-50" : "border border-white/10 bg-white/[0.04]"
      }`}
    >
      {/* eslint-disable-next-line @next/next/no-img-element -- logos live on the site (or another host) */}
      {src ? <img alt="" className="max-h-full max-w-full object-contain" src={src} /> : null}
    </span>
  );
}
