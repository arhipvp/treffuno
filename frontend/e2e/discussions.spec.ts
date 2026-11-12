import { expect, type APIRequestContext, type BrowserContext, type Page } from "@playwright/test";
import { test } from "./fixtures";
import { eventCopy } from "../src/lib/events-copy";
import { preparationCopy } from "../src/lib/preparation-copy";
import { discussionCopy } from "../src/lib/discussion-copy";
import type { Locale } from "../src/lib/i18n";

const origin=process.env.BASE_URL??"http://localhost:18090",password="River!Forest#Purple82";
async function write(request:APIRequestContext,path:string,body:unknown={},method="POST",etag?:string){
  const csrf=(await (await request.get("/api/v1/auth/csrf")).json()).csrf_token;
  const result=await request.fetch("/api/v1"+path,{method,data:body,headers:{Origin:origin,"X-CSRFToken":csrf,"Idempotency-Key":crypto.randomUUID(),...(etag?{"If-Match":etag}:{})}});
  expect(result.ok(),await result.text()).toBe(true);return {body:await result.json(),etag:result.headers().etag};
}
async function person(context:BrowserContext,mail:APIRequestContext,locale:Locale,suffix:string,name:string){
  const email=`talk-${suffix}@example.invalid`;await write(context.request,"/auth/register",{email,nickname:"talk_"+suffix,password,display_name:name,locale,adult_confirmed:true});
  let token="";await expect.poll(async()=>{const inbox=await (await mail.get("/__dev/mail/api/v1/messages")).json();for(const message of inbox.messages??[])if(message.To?.some((value:{Address:string})=>value.Address===email)){const detail=await (await mail.get("/__dev/mail/api/v1/message/"+message.ID)).json();token=String(detail.Text).match(/#token=([A-Za-z0-9_-]+)/)?.[1]??"";if(token)return true;}return false;},{timeout:60000}).toBe(true);
  await write(context.request,"/auth/verify-email",{token});return (await write(context.request,"/auth/login",{email,password})).body;
}
function message(page:Page,body:string){return page.locator(".message-card").filter({has:page.locator(".rich-text").filter({hasText:body})});}
async function save(page:Page,locale:Locale){await page.getByRole("dialog").getByRole("button",{name:discussionCopy(locale).save,exact:true}).click();await expect(page.getByRole("dialog")).toHaveCount(0);}
async function saveEventForm(page:Page,locale:Locale,id:"policy-editor"|"settings-editor"){
  const form=page.locator("#"+id),t=eventCopy(locale),path=id==="policy-editor"?"/roles":"/settings",method=id==="policy-editor"?"PUT":"PATCH";
  const response=page.waitForResponse(value=>value.url().endsWith(path)&&value.request().method()===method);
  await form.getByRole("button",{name:t.save,exact:true}).click();expect((await response).status()).toBe(200);
  await expect(form.getByRole("status")).toHaveText(t.saved);await expect(form.getByRole("button",{name:t.save,exact:true})).toBeEnabled();
}
async function send(page:Page,locale:Locale,body:string,comment=false){await page.getByRole("textbox",{name:comment?discussionCopy(locale).comment:discussionCopy(locale).message,exact:true}).fill(body);await page.getByRole("textbox",{name:comment?discussionCopy(locale).comment:discussionCopy(locale).message,exact:true}).press("Control+Enter");await expect(page.getByRole("textbox",{name:comment?discussionCopy(locale).comment:discussionCopy(locale).message,exact:true})).toHaveValue("");}

async function rejectedSocket(page:Page){return page.evaluate(()=>new Promise<boolean>(resolve=>{const socket=new WebSocket(location.origin.replace(/^http/,"ws")+"/ws/v1/updates");socket.onopen=()=>{socket.close();resolve(false);};socket.onerror=()=>resolve(true);setTimeout(()=>resolve(false),5000);}));}

async function frameCloseCodes(page:Page){
  const codes=await page.evaluate(async()=>{
    const probe=(binary:boolean)=>new Promise<number>((resolve,reject)=>{
      const socket=new WebSocket(location.origin.replace(/^http/,"ws")+"/ws/v1/updates");
      const timeout=setTimeout(()=>{socket.close();reject(new Error("Frame probe did not close"));},12000);
      socket.onopen=()=>socket.send(binary?new Uint8Array([1]):"x".repeat(8193));
      socket.onclose=event=>{clearTimeout(timeout);resolve(event.code);};
      socket.onerror=()=>{clearTimeout(timeout);reject(new Error("Frame probe connection failed"));};
    });
    return [await probe(false),await probe(true)];
  });
  expect(codes).toEqual([4409,4400]);
}

type SocketState={frames:string[];closed:boolean};
function observeSockets(page:Page,frames:string[]){
  const sockets:SocketState[]=[];
  page.on("websocket",socket=>{const state:SocketState={frames:[],closed:false};sockets.push(state);socket.on("close",()=>{state.closed=true;});socket.on("framereceived",frame=>{const value=String(frame.payload);frames.push(value);state.frames.push(value);});});
  return sockets;
}
async function subscribed(sockets:SocketState[],eventId:string){
  await expect.poll(()=>{const state=sockets.at(-1);return !!state&&!state.closed&&state.frames.some(frame=>{try{const value=JSON.parse(frame);return value.type==="subscribed"&&value.scope==="event"&&value.resource_id===eventId;}catch{return false;}});}).toBe(true);
}

for(const locale of ["de","en"] as const)test(`discussion journey ${locale}`,async({page,context,browser,request},info)=>{
  test.setTimeout(360000);page.setDefaultTimeout(15000);const t=eventCopy(locale),p=preparationCopy(locale),c=discussionCopy(locale),suffix=Date.now().toString(36)+locale+info.project.name[0],errors:string[]=[],frames:string[]=[];
  page.on("pageerror",error=>errors.push(error.message));const ownerSockets=observeSockets(page,frames);
  await context.addInitScript(()=>{const Native=window.WebSocket,sockets:WebSocket[]=[];Object.defineProperty(window,"__s04sockets",{value:sockets});window.WebSocket=new Proxy(Native,{construct(target,args){const socket=Reflect.construct(target,args) as WebSocket;sockets.push(socket);return socket;}});});
  await person(context,request,locale,suffix+"o","S04 organizer");
  const unauthenticated=await browser.newContext({baseURL:origin}),anonymousPage=await unauthenticated.newPage();await anonymousPage.goto(`/${locale}`);expect(await rejectedSocket(anonymousPage)).toBe(true);await unauthenticated.close();
  const alternate=origin.replace("localhost","127.0.0.1"),foreign=await browser.newContext({baseURL:alternate});await foreign.addCookies((await context.cookies(origin)).map(cookie=>({...cookie,domain:"127.0.0.1"})));expect((await foreign.request.get("/api/v1/me")).ok()).toBe(true);const foreignPage=await foreign.newPage();await foreignPage.goto(`/${locale}`);expect(await rejectedSocket(foreignPage)).toBe(true);await foreign.close();
  const other=await browser.newContext({baseURL:origin,viewport:info.project.use.viewport}),member=await other.newPage();member.setDefaultTimeout(15000);member.on("pageerror",error=>errors.push(error.message));
  const memberSockets=observeSockets(member,[]);
  const account=await person(other,request,locale,suffix+"m","S04 participant");
  await page.goto(`/${locale}/events/new`);await page.getByLabel(t.title,{exact:true}).fill("S04 gathering "+suffix);await page.getByLabel(t.title,{exact:true}).press("Enter");await expect(page).toHaveURL(new RegExp(`/${locale}/events/[a-f0-9-]+$`));
  const eventUrl=page.url(),eventId=eventUrl.split("/").at(-1)!,base="/events/"+eventId;
  await page.getByRole("button",{name:t.openPlanning,exact:true}).click();await expect(page.getByRole("button",{name:t.openPlanning,exact:true})).toHaveCount(0);
  const invitation=await write(context.request,base+"/invitations",{purpose:"participation",requested_role:"participant",target_account_id:account.id});
  await member.goto(`/${locale}/events/${eventId}/invitation/${invitation.body.invitation.id}`);await member.getByRole("button",{name:t.answer,exact:true}).click();await member.getByRole("link",{name:t.overview+" →",exact:true}).click();
  await page.goto(eventUrl+"/chat");await member.goto(eventUrl+"/chat");
  await subscribed(ownerSockets,eventId);await subscribed(memberSockets,eventId);
  const privateText="S04 private body "+suffix;
  await send(page,locale,privateText+"\n**Shared plan**\n<script>window.s04Injected=true</script>");
  await expect(message(member,privateText)).toBeVisible();await expect(message(member,privateText).locator("strong").filter({hasText:"Shared plan"})).toBeVisible();expect(await member.locator(".chat-log script,.chat-log img").count()).toBe(0);
  expect(await member.evaluate(()=>Boolean((window as unknown as {s04Injected?:boolean}).s04Injected))).toBe(false);
  await expect.poll(()=>frames.some(frame=>frame.includes('"resource_type": "message"')||frame.includes('"resource_type":"message"'))).toBe(true);
  expect(frames.join(" ")).not.toContain(privateText);
  await message(member,privateText).getByRole("button",{name:c.reply,exact:true}).click();await member.getByRole("textbox",{name:c.message,exact:true}).fill("I will prepare the table");await member.getByRole("link",{name:c.history,exact:true}).click();await expect(member.getByRole("heading",{name:c.history,exact:true})).toBeVisible();await member.getByRole("link",{name:c.chat,exact:true}).click();await expect(member.getByRole("textbox",{name:c.message,exact:true})).toHaveValue("I will prepare the table");await expect(member.locator(".message-composer .reply-preview")).toContainText(privateText);await member.getByRole("textbox",{name:c.message,exact:true}).press("Control+Enter");await expect(member.getByRole("textbox",{name:c.message,exact:true})).toHaveValue("");
  const reply=message(page,"I will prepare the table");await expect(reply).toBeVisible();await expect(reply.getByRole("button",{name:c.quote,exact:true})).toContainText(privateText);await reply.getByRole("button",{name:c.quote,exact:true}).click();await expect(message(page,privateText)).toBeVisible();
  await page.getByRole("button",{name:c.latest,exact:true}).click();
  const second=await context.newPage(),secondSockets=observeSockets(second,[]);second.setDefaultTimeout(15000);await second.goto(eventUrl+"/chat");await expect(message(second,privateText)).toBeVisible();await subscribed(secondSockets,eventId);
  await message(page,privateText).getByRole("button",{name:c.edit,exact:true}).click();let dialog=page.getByRole("dialog");await dialog.getByRole("textbox",{name:c.message,exact:true}).fill("Retained edit "+suffix);
  const current=(await (await context.request.get("/api/v1"+base+"/channels")).json()).general;
  const latest=(await (await context.request.get("/api/v1"+base+"/channels/"+current.id+"/messages")).json()).items.find((row:{body:string})=>row.body.includes(privateText));
  await write(context.request,base+"/messages/"+latest.id,{body:"Concurrent edit"},"PATCH",latest.etag);
  await dialog.getByRole("button",{name:c.save,exact:true}).click();await expect(dialog.getByRole("alert")).toContainText(c.conflict);await expect(dialog.getByRole("textbox",{name:c.message,exact:true})).toHaveValue("Retained edit "+suffix);
  await dialog.getByRole("button",{name:c.loadVersion,exact:true}).click();await expect(dialog.locator(".notice.warning")).toContainText("Concurrent edit");await save(page,locale);await expect(message(second,"Retained edit "+suffix)).toBeVisible();
  await second.close();await page.screenshot({path:info.outputPath(`s04-${locale}-chat.png`),fullPage:true});

  await page.getByRole("button",{name:c.editTopic,exact:true}).click();await page.getByRole("dialog").getByLabel(c.title,{exact:true}).fill("Our shared plan");await save(page,locale);await expect(page.getByRole("heading",{name:"Our shared plan",exact:true})).toBeVisible();await expect(member.getByRole("heading",{name:"Our shared plan",exact:true})).toBeVisible();
  await page.getByRole("button",{name:c.editTopic,exact:true}).click();await page.getByRole("dialog").getByLabel(c.title,{exact:true}).fill("General");await save(page,locale);
  await page.getByRole("button",{name:c.newTopic,exact:true}).click();await page.getByRole("dialog").getByLabel(c.title,{exact:true}).fill("Menu plan");await save(page,locale);
  await page.getByRole("link",{name:"Menu plan",exact:true}).click();await expect(page).toHaveURL(/\/chat\/[a-f0-9-]+$/);await expect(page.getByRole("heading",{name:"Menu plan",exact:true})).toBeVisible();await expect(member.getByRole("link",{name:"Menu plan",exact:true})).toBeVisible();await member.getByRole("link",{name:"Menu plan",exact:true}).click();await expect(member).toHaveURL(page.url());await expect(member.getByRole("heading",{name:"Menu plan",exact:true})).toBeVisible();
  await subscribed(ownerSockets,eventId);await subscribed(memberSockets,eventId);
  await send(member,locale,"Bread and juice");await expect(message(page,"Bread and juice")).toBeVisible();
  await page.getByRole("button",{name:c.editTopic,exact:true}).click();await page.getByRole("dialog").getByLabel(c.state,{exact:true}).selectOption("archived");await save(page,locale);
  await expect(member.getByRole("textbox",{name:c.message,exact:true})).toHaveCount(0);await expect(member.getByText(c.readonly,{exact:true})).toBeVisible();
  await message(page,"Bread and juice").getByRole("button",{name:c.remove,exact:true}).click();dialog=page.getByRole("dialog");await dialog.getByLabel(c.reason,{exact:true}).fill("Synthetic moderation");await dialog.getByRole("button",{name:c.confirm,exact:true}).click();await expect(dialog).toHaveCount(0);await expect(member.locator(".deleted-message")).toContainText(c.deleted);
  await page.getByRole("button",{name:c.editTopic,exact:true}).click();await page.getByRole("dialog").getByLabel(c.state,{exact:true}).selectOption("open");await save(page,locale);
  await expect(member.getByRole("textbox",{name:c.message,exact:true})).toBeVisible();
  await page.goto(eventUrl+"/settings");const writeCheckbox=page.getByRole("checkbox",{name:t.participant+" · "+c.writeRight,exact:true});await writeCheckbox.uncheck();await saveEventForm(page,locale,"policy-editor");await expect(member.getByRole("textbox",{name:c.message,exact:true})).toHaveCount(0);await expect(member.locator(".deleted-message")).toBeVisible();
  await writeCheckbox.check();await saveEventForm(page,locale,"policy-editor");await expect(member.getByRole("textbox",{name:c.message,exact:true})).toBeVisible();

  await page.goto(eventUrl+"/preparation/tasks");await page.getByRole("button",{name:p.create,exact:true}).click();await page.getByRole("dialog").getByLabel(p.title,{exact:true}).fill("Menu task");await page.getByRole("dialog").getByRole("button",{name:t.save,exact:true}).click();await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.locator(".preparation-card").filter({hasText:"Menu task"}).getByRole("link",{name:c.comments,exact:true}).click();await expect(page).toHaveURL(new RegExp("/preparation/tasks/[a-f0-9-]+$"));const taskUrl=page.url();await member.goto(taskUrl);await subscribed(ownerSockets,eventId);await subscribed(memberSockets,eventId);await send(member,locale,"Task comment",true);await expect(message(page,"Task comment")).toBeVisible();
  await message(member,"Task comment").getByRole("button",{name:c.edit,exact:true}).click();await member.getByRole("dialog").getByRole("textbox").fill("Unsaved private draft");
  await page.goto(eventUrl+"/settings");await page.locator('input[name="module_discussions"]').uncheck();await saveEventForm(page,locale,"settings-editor");await expect(member.getByRole("dialog")).toHaveCount(0);await expect(member.locator("body")).not.toContainText("Unsaved private draft");await expect(member.getByText(c.disabled,{exact:true})).toBeVisible();
  await page.locator('input[name="module_discussions"]').check();await saveEventForm(page,locale,"settings-editor");await expect(message(member,"Task comment")).toBeVisible();await expect(member.getByRole("dialog")).toHaveCount(0);
  await member.screenshot({path:info.outputPath(`s04-${locale}-comments.png`),fullPage:true});

  let blocked=true;await context.routeWebSocket("**/ws/v1/updates",route=>{if(blocked)void route.close({code:1013});else route.connectToServer();});
  await page.goto(eventUrl+"/chat");await expect(page.locator(".live-status")).toBeVisible();await member.goto(eventUrl+"/chat");await send(member,locale,"Polling fallback text");await expect(message(page,"Polling fallback text")).toBeVisible({timeout:22000});
  blocked=false;await page.evaluate(()=>{for(const socket of (window as unknown as {__s04sockets:WebSocket[]}).__s04sockets)if(socket.readyState===WebSocket.OPEN)socket.close();});await expect(page.locator(".live-status")).toHaveCount(0,{timeout:40000});
  await page.goto(eventUrl+"/history");await expect(page.getByRole("heading",{name:c.history,exact:true})).toBeVisible();await expect(page.locator(".history-list .list-row").first()).toBeVisible();await expect(page.locator(".history-list")).not.toContainText(privateText);await page.screenshot({path:info.outputPath(`s04-${locale}-history.png`),fullPage:true});
  await member.goto(eventUrl+"/chat");await subscribed(memberSockets,eventId);await member.bringToFront();await member.waitForLoadState("networkidle");
  // A real GET authorized before exclusion must not restore the screen after revocation.
  let release!:()=>void,captured!:()=>void,resume!:()=>void,intercepted=false;
  const held=new Promise<void>(resolve=>{release=resolve;}),ready=new Promise<void>(resolve=>{captured=resolve;}),remaining=new Promise<void>(resolve=>{resume=resolve;});
  const eventApi="/api/v1"+base;
  await member.route(origin+eventApi,async route=>{
    if(intercepted){await remaining;await route.continue();return;}intercepted=true;
    const response=await route.fetch();expect(response.status()).toBe(200);captured();await held;await route.fulfill({response});
  });
  await member.evaluate(()=>window.dispatchEvent(new Event("treffuno:refresh")));await ready;
  try{
    const membership=(await (await other.request.get("/api/v1"+base+"/participation")).json());await write(context.request,base+"/members/"+membership.id,{reason:"Synthetic exclusion"},"DELETE",membership.etag);
    await expect(member.locator(".event-nav")).toHaveCount(0);await expect(member.locator(".chat-log")).toHaveCount(0);
    const stale=member.waitForResponse(value=>value.url()===origin+eventApi&&value.status()===200);release();await(await stale).finished();
    await member.evaluate(()=>new Promise<void>(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))));
    await expect(member.locator(".event-nav")).toHaveCount(0);await expect(member.getByRole("heading",{name:"S04 gathering "+suffix,exact:true})).toHaveCount(0);
  }finally{release();resume();}
  await member.waitForLoadState("networkidle");await frameCloseCodes(member);expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);expect(errors).toEqual([]);await other.close();
});
