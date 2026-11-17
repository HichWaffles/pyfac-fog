// A 303 back to a page of this site. The Location stays relative: behind the container's proxy, request.url carries
// the address the server listens on (0.0.0.0:3200), not the one the browser used, so an absolute URL built from it
// sends people nowhere.
export const seeOther = (path: string) => new Response(null, { status: 303, headers: { Location: path } });
