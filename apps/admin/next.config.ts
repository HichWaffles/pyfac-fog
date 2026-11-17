import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // A self-contained server (server.js + the modules it uses) for the container image (Dockerfile).
  output: "standalone",
  // The sponsor form sends its logo file with the rest (up to 3 MB, lib/logos.ts): room for it and the other fields.
  // proxy.ts (the origin check) makes Next buffer every request body, 10 MB by default and silently cut beyond: a PFE
  // book (up to 50 MB, app/api/sponsors/[id]/books) needs room.
  experimental: { serverActions: { bodySizeLimit: "4mb" }, proxyClientMaxBodySize: "52mb" },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Robots-Tag", value: "noindex, nofollow" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), browsing-topics=()" },
          { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" },
        ],
      },
    ];
  },
};

export default nextConfig;
