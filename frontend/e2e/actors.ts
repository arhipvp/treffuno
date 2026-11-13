import { expect, type APIRequestContext, type BrowserContext } from "@playwright/test";
import type { Locale } from "../src/lib/i18n";

const origin=process.env.BASE_URL??"http://localhost:18090",password="River!Forest#Purple82";
export async function write(request:APIRequestContext,path:string,body:unknown={},method="POST",etag?:string){
  const csrf=(await (await request.get("/api/v1/auth/csrf")).json()).csrf_token;
  const result=await request.fetch("/api/v1"+path,{method,data:body,headers:{Origin:origin,"X-CSRFToken":csrf,"Idempotency-Key":crypto.randomUUID(),...(etag?{"If-Match":etag}:{})}});
  expect(result.ok(),await result.text()).toBe(true);return {body:await result.json(),etag:result.headers().etag};
}
export async function person(context:BrowserContext,mail:APIRequestContext,locale:Locale,suffix:string,name:string){
  const email=`talk-${suffix}@example.invalid`;await write(context.request,"/auth/register",{email,nickname:"talk_"+suffix,password,display_name:name,locale,adult_confirmed:true});
  let token="";await expect.poll(async()=>{const inbox=await (await mail.get("/__dev/mail/api/v1/messages")).json();for(const message of inbox.messages??[])if(message.To?.some((value:{Address:string})=>value.Address===email)){const detail=await (await mail.get("/__dev/mail/api/v1/message/"+message.ID)).json();token=String(detail.Text).match(/#token=([A-Za-z0-9_-]+)/)?.[1]??"";if(token)return true;}return false;},{timeout:60000}).toBe(true);
  await write(context.request,"/auth/verify-email",{token});return (await write(context.request,"/auth/login",{email,password})).body;
}
