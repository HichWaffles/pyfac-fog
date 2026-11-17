import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // A self-contained server (server.js + the modules it uses) for the container image (Dockerfile).
  output: "standalone",
  // proxy.ts makes Next buffer every request body, 10 MB by default and silently cut beyond: a PFE book (up to 50 MB,
  // app/api/offers) needs room.
  experimental: { proxyClientMaxBodySize: "52mb" },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Robots-Tag", value: "noindex, nofollow" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
          // The CV preview is a frame of this site's own file route; nothing else may frame it.
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
          { key: "Content-Security-Policy", value: "frame-ancestors 'self'" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), browsing-topics=()" },
          { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" },
        ],
      },
    ];
  },
};

export default nextConfig;
