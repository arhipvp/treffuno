import { origin, publicationEnabled } from "@/lib/public-site";

export const dynamic = "force-dynamic";

export function GET() {
  const robots = publicationEnabled() ? "Allow: /\nSitemap: " + origin + "/sitemap.xml\n" : "Disallow: /\n";
  return new Response("User-agent: *\n" + robots, {headers: {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"}});
}
