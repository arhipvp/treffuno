import { expect, type Page, type APIRequestContext } from "@playwright/test";
import { test } from "./fixtures";
import { copy } from "../src/lib/i18n";

const password="River!Forest#Purple82";
async function mailLink(request:APIRequestContext,email:string,path:string) {
  let link="";
  await expect.poll(async()=>{
    const response=await request.get("/__dev/mail/api/v1/messages");
    expect(response.ok()).toBeTruthy();
    const inbox=await response.json();
    for(const message of inbox.messages??[]) {
      if(!message.To?.some((to:{Address:string})=>to.Address===email))continue;
      const detail=await (await request.get("/__dev/mail/api/v1/message/"+message.ID)).json();
      const found=String(detail.Text).match(/https?:\/\/[^\s]+#token=[A-Za-z0-9_-]+/g)?.find(url=>url.includes(path));
      if(found){link=found;return true;}
    }
    return false;
  },{timeout:60000}).toBe(true);
  return link;
}
async function login(page:Page,locale:"de"|"en",email:string,pass=password) {
  const t=copy[locale];
  await page.goto(`/${locale}/auth/login`);
  await page.getByLabel(t.email,{exact:true}).fill(email);
  await page.getByLabel(t.password,{exact:true}).fill(pass);
  await page.getByRole("button",{name:t.login,exact:true}).click();
  await expect(page).toHaveURL(new RegExp(`/${locale}/events$`));
}
for(const locale of ["de","en"] as const) {
  test(`account journey ${locale}`,async({page,request},info)=>{
    // The complete journey waits for three real Celery→Mailpit deliveries.
    test.setTimeout(180000);
    const t=copy[locale],suffix=Date.now().toString(36)+info.project.name.slice(0,1);
    const email=`s01-${locale}-${suffix}@example.invalid`,nickname=`s01_${locale}_${suffix}`;
    const errors:string[]=[];
    page.on("pageerror",error=>errors.push(error.message));
    await page.goto(`/${locale}/auth/register`);
    await page.getByLabel(t.displayName,{exact:true}).fill("S01 Example");
    await page.getByLabel(t.nickname,{exact:true}).fill(nickname);
    await page.getByLabel(t.email,{exact:true}).fill(email);
    await page.getByLabel(t.password,{exact:true}).fill(password);
    await page.getByLabel(t.confirmPassword,{exact:true}).fill(password);
    await page.getByLabel(t.adult,{exact:true}).check();
    await page.getByRole("button",{name:t.start,exact:true}).click();
    await expect(page.getByRole("heading",{name:t.checkInbox})).toBeVisible();
    const verify=await mailLink(request,email,"/auth/verify");
    await page.goto(verify);
    await page.getByRole("button",{name:t.verify,exact:true}).click();
    await expect(page.getByRole("status").filter({hasText:t.verified})).toBeVisible();
    await expect(page).not.toHaveURL(/#token=/);
    await login(page,locale,email);
    await page.goto(`/${locale}/account`);
    await page.getByLabel(t.displayName,{exact:true}).fill("S01 persistence marker");
    await page.getByLabel(t.displayName,{exact:true}).press("Enter");
    await expect(page.getByRole("status").filter({hasText:t.changed})).toBeVisible();
    await page.reload();
    await expect(page.getByLabel(t.displayName,{exact:true})).toHaveValue("S01 persistence marker");
    await page.screenshot({path:`test-results/${info.project.name}-${locale}-profile.png`,fullPage:true});
    const changedEmail=`changed-${email}`;
    await page.getByText(t.emailChange,{exact:true}).click();
    await page.getByLabel(t.newEmail,{exact:true}).fill(changedEmail);
    await page.getByLabel(t.currentPassword,{exact:true}).fill(password);
    await page.getByRole("button",{name:t.send,exact:true}).click();
    await expect(page.getByRole("status").filter({hasText:t.sent})).toBeVisible();
    await page.goto(await mailLink(request,changedEmail,"/auth/verify"));
    await page.getByRole("button",{name:t.verify,exact:true}).click();
    await expect(page.getByRole("status").filter({hasText:t.verified})).toBeVisible();
    await login(page,locale,changedEmail);
    // A second independent browser session can be revoked by the account owner.
    const other=await page.context().browser()!.newContext();
    const otherPage=await other.newPage();
    await otherPage.goto(new URL(`/${locale}/auth/login`,page.url()).href);
    await otherPage.getByLabel(t.email,{exact:true}).fill(changedEmail);
    await otherPage.getByLabel(t.password,{exact:true}).fill(password);
    await otherPage.getByRole("button",{name:t.login,exact:true}).click();
    await expect(otherPage).toHaveURL(new RegExp(`/${locale}/events$`));
    await page.goto(`/${locale}/account/sessions`);
    const otherSession=page.getByRole("article").filter({has:page.getByRole("heading",{name:t.otherSession,exact:true})});
    await otherSession.getByRole("button",{name:t.endSession}).click();
    await expect(otherSession).toHaveCount(0);
    await otherPage.goto(new URL(`/${locale}/account`,page.url()).href);
    await expect(otherPage.getByRole("heading",{name:t.signedOut,exact:true})).toBeVisible();
    await other.close();
    await page.goto(`/${locale}/auth/forgot`);
    await page.getByLabel(t.email,{exact:true}).fill(changedEmail);
    await page.getByRole("button",{name:t.send,exact:true}).click();
    await expect(page.getByRole("status").filter({hasText:t.sent})).toBeVisible();
    await page.goto(await mailLink(request,changedEmail,"/auth/reset"));
    const newPassword="New!Copper#Mountain49";
    await page.getByLabel(t.password,{exact:true}).fill(newPassword);
    await page.getByLabel(t.confirmPassword,{exact:true}).fill(newPassword);
    await page.getByRole("button",{name:t.reset,exact:true}).click();
    await expect(page.getByRole("status").filter({hasText:t.resetDone})).toBeVisible();
    await login(page,locale,changedEmail,newPassword);
    await page.goto(`/${locale}/account/sessions`);
    await page.getByRole("button",{name:t.endSession,exact:true}).click();
    await expect(page).toHaveURL(new RegExp(`/${locale}/auth/login$`));
    expect(errors).toEqual([]);
  });
  test(`layout and keyboard ${locale}`,async({page},info)=>{
    const t=copy[locale];
    await page.goto(`/${locale}`);
    await expect(page.locator("html")).toHaveAttribute("lang",locale);
    await expect(page.getByText(t.demoLabel,{exact:true})).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link",{name:locale==="de"?"Zum Inhalt":"Skip to content"})).toBeFocused();
    await page.keyboard.press("Enter");
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
    await page.screenshot({path:`test-results/${info.project.name}-${locale}-home.png`,fullPage:true});
    await page.goto(`/${locale}/auth/login`);
    await page.getByLabel(t.email,{exact:true}).focus();
    await page.keyboard.type(`absent-${Date.now()}@example.invalid`);
    await page.keyboard.press("Tab");
    await page.keyboard.type(password);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("main").getByRole("alert")).toContainText(t.authInvalid);
    page.once("dialog",dialog=>dialog.accept());
    await page.getByRole("link",{name:locale==="de"?"EN":"DE",exact:true}).click();
    await expect(page.locator("html")).toHaveAttribute("lang",locale==="de"?"en":"de");
  });
}
