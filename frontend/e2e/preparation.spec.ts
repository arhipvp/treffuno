import { expect, type Page, type BrowserContext, type APIRequestContext } from "@playwright/test";
import { test } from "./fixtures";
import type { Locale } from "../src/lib/i18n";
import { eventCopy } from "../src/lib/events-copy";
import { preparationCopy } from "../src/lib/preparation-copy";

const password="River!Forest#Purple82",origin=process.env.BASE_URL??"http://localhost:18090";
async function write(request:APIRequestContext,path:string,body:unknown={},method="POST",etag?:string) {
  const csrf=(await (await request.get("/api/v1/auth/csrf")).json()).csrf_token;
  const response=await request.fetch("/api/v1"+path,{method,data:body,headers:{Origin:origin,"X-CSRFToken":csrf,"Idempotency-Key":crypto.randomUUID(),...(etag?{"If-Match":etag}:{})}});
  expect(response.ok(),await response.text()).toBe(true);return {body:await response.json(),etag:response.headers().etag};
}
async function person(context:BrowserContext,mail:APIRequestContext,locale:Locale,suffix:string,name:string) {
  const email=`prep-${suffix}@example.invalid`,nickname="prep_"+suffix;
  await write(context.request,"/auth/register",{email,nickname,display_name:name,password,locale,adult_confirmed:true});
  let token="";
  await expect.poll(async()=>{
    const inbox=await (await mail.get("/__dev/mail/api/v1/messages")).json();
    for(const message of inbox.messages??[])if(message.To?.some((to:{Address:string})=>to.Address===email)){
      const detail=await (await mail.get("/__dev/mail/api/v1/message/"+message.ID)).json();token=String(detail.Text).match(/#token=([A-Za-z0-9_-]+)/)?.[1]??"";if(token)return true;
    }return false;
  },{timeout:60000}).toBe(true);
  await write(context.request,"/auth/verify-email",{token});
  return (await write(context.request,"/auth/login",{email,password})).body;
}
function card(page:Page,title:string){return page.locator(".preparation-card").filter({has:page.getByRole("heading",{name:title,exact:true})});}
async function confirm(page:Page,locale:Locale,reason?:string) {
  const dialog=page.getByRole("dialog");if(reason)await dialog.getByLabel(eventCopy(locale).reason,{exact:true}).fill(reason);
  await dialog.getByRole("button",{name:eventCopy(locale).confirm,exact:true}).click();await expect(dialog).toHaveCount(0);
}
async function save(page:Page,locale:Locale) {
  const dialog=page.getByRole("dialog");await dialog.getByRole("button",{name:eventCopy(locale).save,exact:true}).click();await expect(dialog).toHaveCount(0);
}
for(const locale of ["de","en"] as const)test(`preparation journey ${locale}`,async({page,context,request,browser},info)=>{
  test.setTimeout(240000);
  const p=preparationCopy(locale),t=eventCopy(locale),suffix=Date.now().toString(36)+locale+info.project.name[0],errors:string[]=[];
  page.on("pageerror",error=>errors.push(error.message));
  await person(context,request,locale,suffix+"o","Synthetic organizer");
  const memberContext=await browser.newContext({baseURL:origin,viewport:info.project.use.viewport}),memberPage=await memberContext.newPage();
  memberPage.on("pageerror",error=>errors.push(error.message));
  const memberAccount=await person(memberContext,request,locale,suffix+"m","Synthetic participant");
  await page.goto(`/${locale}/events/new`);await page.getByLabel(t.title,{exact:true}).fill("S03 gathering "+suffix);await page.getByLabel(t.title,{exact:true}).press("Enter");
  await expect(page).toHaveURL(new RegExp(`/${locale}/events/[a-f0-9-]+$`));
  const eventUrl=page.url(),eventId=eventUrl.split("/").at(-1)!,base="/events/"+eventId;
  await page.getByRole("button",{name:t.openPlanning,exact:true}).click();await expect(page.getByRole("button",{name:t.openPlanning,exact:true})).toHaveCount(0);
  const invitation=await write(context.request,base+"/invitations",{purpose:"participation",requested_role:"participant",target_account_id:memberAccount.id});
  await memberPage.goto(`/${locale}/events/${eventId}/invitation/${invitation.body.invitation.id}`);
  await memberPage.getByRole("button",{name:t.answer,exact:true}).click();
  await memberPage.getByRole("link",{name:t.overview+" →",exact:true}).click();
  await expect(memberPage).toHaveURL(eventUrl);

  await page.goto(eventUrl+"/preparation/polls");await page.getByRole("button",{name:p.create,exact:true}).click();
  let dialog=page.getByRole("dialog");await dialog.getByLabel(p.question,{exact:true}).fill("Choose our date");await dialog.getByLabel(p.kind,{exact:true}).selectOption("date");
  await dialog.getByLabel(p.option+" 1",{exact:true}).fill("May gathering");await dialog.getByLabel(t.start+" 1",{exact:true}).fill("2027-05-02T12:00");
  await dialog.getByLabel(p.option+" 2",{exact:true}).fill("June gathering");await dialog.getByLabel(t.start+" 2",{exact:true}).fill("2027-06-02T12:00");
  await save(page,locale);const poll=card(page,"Choose our date");
  await poll.getByRole("button",{name:p.openPoll,exact:true}).click();await confirm(page,locale);
  await poll.locator("input[name=option_id]").first().check();await poll.getByRole("button",{name:p.vote,exact:true}).click();await expect(poll.getByRole("status")).toContainText(t.saved);
  await poll.getByRole("button",{name:p.closePoll,exact:true}).click();await confirm(page,locale);await expect(poll).toContainText(p.pending);
  await poll.getByRole("button",{name:p.decide,exact:true}).click();await page.getByRole("dialog").getByLabel(p.option,{exact:true}).selectOption({label:"May gathering"});await confirm(page,locale);
  const before=await (await context.request.get("/api/v1"+base)).json();expect(before.starts_at).toBeNull();
  await poll.getByRole("button",{name:p.apply,exact:true}).click();await confirm(page,locale);
  expect((await (await context.request.get("/api/v1"+base)).json()).starts_at).toContain("2027-05-02");
  await page.screenshot({path:info.outputPath(`s03-${locale}-poll.png`),fullPage:true});

  await page.goto(eventUrl+"/preparation/program");await page.getByRole("button",{name:p.create,exact:true}).click();dialog=page.getByRole("dialog");
  await dialog.getByLabel(p.title,{exact:true}).fill("Welcome");await dialog.getByLabel(t.start,{exact:true}).fill("2027-05-02T13:00");await dialog.getByLabel(t.end,{exact:true}).fill("2027-05-02T14:00");
  let heldEventRead=false,releaseEventRead:()=>void=()=>{};
  const eventReadUrl=origin+"/api/v1"+base;
  await page.route(eventReadUrl,async route=>{
    if(route.request().method()==="GET"&&!heldEventRead){heldEventRead=true;await new Promise<void>(resolve=>{releaseEventRead=resolve;});}
    await route.continue();
  });
  try {
    await save(page,locale);await expect.poll(()=>heldEventRead).toBe(true);
    await page.getByRole("button",{name:p.shift,exact:true}).click();dialog=page.getByRole("dialog");await dialog.getByLabel(t.start,{exact:true}).fill("2027-05-03T12:00");
    await expect(dialog.getByLabel(t.start+" · Welcome",{exact:true})).toHaveValue("2027-05-03T13:00");await confirm(page,locale);
  } finally {releaseEventRead();await page.unrouteAll({behavior:"wait"});}
  const program=(await (await context.request.get("/api/v1"+base+"/program")).json()).items[0];expect(program.starts_at).toContain("2027-05-03");
  // A concurrent edit cannot erase the organizer's draft.
  await card(page,"Welcome").getByRole("button",{name:p.edit,exact:true}).click();dialog=page.getByRole("dialog");await dialog.getByLabel(p.title,{exact:true}).fill("My retained draft");
  await write(memberContext.request,base+"/program/"+program.id,{description:"Concurrent participant edit"},"PATCH",program.etag);
  await dialog.getByRole("button",{name:t.save,exact:true}).click();await expect(dialog.getByRole("alert")).toContainText(t.conflict);await expect(dialog.getByLabel(p.title,{exact:true})).toHaveValue("My retained draft");
  await dialog.getByRole("button",{name:t.overwrite,exact:true}).click();await expect(dialog.locator(".notice.warning")).toContainText(t.latest);await save(page,locale);await expect(card(page,"My retained draft")).toBeVisible();

  await page.goto(eventUrl+"/preparation/tasks");await page.getByRole("button",{name:p.create,exact:true}).click();await page.getByRole("dialog").getByLabel(p.title,{exact:true}).fill("Set the table");await save(page,locale);
  const task=card(page,"Set the table");await task.getByRole("button",{name:p.assign,exact:true}).click();await page.getByRole("dialog").getByLabel(p.assignee,{exact:true}).selectOption({label:"Synthetic participant"});await confirm(page,locale);
  await memberPage.goto(`/${locale}/events`);await expect(memberPage.getByRole("heading",{name:p.myDuties,exact:true})).toBeVisible();await expect(memberPage.getByText("Set the table",{exact:true})).toBeVisible();
  await memberPage.goto(eventUrl+"/preparation/tasks");const ownTask=card(memberPage,"Set the table");await ownTask.getByRole("button",{name:p.acceptTask,exact:true}).click();await confirm(memberPage,locale);
  await expect(ownTask).toContainText(` · ${p.accepted}`);
  await ownTask.getByRole("button",{name:p.complete,exact:true}).click();await confirm(memberPage,locale);await expect(ownTask.locator(".status-pill")).toHaveText(p.done);
  await page.reload();await task.getByRole("button",{name:p.reopen,exact:true}).click();await confirm(page,locale,"Synthetic correction");
  await page.getByRole("button",{name:p.create,exact:true}).click();dialog=page.getByRole("dialog");await dialog.getByLabel(p.title,{exact:true}).fill("Direct duty");await dialog.getByLabel(p.assignment,{exact:true}).selectOption("direct");await save(page,locale);
  const direct=card(page,"Direct duty");await direct.getByRole("button",{name:p.assign,exact:true}).click();await page.getByRole("dialog").getByLabel(p.assignee,{exact:true}).selectOption({label:"Synthetic participant"});await confirm(page,locale);
  await memberPage.reload();await card(memberPage,"Direct duty").getByRole("button",{name:p.release,exact:true}).click();await confirm(memberPage,locale,"Cannot help");
  await memberPage.screenshot({path:info.outputPath(`s03-${locale}-tasks.png`),fullPage:true});

  await page.goto(eventUrl+"/preparation/bring");await page.getByRole("button",{name:p.create,exact:true}).click();dialog=page.getByRole("dialog");await dialog.getByLabel(p.title,{exact:true}).fill("Juice");await dialog.getByLabel(p.unit,{exact:true}).selectOption("litre");await dialog.getByLabel(p.required,{exact:true}).fill(locale==="de"?"1,2":"1.2");await save(page,locale);
  const juice=card(page,"Juice");await juice.getByRole("button",{name:p.promise,exact:true}).click();await page.getByRole("dialog").getByLabel(p.quantity,{exact:true}).fill(locale==="de"?"0,1":"0.1");await confirm(page,locale);
  await memberPage.goto(eventUrl+"/preparation/bring");const ownJuice=card(memberPage,"Juice");await ownJuice.getByRole("button",{name:p.promise,exact:true}).click();await memberPage.getByRole("dialog").getByLabel(p.quantity,{exact:true}).fill(locale==="de"?"1,1":"1.1");await confirm(memberPage,locale);
  await ownJuice.locator(".bring-claim").filter({hasText:"Synthetic participant"}).getByRole("button",{name:p.fulfill,exact:true}).click();await confirm(memberPage,locale);
  await page.reload();await page.getByRole("button",{name:p.create,exact:true}).click();dialog=page.getByRole("dialog");await dialog.getByLabel(p.title,{exact:true}).fill("Bread");await save(page,locale);
  await memberPage.reload();await card(memberPage,"Bread").getByRole("button",{name:p.promise,exact:true}).click();await confirm(memberPage,locale);
  // Losing general read access still leaves a personal release path.
  await card(memberPage,"Bread").getByRole("button",{name:p.edit,exact:true}).click();
  await memberPage.getByRole("dialog").getByLabel(p.title,{exact:true}).fill("Unsaved private draft");
  const settings=await context.request.get("/api/v1"+base+"/settings");await write(context.request,base+"/settings",{modules:{bring:false}},"PATCH",settings.headers().etag);
  await memberPage.evaluate(()=>window.dispatchEvent(new Event("focus")));await expect(memberPage.getByRole("dialog")).toHaveCount(0);await expect(memberPage.locator("body")).not.toContainText("Unsaved private draft");
  await memberPage.goto(`/${locale}/events`);const bread=memberPage.locator(".list-row").filter({has:memberPage.getByRole("heading",{name:"Bread",exact:true})});await bread.getByRole("button",{name:p.release,exact:true}).click();await confirm(memberPage,locale,"Cannot bring");
  const latestSettings=await context.request.get("/api/v1"+base+"/settings");await write(context.request,base+"/settings",{modules:{bring:true}},"PATCH",latestSettings.headers().etag);
  await memberPage.goto(eventUrl);await memberPage.getByRole("button",{name:t.leave,exact:true}).click();await confirm(memberPage,locale);
  await page.reload();await expect(juice).toContainText(p.former);await expect(card(page,"Bread")).toContainText(p.remaining+": 1");
  await page.screenshot({path:info.outputPath(`s03-${locale}-bring.png`),fullPage:true});
  // Escape closes the editor and removes its unsaved content from the page.
  await page.goto(eventUrl+"/preparation/tasks");await task.getByRole("button",{name:p.edit,exact:true}).click();await page.getByRole("dialog").getByLabel(p.title,{exact:true}).fill("Unsaved confidential draft");
  await page.getByRole("dialog").press("Escape");await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("Unsaved confidential draft");
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
  expect(errors).toEqual([]);await memberContext.close();
});
