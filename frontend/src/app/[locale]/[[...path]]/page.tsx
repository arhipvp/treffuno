import { notFound } from "next/navigation";
import App from "@/components/App";
import { copy, type Locale } from "@/lib/i18n";
const paths=["","auth/register","auth/login","auth/verify","auth/forgot","auth/reset","account","account/sessions","events","help","example","notifications","notifications/verify","notifications/unsubscribe","account/notifications","account/privacy","staff"];
export async function generateMetadata({params}:{params:Promise<{locale:string;path?:string[]}>}) {
  const {locale,path=[]}=await params;
  const t=copy[(locale==="en"?"en":"de")];
  const route=path.join("/");
  const title=route==="auth/register"?t.start:route==="auth/login"?t.login:route==="account"?t.account:route==="help"?t.help:"Treffuno";
  return {title,description:t.tagline};
}
export default async function Page({params,searchParams}:{params:Promise<{locale:string;path?:string[]}>;searchParams:Promise<{return_to?:string}>}) {
  const {locale,path=[]}=await params;
  const route=path.join("/"),uuid="[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";
  const eventRoute=new RegExp("^events/"+uuid+"(?:/(?:edit|settings|people|invitations|history)|/preparation(?:/(?:program|polls|bring)|/tasks(?:/"+uuid+")?)?|/chat(?:/"+uuid+")?|/balances|/photos|/costs(?:/"+uuid+")?|/transfers/"+uuid+"|/invitation/"+uuid+")?$");
  const linkRoute=new RegExp("^(?:i|join)/"+uuid+"$");
  const financeRoute=new RegExp("^account/finances(?:/"+uuid+"(?:/(?:costs|transfers)/"+uuid+")?)?$");
  if(!paths.includes(route)&&!["events/new","contacts"].includes(route)&&!eventRoute.test(route)&&!linkRoute.test(route)&&!financeRoute.test(route)) notFound();
  const query=await searchParams;
  return <App key={locale+"/"+route} locale={locale as Locale} path={route} returnTo={typeof query.return_to==="string"?query.return_to:undefined}/>;
}
