"use client";

import { useRef, useState, type CSSProperties } from "react";
import { inputClass } from "@/components/fields";
import type { LogoBackground } from "@/lib/content";

// Above this mean brightness (relative luminance of the logo's visible pixels: 0 black, 1 white) a logo counts as
// light and goes on the site's dark glass. PYFAC 11's white logos measure 0.85–1.0, its colour ones 0.30 at most.
const LIGHT_LOGO = 0.5;
// A logo with at least this share of opaque pixels around its border brings its own background: the tile then
// matches that background, so it doesn't sit as a box on the other tile.
const OPAQUE_BORDER = 0.8;

const linear = (c: number) => (c <= 10.31475 ? c / 3294.6 : ((c / 255 + 0.055) / 1.055) ** 2.4); // sRGB 0–255 → linear

/** The tile a logo should sit on, from its pixels; null when they can't be read (another host without CORS). */
async function measure(src: string): Promise<LogoBackground | null> {
  try {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.src = src;
    await img.decode();
    const w0 = img.naturalWidth || 300,
      h0 = img.naturalHeight || 150; // an SVG without a size: the default box
    const scale = Math.min(1, 128 / Math.max(w0, h0));
    const w = Math.max(1, Math.round(w0 * scale)),
      h = Math.max(1, Math.round(h0 * scale));
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) return null;
    ctx.drawImage(img, 0, 0, w, h);
    const px = ctx.getImageData(0, 0, w, h).data; // throws when the image came without CORS
    let sum = 0,
      weight = 0,
      border = 0,
      borderOpaque = 0,
      borderSum = 0;
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const i = (y * w + x) * 4;
        const lum = 0.2126 * linear(px[i]) + 0.7152 * linear(px[i + 1]) + 0.0722 * linear(px[i + 2]);
        const alpha = px[i + 3] / 255;
        sum += lum * alpha;
        weight += alpha;
        if (x === 0 || y === 0 || x === w - 1 || y === h - 1) {
          border++;
          if (alpha > 0.9) {
            borderOpaque++;
            borderSum += lum;
          }
        }
      }
    }
    if (weight === 0) return null;
    if (borderOpaque / border >= OPAQUE_BORDER) return borderSum / borderOpaque > 0.5 ? "light" : "dark";
    return sum / weight > LIGHT_LOGO ? "dark" : "light";
  } catch {
    return null;
  }
}

const TILES: { value: LogoBackground; label: string; style: CSSProperties }[] = [
  {
    value: "light",
    label: "Light tile",
    style: { background: "rgba(248,250,252,.94)", boxShadow: "inset 0 0 0 1px rgba(147,197,253,.25)" },
  },
  {
    value: "dark",
    label: "Dark glass",
    style: { background: "rgba(255,255,255,.04)", boxShadow: "inset 0 0 0 1px rgba(255,255,255,.08)" },
  },
];

/**
 * The sponsor's logo: a file to upload or a URL, and the tile it sits on. Picking a file or changing the URL measures
 * the logo's brightness and chooses the tile; clicking the other tile overrides it. An existing sponsor keeps its
 * saved tile until its logo changes. The form remounts it when a save stores a new logo (an uploaded file's new path).
 */
export default function LogoField({
  siteUrl,
  url: savedUrl,
  background: savedBackground,
}: {
  siteUrl: string;
  url: string;
  background: LogoBackground;
}) {
  const [url, setUrl] = useState(savedUrl);
  const [filePreview, setFilePreview] = useState<string | null>(null);
  const [background, setBackground] = useState(savedBackground);
  const [note, setNote] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const urlTimer = useRef<ReturnType<typeof setTimeout>>(undefined);

  const resolve = (value: string) => (value.startsWith("/") ? `${siteUrl}${value}` : value);
  const src = filePreview ?? (/^(https?:\/\/\S+|\/[^/\s]\S*)$/.test(url) ? resolve(url) : null);

  async function detect(source: string) {
    setNote("Measuring…");
    const result = await measure(source);
    if (result) {
      setBackground(result);
      setNote(
        result === "dark"
          ? "A light logo: it goes on dark glass."
          : "A dark or colourful logo: it goes on a light tile.",
      );
    } else {
      setNote("This logo's brightness can't be read (its host doesn't allow it): pick the tile.");
    }
  }

  return (
    <div className="grid gap-4 sm:col-span-2 sm:grid-cols-2">
      <div className="flex flex-col gap-4">
        <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
          Logo file
          <input
            accept=".png,.jpg,.jpeg,.webp,.svg,image/png,image/jpeg,image/webp,image/svg+xml"
            className="text-sm text-blue-100 file:mr-3 file:h-10 file:cursor-pointer file:rounded-lg file:border-0 file:bg-white/10 file:px-4 file:text-blue-50 hover:file:bg-white/15"
            name="logo_file"
            ref={fileInput}
            type="file"
            onChange={(e) => {
              const file = e.target.files?.[0];
              const preview = file ? URL.createObjectURL(file) : null;
              setFilePreview((old) => {
                if (old) URL.revokeObjectURL(old);
                return preview;
              });
              if (preview) void detect(preview);
              else setNote(null);
            }}
          />
          <span className="text-xs text-blue-200/45">
            PNG, JPEG, WebP or SVG, up to 3 MB. Transparent backgrounds work best.
          </span>
        </label>
        <label className="flex flex-col gap-1.5 text-sm text-[var(--muted)]">
          {filePreview ? "Logo URL (replaced by the file on save)" : "Or a logo URL"}
          <input
            className={inputClass}
            disabled={Boolean(filePreview)}
            name="logo_url"
            value={url}
            onChange={(e) => {
              const value = e.target.value.trim();
              setUrl(e.target.value);
              clearTimeout(urlTimer.current);
              if (/^(https?:\/\/\S+|\/[^/\s]\S*)$/.test(value))
                urlTimer.current = setTimeout(() => void detect(resolve(value)), 600);
            }}
          />
          <span className="text-xs text-blue-200/45">An https:// URL, or a /path on the site.</span>
        </label>
      </div>
      <fieldset className="flex flex-col gap-1.5">
        <legend className="mb-1.5 text-sm text-[var(--muted)]">On the site</legend>
        <input name="logo_background" type="hidden" value={background} />
        <div className="grid grid-cols-2 gap-3">
          {TILES.map((tile) => {
            const chosen = background === tile.value;
            return (
              <button
                aria-pressed={chosen}
                className={`flex cursor-pointer flex-col gap-1.5 rounded-xl p-1.5 text-left transition-colors ${chosen ? "bg-blue-400/15 ring-1 ring-blue-300/60" : "hover:bg-white/5"}`}
                key={tile.value}
                onClick={() => {
                  setBackground(tile.value);
                  setNote(null);
                }}
                type="button"
              >
                <span className="flex h-24 items-center justify-center rounded-lg p-4" style={tile.style}>
                  {src ? (
                    // eslint-disable-next-line @next/next/no-img-element -- a local file or a logo on another host
                    <img alt="" className="max-h-full max-w-full object-contain" src={src} />
                  ) : (
                    <span className="text-xs text-slate-400">No logo yet</span>
                  )}
                </span>
                <span className={`px-1 text-xs ${chosen ? "text-blue-50" : "text-blue-200/50"}`}>
                  {tile.label}
                  {chosen ? " · shown" : ""}
                </span>
              </button>
            );
          })}
        </div>
        <p aria-live="polite" className="min-h-4 text-xs text-blue-200/45">
          {note}
        </p>
      </fieldset>
    </div>
  );
}
