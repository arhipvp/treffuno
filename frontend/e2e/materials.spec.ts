import { expect } from "@playwright/test";
import { request as rawRequest } from "node:http";
import { test } from "./fixtures";
import { person, write } from "./actors";
import { discussionCopy } from "../src/lib/discussion-copy";
import { materialsCopy } from "../src/lib/materials-copy";

// Synthetic 64 × 48 HEIC with EXIF orientation 6 and a test author field.
const heic = Buffer.from(
  "AAAAHGZ0eXBoZWljAAAAAG1pZjFoZWljbWlhZgAAAchtZXRhAAAAAAAAACFoZGxyAAAAAAAAAABwaWN0AAAAAAAAAAAAAAAAAAAAADRpbG9jAAAAAERAAAIAAQAAAAAB7AABAAAAAAAAABwAAgAAAAACCAABAAAAAAAAAEgAAAA4aWluZgAAAAAAAgAAABVpbmZlAgAAAAABAABodmMxAAAAABVpbmZlAgAAAQACAABFeGlmAAAAAA5waXRtAAAAAAABAAABB2lwcnAAAADmaXBjbwAAAHZodmNDAQNwAAAAkAAAAAAAHvAA/P34+AAADwNgAAEAGEABDAH//wNwAAADAJAAAAMAAAMAHroCQGEAAQAqQgEBA3AAAAMAkAAAAwAAAwAeoCCBBZbq5Ka5uAhoMCAAAAMDIAAAAwAhYgABAAZEAcFzwIkAAAATY29scm5jbHgAAQANAAaAAAAAFGlzcGUAAAAAAAAAQAAAAEAAAAAoY2xhcAAAAEAAAAABAAAAMAAAAAEAAAAAAAAAAv////AAAAACAAAAEHBpeGkAAAAAAwgICAAAAAlpcm90AwAAABlpcG1hAAAAAAAAAAEAAQaBAgMFhIYAAAAaaXJlZgAAAAAAAAAOY2RzYwACAAEAAQAAAGxtZGF0AAAAGCgBrxOA+BDhp//8TSj/yXV/0UXvzopDPgAAAAZFeGlmAABNTQAqAAAACAACARIAAwAAAAEABgAAATsAAgAAABcAAAAmAAAAAFN5bnRoZXRpYyBwaG90b2dyYXBoZXIAAA==",
  "base64",
);

test("binary uploads require a positive Content-Length through the gateway", async ({context, request}, info) => {
  const origin = process.env.BASE_URL ?? "http://localhost:18090";
  const suffix = Date.now().toString(36) + info.project.name[0] + "len";
  const account = await person(context, request, "en", suffix, "Upload headers");
  const reserved = await write(context.request, "/me/avatar/uploads", {
    context_type: "account_avatar", context_id: account.id, binding_kind: "account_avatar",
    display_name: "sample.heic", mime: "image/heic", byte_size: 1,
  });
  const path = "/api/v1/attachments/" + reserved.body.id;
  const csrf = await context.request.get("/api/v1/auth/csrf");
  const headers = {
    Cookie: (await context.cookies()).map(cookie => cookie.name + "=" + cookie.value).join("; "),
    Origin: origin, "X-CSRFToken": (await csrf.json()).csrf_token,
    "Content-Type": "application/octet-stream", "X-Content-SHA256": "0".repeat(64),
    "If-Match": reserved.etag, "Idempotency-Key": crypto.randomUUID(),
  };
  for (const framing of [
    {"Content-Length": "0"},
    {"Transfer-Encoding": "chunked"},
  ]) {
    const status = await new Promise<number | undefined>((resolve, reject) => {
      const socket = rawRequest(origin + path + "/content", {method:"PUT", headers:{...headers, ...framing}}, res => {
        res.resume();
        res.on("end", () => resolve(res.statusCode));
      });
      socket.on("error", reject);
      socket.end();
    });
    expect(status).toBe(422);
  }
  expect((await (await context.request.get(path)).json()).state).toBe("reserved");
});

