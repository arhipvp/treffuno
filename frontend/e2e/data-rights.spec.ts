import { expect } from "@playwright/test";
import { test } from "./fixtures";
import { person } from "./actors";
import { readFile } from "node:fs/promises";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

for (const locale of ["de", "en"] as const) test("account archive and deletion " + locale, async ({page, context, request}, info) => {
  test.setTimeout(120_000);
  const de=locale==="de";
  const suffix=Date.now().toString(36) + locale + info.project.name[0] + "x";
  const user=await person(context, request, locale, suffix, "Synthetic data rights");
  const composePath=fileURLToPath(new URL("../../compose.yaml",import.meta.url));
  const provisioning=[
    "from accounts.models import Account",
    "from data_rights.staff import provision",
    "from django.conf import settings",
    "assert settings.APP_ENV == 'test'",
    "user=Account.objects.get(pk="+JSON.stringify(user.id)+")",
    "user.is_staff=True",
    "user.save(update_fields=['is_staff'])",
    "print(provision(user, False)[1][0])",
  ].join("; ");
  const recovery=execFileSync("docker",[
    "compose","-p","treffuno-test","-f",composePath,"exec","-T","backend",
    "uv","run","--no-sync","python","manage.py","shell","-c",provisioning,
  ],{encoding:"utf8",timeout:30_000}).trim().split(/\r?\n/).at(-1)!;
  await page.goto("/"+locale+"/staff");
  await page.getByRole("combobox").selectOption("recovery");
  await page.getByLabel(de?"Wiederherstellungscode":"Recovery code", {exact:true}).fill(recovery);
  await page.getByRole("button",{name:de?"Bestätigen":"Verify",exact:true}).press("Enter");
  await expect(page.getByRole("heading",{name:de?"Datenbank":"Database",exact:true})).toBeVisible();

  const privacy="/"+locale+"/account/privacy";
  await page.goto(privacy);
  await expect(page.getByRole("heading", {name:de?"Datenschutz und Daten":"Privacy and data"})).toBeVisible();
  await page.getByRole("button", {name:de?"Daten exportieren · JSON":"Export data · JSON"}).press("Enter");
  const downloadButton=page.getByRole("button", {name:de?"Herunterladen":"Download",exact:true});
  await expect(downloadButton).toBeVisible({timeout:45_000});
  const download=page.waitForEvent("download");
  await downloadButton.press("Enter");
  const archive=await download;
  expect(archive.suggestedFilename()).toBe("treffuno-account.json");
  const data=JSON.parse(await readFile(await archive.path(),"utf-8"));
  expect(data.profile.id).toBe(user.id);
  expect(data.profile.password).toBeUndefined();

  await page.getByRole("button", {name:de?"Konto löschen":"Delete account",exact:true}).press("Enter");
  const dialog=page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByLabel(de?"Passwort":"Password").fill("River!Forest#Purple82");
  await dialog.getByRole("button", {name:de?"Löschung anfordern":"Request deletion",exact:true}).press("Enter");
  await expect(page).toHaveURL(/auth\/login/);
  expect((await context.request.get("/api/v1/me")).status()).toBe(401);
  await page.locator('input[name="email"]').fill("talk-"+suffix+"@example.invalid");
  await page.locator('input[name="password"]').fill("River!Forest#Purple82");
  await page.locator('input[name="password"]').press("Enter");
  await expect(page).toHaveURL(new RegExp(privacy+"$"));
  await expect(page.getByText(de?"Löschung vorgesehen bis":"Deletion due by")).toBeVisible();
  expect((await context.request.get("/api/v1/events")).status()).toBe(403);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:info.outputPath("privacy-" + locale + ".png")});
});
