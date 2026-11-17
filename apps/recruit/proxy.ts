import { timingSafeEqual } from "node:crypto";
import { NextResponse, type NextRequest } from "next/server";

// Only traffic that came through our Cloudflare zone reaches the app: Cloudflare adds X-Origin-Secret to every request
// (a Transform Rule, DEPLOY.md step B5) and anything without it is refused, including requests to the bare
// *.azurecontainerapps.io address and through someone else's Cloudflare zone. Not IP-based, so changes to Cloudflare's
// IP ranges never matter. Without ORIGIN_SECRET (local development) nothing is checked.
export function proxy(request: NextRequest) {
  const expected = process.env.ORIGIN_SECRET;
  if (!expected) return NextResponse.next();
  const given = Buffer.from(request.headers.get("x-origin-secret") ?? "");
  const want = Buffer.from(expected);
  if (given.length !== want.length || !timingSafeEqual(given, want)) {
    return new NextResponse("Forbidden", { status: 403 });
  }
  return NextResponse.next();
}
