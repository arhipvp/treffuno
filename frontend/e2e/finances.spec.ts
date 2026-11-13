import { expect, type BrowserContext, type Locator, type Page } from "@playwright/test";
import { test } from "./fixtures";
import { person, write } from "./actors";
import { discussionCopy } from "../src/lib/discussion-copy";
import { financeCopy } from "../src/lib/finance-copy";
import type { Locale } from "../src/lib/i18n";

async function openDialog(page: Page, name: string, root: Page | Locator = page) {
  const trigger = root.getByRole("button", {name, exact: true});
  await trigger.focus();
  await trigger.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  return page.getByRole("dialog");
}

async function save(page: Page, locale: Locale) {
  const button = page.getByRole("dialog").getByRole("button", {name: financeCopy(locale).save, exact: true});
  await button.focus();
  await button.press("Enter");
  await expect(page.getByRole("dialog")).toHaveCount(0);
}

for (const locale of ["de", "en"] as const) test("finance journey " + locale, async ({page, context, browser, request}, info) => {
  test.setTimeout(240_000);
  page.setDefaultTimeout(15_000);
  const t = financeCopy(locale);
  const origin = process.env.BASE_URL ?? "http://localhost:18090";
  const suffix = Date.now().toString(36) + locale + info.project.name[0] + "f";
  const memberContext: BrowserContext = await browser.newContext({baseURL: origin, viewport: page.viewportSize() ?? undefined});
  try {
    await person(context, request, locale, suffix + "a", "Finance owner");
    const participant = await person(memberContext, request, locale, suffix + "b", "Finance participant");
    const created = await write(context.request, "/events", {title: "S05 " + suffix, timezone: "Europe/Berlin"});
    const id = created.body.id;
    const root = "/events/" + id;
    const url = "/" + locale + root;
    await write(context.request, root + "/open", {}, "POST", created.etag);
    await write(context.request, root + "/invitations", {
      purpose: "participation", requested_role: "participant", target_account_id: participant.id,
    });
    const membership = await memberContext.request.get("/api/v1" + root + "/participation");
    await write(memberContext.request, root + "/participation", {response: "yes"}, "POST", membership.headers().etag);
    const owner = (await (await context.request.get("/api/v1" + root + "/participation")).json()).id;

    await page.goto(url + "/costs");
    let dialog = await openDialog(page, t.create_group);
    await dialog.getByLabel(t.title, {exact: true}).fill("Food");
    await save(page, locale);
    await expect(page.getByRole("heading", {name: "Food", exact: true})).toBeVisible();
    dialog = await openDialog(page, t.create_plan);
    await dialog.getByLabel(t.title, {exact: true}).fill("Picnic supplies");
    await dialog.getByLabel(t.group, {exact: true}).selectOption({label: "Food"});
    await dialog.getByLabel(t.estimate, {exact: true}).fill(locale === "de" ? "25,00" : "25.00");
    await save(page, locale);
    await page.getByRole("link", {name: "Picnic supplies", exact: true}).click();
    await expect(page.getByRole("heading", {name: "Picnic supplies", exact: true})).toBeVisible();

    const comment = page.getByRole("textbox", {name: discussionCopy(locale).comment, exact: true});
    await comment.fill("Synthetic finance comment");
    await comment.press("Control+Enter");
    await expect(page.getByText("Synthetic finance comment", {exact: true})).toBeVisible();

    dialog = await openDialog(page, t.pay);
    await dialog.getByLabel(t.actual, {exact: true}).fill(locale === "de" ? "30,00" : "30.00");
    const splitPerson = dialog.getByRole("checkbox", {name: "Finance participant", exact: true});
    await splitPerson.focus();
    await splitPerson.press("Space");
    await expect(splitPerson).toBeChecked();
    await save(page, locale);
    const detail = new URL(page.url()).pathname;
    const costPath = detail.slice(3);
    const member = await memberContext.newPage();
    member.setDefaultTimeout(15_000);
    await member.goto(detail);
    await expect(member.getByText("Synthetic finance comment", {exact: true})).toBeVisible();
    await openDialog(member, t.approve);
    await save(member, locale);
    // Transfers can load before either source of recipient options.
    let releaseRecipients!: () => void;
    const recipients = new Promise<void>(resolve => { releaseRecipients = resolve; });
    await member.route("**/api/v1" + root + "/members", async route => {
      await recipients;
      await route.continue();
    });
    await member.route("**/api/v1" + root + "/balances", async route => {
      await recipients;
      await route.continue();
    });
    await member.goto(url + "/balances");
    const recordTransfer = member.getByRole("button", {name:t.record_transfer, exact:true});
    try {
      await expect(recordTransfer).toBeVisible();
      await expect(recordTransfer).toBeDisabled();
    } finally {
      releaseRecipients();
    }
    await expect(recordTransfer).toBeEnabled();
    dialog = await openDialog(member, t.record_transfer);
    await dialog.getByLabel(t.receiver, {exact: true}).selectOption(owner);
    await dialog.getByLabel(t.amount, {exact: true}).fill(locale === "de" ? "15,00" : "15.00");
    await save(member, locale);
    const transferLink = member.getByRole("link", {name: t.you + " → Finance owner", exact: true});
    await expect(transferLink).toBeVisible();
    const href = await transferLink.getAttribute("href");
    await page.goto(href!);
    await openDialog(page, t.confirm);
    await save(page, locale);
    await expect(page.getByRole("button", {name: t.request_correction})).toBeVisible();

    await page.goto(detail);
    const expenseCard = page.getByRole("article").filter({
      has: page.getByRole("heading", {name: "Picnic supplies", exact: true}),
    });
    dialog = await openDialog(page, t.edit, expenseCard);
    await dialog.getByLabel(t.note, {exact: true}).fill("Retained cost input");
    const current = await context.request.get("/api/v1" + costPath);
    await write(context.request, costPath, {note: "Concurrent cost edit"}, "PATCH", current.headers().etag);
    await dialog.getByRole("button", {name: t.save, exact: true}).press("Enter");
    await expect(dialog.getByRole("alert")).toContainText(t.conflict);
    await expect(dialog.getByLabel(t.note, {exact: true})).toHaveValue("Retained cost input");
    await dialog.getByRole("button", {name: t.reload, exact: true}).press("Enter");
    await expect(dialog.getByRole("status")).toContainText("Concurrent cost edit");
    await save(page, locale);
    await expect(page.getByText("Retained cost input", {exact: true})).toBeVisible();

    await member.goto(detail);
    await expect(member.getByRole("list", {name: t.shares})).toContainText("Finance owner");
    const policy = await context.request.get("/api/v1" + root + "/roles");
    const roles = await policy.json();
    const restricted = await write(context.request, root + "/roles", {
      coorganizer: roles.coorganizer,
      participant: {...roles.participant, "finances.view": "own"},
    }, "PUT", policy.headers().etag);
    await expect(member.getByRole("list", {name: t.shares})).toContainText(t.you);
    await expect(member.getByRole("list", {name: t.shares})).not.toContainText("Finance owner");
    await write(context.request, root + "/roles", {
      coorganizer: roles.coorganizer,
      participant: {...roles.participant, "finances.view": "none", "finances.create": false},
    }, "PUT", restricted.etag);
    await expect(member.getByRole("heading", {name: "Picnic supplies", exact: true})).toHaveCount(0);
    await member.getByRole("link", {name: t.statements, exact: true}).click();
    await member.getByRole("link", {name: "S05 " + suffix, exact: true}).click();
    await expect(member.getByRole("heading", {name: t.balances, exact: true})).toBeVisible();
    await expect(member.getByText(t.settled, {exact: false})).toBeVisible();
    await expect(member.getByRole("link", {name: "Picnic supplies", exact: true})).toBeVisible();
    const payer = (await (await memberContext.request.get("/api/v1" + root + "/participation")).json()).id;
    const recorded = await write(context.request, root + "/costs", {
      title: "Recorded for participant",
      expense: {payer_member_id: payer, occurred_on: "2026-11-13", amount_cents: 1000,
        split: {method: "equal", shares: [{member_id: payer}, {member_id: owner}]}},
    });
    await member.goto("/" + locale + "/account/finances/" + id + "/costs/" + recorded.body.id);
    dialog = await openDialog(member, t.confirm_payer);
    await expect(dialog.getByRole("list", {name: t.shares}).getByRole("listitem")).toHaveCount(2);
    await save(member, locale);
    await expect(member.getByRole("list", {name: t.shares}).getByRole("listitem")).toHaveCount(1);
    expect(await member.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await member.screenshot({path: info.outputPath("finance-statement-" + locale + ".png"), fullPage: true});
  } finally {
    await memberContext.close();
  }
});
