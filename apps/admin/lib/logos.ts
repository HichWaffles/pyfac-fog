import "server-only";
import { randomUUID } from "node:crypto";
import type { TokenCredential } from "@azure/identity";
import { DataUnavailable } from "@/lib/data";

// Sponsor logos uploaded here go to the `sponsor-logos` container of the CV storage account (AZURE_STORAGE_ACCOUNT),
// kept apart from the CV containers. The admin app's identity has "Storage Blob Data Contributor" on that container
// only; the site serves the files at /logos/<name> (pyfac/app/logos/[file]/route.ts) with its own read-only role
// (infra/enable-sponsor-logos.sh). Every upload gets a new name, so a logo's URL never changes what it shows.

export const MAX_LOGO_BYTES = 3 * 1024 * 1024;
export type LogoKind = "png" | "jpg" | "webp" | "svg";

const CONTENT_TYPES: Record<LogoKind, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  webp: "image/webp",
  svg: "image/svg+xml",
};
const SITE_PATH = /^\/logos\/([0-9a-f-]{36}\.(?:png|jpg|webp|svg))$/;

/** What the file is, from its bytes (never its name or the browser's type), or null for anything else. */
export function logoKind(bytes: Buffer): LogoKind | null {
  if (bytes.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))) return "png";
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return "jpg";
  if (bytes.subarray(0, 4).toString("latin1") === "RIFF" && bytes.subarray(8, 12).toString("latin1") === "WEBP")
    return "webp";
  const head = bytes.subarray(0, 4096).toString("utf8").replace(/^﻿/, "");
  if (!bytes.includes(0) && /^\s*</.test(head) && /<svg[\s>]/i.test(head)) return "svg";
  return null;
}

let credential: TokenCredential | null = null;

async function blob(name: string): Promise<{ url: string; headers: Record<string, string> }> {
  const account = process.env.AZURE_STORAGE_ACCOUNT;
  if (!account) throw new DataUnavailable("AZURE_STORAGE_ACCOUNT is not set");
  if (!credential) {
    const { DefaultAzureCredential } = await import("@azure/identity");
    credential = new DefaultAzureCredential(); // the admin app's managed identity
  }
  const token = await credential.getToken("https://storage.azure.com/.default");
  if (!token) throw new DataUnavailable("no storage token for the admin app's identity");
  return {
    url: `https://${account}.blob.core.windows.net/sponsor-logos/${name}`,
    headers: {
      Authorization: `Bearer ${token.token}`,
      "x-ms-version": "2021-12-02",
      "x-ms-date": new Date().toUTCString(),
    },
  };
}

/** Stores a logo under a new name; returns its path on the site (/logos/<name>). */
export async function uploadLogo(bytes: Buffer, kind: LogoKind): Promise<string> {
  const name = `${randomUUID()}.${kind}`;
  const { url, headers } = await blob(name);
  const response = await fetch(url, {
    method: "PUT",
    headers: {
      ...headers,
      "x-ms-blob-type": "BlockBlob",
      "x-ms-blob-content-type": CONTENT_TYPES[kind],
      "Content-Type": CONTENT_TYPES[kind],
      "If-None-Match": "*",
    },
    body: new Uint8Array(bytes),
  });
  if (response.status === 403) {
    throw new DataUnavailable("the admin app may not store logos yet (infra/enable-sponsor-logos.sh)");
  }
  if (response.status !== 201) throw new DataUnavailable(`the logo was not stored (${response.status})`);
  return `/logos/${name}`;
}

/** Removes an uploaded logo the site no longer shows. Anything else (an https URL, a file in the site's public folder)
 * is left alone. Best effort: a leftover file only costs a few kilobytes. */
export async function deleteLogo(path: string): Promise<void> {
  const match = path.match(SITE_PATH);
  if (!match) return;
  try {
    const { url, headers } = await blob(match[1]);
    await fetch(url, { method: "DELETE", headers });
  } catch {
    // kept: see above
  }
}
