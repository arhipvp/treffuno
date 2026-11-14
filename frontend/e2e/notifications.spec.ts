
import {expect, type APIRequestContext} from "@playwright/test";
import {test} from "./fixtures";
import {person, write} from "./actors";

const origin = process.env.BASE_URL ?? "http://localhost:18090";

type Mail = {ID:string; Subject:string; To:{Address:string}[]};
async function captured(request:APIRequestContext, address:string, subject:string) {
  let id = "";
  await expect.poll(async () => {
    const inbox = await (await request.get("/__dev/mail/api/v1/messages?limit=200")).json();
    id = (inbox.messages as Mail[]).find(row =>
      row.Subject.includes(subject) && row.To.some(item => item.Address === address),
    )?.ID ?? "";
    return !!id;
  }, {timeout:80000}).toBe(true);
  return await (await request.get("/__dev/mail/api/v1/message/" + id)).json();
}

for (const locale of ["de","en"] as const) test("notifications and guest calendar " + locale, async ({page,context,browser,request}, info) => {
  test.setTimeout(240000);
  const de = locale === "de";
  const suffix = Date.now().toString(36) + locale + info.project.name[0] + "n";
  const participant = await browser.newContext({baseURL:origin, viewport:page.viewportSize() ?? undefined});
  const guest = await browser.newContext({baseURL:origin, viewport:page.viewportSize() ?? undefined});
  try {
    await person(context, request, locale, suffix + "a", "Notice owner");
    const invitee = await person(participant, request, locale, suffix + "b", "Notice participant");
    const event = await write(context.request, "/events", {title:"S07 " + suffix, timezone:"Europe/Berlin"});
    const path = "/events/" + event.body.id;
    await write(context.request, path + "/open", {}, "POST", event.etag);
    const view = await participant.newPage();
    await view.goto("/" + locale + "/notifications");
    await expect(view.getByText(de ? "Keine Benachrichtigungen." : "No notifications.", {exact:true})).toBeVisible();
    await expect(view.getByText(de ? "Ungelesen · 0" : "Unread · 0", {exact:true})).toBeVisible();
    await write(context.request, path + "/invitations", {
      purpose:"participation", requested_role:"participant", target_account_id:invitee.id,
    });
    const inviteMail = await captured(request, "talk-" + suffix + "b@example.invalid",
      de ? "Einladung zu einer Veranstaltung" : "Event invitation");
    expect(inviteMail.Text).toContain(path);
    await expect(view.getByText(de ? "Ungelesen · 1" : "Unread · 1", {exact:true})).toBeVisible();
    const invitation = view.getByRole("link", {name:de ? "Einladung": "Invitation", exact:true});
    await expect(invitation).toBeVisible();
    const inviteLink = (await invitation.getAttribute("href"))!;
    await view.getByRole("checkbox", {name:de ? "Als gelesen markieren" : "Mark as read"}).press("Space");
    await view.getByRole("button", {name:de ? "Als gelesen markieren" : "Mark as read", exact:true}).press("Enter");
    await expect(view.getByText(de ? "Ungelesen · 0" : "Unread · 0", {exact:true})).toBeVisible();
    await view.goto(inviteLink);
    await view.getByRole("button", {name:de ? "Antwort speichern" : "Save response", exact:true}).press("Enter");
    await expect.poll(async () => (await (await participant.request.get("/api/v1"+path+"/participation")).json()).state).toBe("accepted");

    await view.goto("/" + locale + "/account/notifications");
    const calendarGroup = view.getByRole("group", {name:de ? "Kalenderdateien" : "Calendar files"});
    await calendarGroup.getByRole("checkbox", {name:de ? "E-Mail" : "Email", exact:true}).press("Space");
    await view.getByRole("button", {name:de ? "Speichern" : "Save", exact:true}).press("Enter");
    await expect(view.getByRole("status").filter({hasText:de ? "Gespeichert" : "Saved"})).toBeVisible();

    const invitationGuest = await write(context.request, path + "/invitations", {
      purpose:"participation", requested_role:"participant", guest_label:"Guest",
    });
    const joined = await guest.newPage();
    await joined.goto("/" + locale + "/i/" + invitationGuest.body.link.id + "#token=" + invitationGuest.body.link.token);
    await joined.getByRole("button", {name:de ? "Antwort speichern" : "Save response", exact:true}).press("Enter");
    const guestEmail = "guest-" + suffix + "@example.invalid";
    await joined.locator('input[name="email"]').fill(guestEmail);
    await joined.locator('input[name="calendar"]').press("Space");
    await joined.locator('input[name="consent"]').press("Space");
    await joined.getByRole("button", {name:de ? "Bestätigung anfordern" : "Request confirmation", exact:true}).press("Enter");
    const confirmation = await captured(request, guestEmail, de ? "Abonnement bestätigen" : "Confirm subscription");
    const verification = String(confirmation.Text).match(/http[^\s]+\/notifications\/verify#token=[A-Za-z0-9_-]+/)?.[0];
    expect(verification).toBeTruthy();
    await joined.goto(verification!);
    await joined.getByRole("button", {name:de ? "Abonnement bestätigen" : "Confirm subscription", exact:true}).press("Enter");
    await expect(joined.getByRole("status")).toContainText(de ? "Abonnement bestätigt" : "Subscription confirmed");

    const current = await context.request.get("/api/v1" + path);
    await write(context.request, path, {starts_local:"2027-11-01T10:00", ends_local:"2027-11-01T11:00"}, "PATCH", current.headers().etag);
    for (const address of [guestEmail, "talk-" + suffix + "b@example.invalid"]) {
      const notice = await captured(request, address, de ? "Kalendertermin" : "Calendar event");
      expect(notice.Attachments?.some((item:{FileName:string}) => item.FileName === "treffuno.ics")).toBe(true);
    }
    await view.goto("/" + locale + path);
    const download = view.getByRole("button", {name:de ? "Kalenderdatei herunterladen" : "Download calendar file"});
    const downloadEvent = view.waitForEvent("download");
    await download.press("Enter");
    expect((await downloadEvent).suggestedFilename()).toBe("treffuno.ics");
    const calendar = await participant.request.get("/api/v1" + path + "/calendar.ics");
    expect(await calendar.text()).toContain("DTSTART:20271101T090000Z");
    expect(await view.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await view.screenshot({path:info.outputPath("event-calendar.png"), animations:"disabled"});
    const beforeCancel = await context.request.get("/api/v1" + path);
    await write(context.request, path + "/cancel", {reason:"Synthetic cancellation"}, "POST", beforeCancel.headers().etag);
    const cancelled = await captured(request, guestEmail, de ? "Termin aufgehoben" : "Calendar entry cancelled");
    expect(cancelled.Attachments?.some((item:{FileName:string}) => item.FileName === "treffuno.ics")).toBe(true);
    const optout = String(cancelled.Text).match(/http[^\s]+\/notifications\/unsubscribe#token=[A-Za-z0-9_-]+/)?.[0];
    expect(optout).toBeTruthy();
    await joined.goto(optout!);
    await joined.getByRole("button", {name:de ? "Benachrichtigungen abbestellen" : "Unsubscribe from notifications", exact:true}).press("Enter");
    await expect(joined.getByRole("status").filter({hasText:de ? "Die Abbestellung wurde gespeichert." : "Your unsubscribe request was saved."})).toBeVisible();
    await view.reload();
    await expect(view.getByRole("heading", {name:"S07 " + suffix, exact:true})).toBeVisible();
    await expect(download).toHaveCount(0);
  } finally {
    await guest.close();
    await participant.close();
  }
});
