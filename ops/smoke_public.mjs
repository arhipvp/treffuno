import assert from "node:assert/strict";
import { spawn } from "node:child_process";

const server = spawn(process.execPath, ["server.js"], {
  cwd: "/app",
  env: {...process.env, APP_ENV:"production", TREFFUNO_PUBLICATION:"1", HOSTNAME:"127.0.0.1", PORT:"3000"},
});

const get = path => fetch("http://127.0.0.1:3000" + path, {redirect:"manual",signal:AbortSignal.timeout(3000)});

try {
  let started = false;
  for (let i=0;i<30;i++) {
    try {
      started = (await get("/de")).ok;
      if (started) break;
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 450));
  }
  assert(started, "Production Next server did not start");
  const origin = "https://treffuno.de";
  const routes = ["", "/help", "/example"];
  const titles = new Set();
  const expected = [];
  for (const path of routes) {
    for (const locale of ["de","en"]) {
      const location = "/" + locale + path;
      const response = await get(location + "?utm_campaign=test");
      const html = await response.text();
      assert.equal(response.status,200);
      assert.match(html,/<html[^>]+lang="(?:de|en)"/);
      assert(html.includes('rel="canonical" href="' + origin + location + '"'));
      assert(html.includes('hrefLang="de" href="' + origin + "/de" + path + '"'));
      assert(html.includes('hrefLang="en" href="' + origin + "/en" + path + '"'));
      assert(html.includes('hrefLang="x-default" href="' + origin + "/de" + path + '"'));
      assert.match(html,/<h1>[^<]+<\/h1>/);
      titles.add(html.match(/<title>([^<]+)<\/title>/)?.[1]);
      expected.push(origin + location);
    }
  }
  assert.equal(titles.size,6);
  const sitemap = await (await get("/sitemap.xml")).text();
  assert.deepEqual([...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map(match=>match[1]).sort(),expected.sort());
  assert.match(await (await get("/de/auth/register")).text(),/name="robots" content="noindex, nofollow"/);
  assert.equal((await get("/en/does-not-exist")).status,404);
  const slash = await get("/en/help/");
  assert.equal(slash.status,308);
  assert.equal(slash.headers.get("location"),"/en/help");
  process.stdout.write("Production public metadata, redirects and sitemap verified on isolated loopback.\n");
} finally {
  server.kill();
}
