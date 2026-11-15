import { expect } from "@playwright/test";
import { person } from "./actors";
import { test } from "./fixtures";
import { eventCopy } from "../src/lib/events-copy";

for (const locale of ["de", "en"] as const) {
  test("server-rendered guide and example " + locale, async ({browser,request}) => {
    const de = locale === "de";
    const path = "/" + locale;
    const alternate = de ? "en" : "de";
    const response = await request.get(path + "/help");
    expect(response.status()).toBe(200);
    const html = await response.text();
    expect(html).toContain(de ? "Als Gast zusagen" : "Respond as a guest");
    expect(html).toMatch(/name="robots" content="noindex, nofollow"/);
    expect((await request.get("/sitemap.xml")).status()).toBe(404);
    expect(await (await request.get("/robots.txt")).text()).toContain("Disallow: /");
    expect((await request.get(path + "/no-such-page")).status()).toBe(404);
    const noJs = await browser.newContext({javaScriptEnabled:false, baseURL: "http://localhost:18090"});
    try {
      const page = await noJs.newPage();
      await page.goto(path + "/example");
      await expect(page.getByRole("heading", {level:1})).toBeVisible();
      await expect(page.getByRole("table")).toBeVisible();
      await page.getByRole("link", {name:alternate.toUpperCase(), exact:true}).press("Enter");
      await expect(page).toHaveURL(new RegExp("/" + alternate + "/example$"));
    } finally {
      await noJs.close();
    }
  });

  test("optional measurement follows the displayed result " + locale, async ({page,context,request}, info) => {
    test.skip(process.env.ANALYTICS_ENABLED !== "1", "Use ops/verify.py for the synthetic measurement flag");
    test.setTimeout(120_000);
    const de = locale === "de";
    const t = eventCopy(locale);
    const path = "/" + locale;
    await person(context,request,locale,Date.now().toString(36) + locale + info.project.name[0] + "a","Measurement test");

    await page.goto(path + "/events");
    await expect(page.getByRole("heading",{name:t.events,exact:true})).toBeVisible();
    const optedOut = await (await context.request.get("/api/v1/me")).json();
    expect(optedOut.analytics_consent.enabled).toBe(false);

    await page.goto(path + "/account/privacy");
    await page.getByRole("button", {name:de ? "Nutzungsanalyse erlauben" : "Allow usage analytics"}).press("Enter");
    await expect(page.getByText(de ? "Zugestimmt" : "Opted in",{exact:true})).toBeVisible();
    const opened = page.waitForResponse(r=>r.url().endsWith("/measurement/flows"));
    await page.goto(path + "/events/new");
    expect((await opened).status()).toBe(201);
    const acknowledged = page.waitForResponse(r=>r.url().endsWith("/measurement/ack"));
    const name = "Shown synthetic event " + locale;
    await page.getByLabel(t.title,{exact:true}).fill(name);
    await page.getByRole("button", {name:t.save,exact:true}).press("Enter");
    await expect(page.getByRole("heading", {name,exact:true})).toBeVisible();
    expect((await acknowledged).status()).toBe(202);

    await page.goto(path + "/account/privacy");
    await page.getByRole("button", {name:de ? "Zustimmung widerrufen" : "Withdraw consent"}).press("Enter");
    await expect(page.getByText(de ? "Ausgeschaltet" : "Off",{exact:true})).toBeVisible();
  });
}