for (const locale of ["de", "en"] as const) test("media journey " + locale, async ({page, context, browser, request}, info) => {
  test.setTimeout(240_000);
  const t = materialsCopy(locale);
  const chat = discussionCopy(locale);
  const origin = process.env.BASE_URL ?? "http://localhost:18090";
  const suffix = Date.now().toString(36) + locale + info.project.name[0] + "m";
  const other = await browser.newContext({baseURL:origin, viewport:page.viewportSize() ?? undefined});
  try {
    await person(context, request, locale, suffix + "a", "Album owner");
    const member = await person(other, request, locale, suffix + "b", "Album member");
    const created = await write(context.request, "/events", {title:"S06 " + suffix, timezone:"Europe/Berlin"});
    const root = "/events/" + created.body.id;
    const url = "/" + locale + root;
    await write(context.request, root + "/open", {}, "POST", created.etag);
    await write(context.request, root + "/invitations", {
      purpose:"participation", requested_role:"participant", target_account_id:member.id,
    });
    const invite = await other.request.get("/api/v1" + root + "/participation");
    const accepted = await write(other.request, root + "/participation", {response:"yes"}, "POST", invite.headers().etag);
    await page.goto(url + "/chat");
    await page.getByLabel(t.choose, {exact:true}).setInputFiles({
      name:"meeting-notes.txt", mimeType:"text/plain", buffer:Buffer.from("Synthetic meeting notes"),
    });
    await expect(page.getByRole("status").filter({hasText:t.ready})).toBeVisible({timeout:90000});
    await page.getByRole("button", {name:chat.send, exact:true}).press("Enter");
    const note = page.getByRole("link", {name:"meeting-notes.txt"});
    await expect(note).toBeVisible();
    const noteUrl = (await note.getAttribute("href"))!;
    const downloaded = await other.request.get(noteUrl);
    expect(downloaded.status()).toBe(200);
    expect(downloaded.headers()["cache-control"]).toContain("no-store");
    expect(await downloaded.text()).toBe("Synthetic meeting notes");

    const self = await context.request.get("/api/v1" + root + "/participation");
    const owner = (await self.json()).id;
    const cost = await write(context.request, root + "/costs", {
      title:"Synthetic receipt expense",
      expense:{payer_member_id:owner, amount_cents:1800, occurred_on:"2026-11-12",
        split:{method:"equal", shares:[{member_id:owner}, {member_id:accepted.body.id}]}},
    });
    await page.goto(url + "/costs/" + cost.body.id);
    const costCard = page.getByRole("article").filter({
      has: page.getByRole("heading", {name:"Synthetic receipt expense", exact:true}),
    });
    await costCard.getByLabel(t.choose, {exact:true}).setInputFiles({
      name:"test-receipt.txt", mimeType:"text/plain", buffer:Buffer.from("Synthetic receipt"),
    });
    const saveReceipt = costCard.getByRole("button", {name:t.save, exact:true});
    await expect(saveReceipt).toBeEnabled({timeout:90000});
    await saveReceipt.press("Enter");
    const receipt = page.getByRole("link", {name:"test-receipt.txt", exact:true});
    await expect(receipt).toBeVisible();
    const receiptUrl = (await receipt.getAttribute("href"))!;
    expect((await other.request.get(receiptUrl)).status()).toBe(200);

    await page.getByRole("link", {name:t.album, exact:true}).click();
    const album = page.locator(".media-album");
    for (const caption of ["First photo", "Second photo"]) {
      await album.getByLabel(t.choose, {exact:true}).setInputFiles({
        name:"garden.heic", mimeType:"image/heic", buffer:heic,
      });
      await page.getByLabel(t.caption, {exact:true}).fill(caption);
      const add = page.getByRole("button", {name:t.add, exact:true});
      await expect(add).toBeEnabled({timeout:90000});
      await add.press("Enter");
      await expect(page.getByRole("button", {name:caption, exact:true})).toBeVisible();
    }
    const first = page.locator(".media-grid article").first();
    await first.getByRole("button", {name:t.down, exact:true}).press("Enter");
    await page.getByRole("button", {name:t.order, exact:true}).press("Enter");
    await expect(page.getByRole("button", {name:t.order, exact:true})).toHaveCount(0);
    await expect(first.getByRole("button", {name:"Second photo", exact:true})).toBeVisible();
    await first.getByRole("button", {name:"Second photo", exact:true}).press("Enter");
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    const image = dialog.getByRole("img");
    await expect.poll(() => image.evaluate(element => (element as HTMLImageElement).naturalWidth)).toBe(48);
    const photoUrl = (await image.getAttribute("src"))!;
    await page.keyboard.press("Escape");
    expect((await other.request.get(photoUrl)).status()).toBe(200);
    const saved = await other.request.get(photoUrl + "?download=1");
    expect(saved.headers()["content-disposition"]).toMatch(/^attachment/);
    await write(context.request, root + "/members/" + accepted.body.id, {reason:"Synthetic exclusion"}, "DELETE", accepted.etag);
    expect((await other.request.get(photoUrl)).status()).toBe(404);
    expect((await other.request.get(noteUrl)).status()).toBe(404);
    expect((await other.request.get(receiptUrl)).status()).toBe(200);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({path:info.outputPath("album-" + locale + ".png"), fullPage:true});
    await album.getByRole("button", {
      name:locale==="de"?"Daten exportieren · ZIP":"Export data · ZIP",exact:true,
    }).press("Enter");
    await page.getByRole("link",{name:locale==="de"?"Exportverlauf":"Export history",exact:true}).click();
    const start=page.getByRole("button",{name:locale==="de"?"Herunterladen":"Download",exact:true});
    await expect(start).toBeVisible({timeout:40_000});
    const download=page.waitForEvent("download");
    await start.press("Enter");
    expect((await download).suggestedFilename()).toBe("treffuno-photos.zip");

  } finally {
    await other.close();
  }
});
