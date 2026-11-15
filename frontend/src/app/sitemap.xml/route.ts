import { origin, publicationEnabled, publicRoutes, url } from "@/lib/public-site";

export const dynamic = "force-dynamic";

export function GET() {
  if (!publicationEnabled()) return new Response(null, {status: 404, headers: {"X-Robots-Tag": "noindex", "Cache-Control": "no-store"}});
  const entries = publicRoutes.flatMap(route => (["de", "en"] as const).map(locale => "<url><loc>" + origin + url(locale,route) + "</loc></url>"));
  return new Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + entries.join("") + "</urlset>",
    {headers: {"Content-Type":"application/xml; charset=utf-8", "Cache-Control": "no-store"}});
}
