import type { Metadata } from "next";
import { headers } from "next/headers";
import { notFound } from "next/navigation";
import "./style.css";
export const metadata:Metadata={title:{default:"Treffuno",template:"%s · Treffuno"},robots:{index:false,follow:false}};
export default async function Layout({children,params}:{children:React.ReactNode;params:Promise<{locale:string}>}) {
  const {locale}=await params;
  if(locale!=="de"&&locale!=="en") notFound();
  await headers();
  return <html lang={locale}><body>{children}</body></html>;
}
