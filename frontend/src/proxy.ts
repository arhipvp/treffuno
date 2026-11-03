import { NextResponse, type NextRequest } from "next/server";
export function proxy(request: NextRequest) {
  const nonce=Buffer.from(crypto.randomUUID()).toString("base64");
  const csp="default-src 'self'; script-src 'self' 'nonce-"+nonce+"' 'strict-dynamic'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'";
  const headers=new Headers(request.headers);
  headers.set("x-nonce",nonce);
  headers.set("Content-Security-Policy",csp);
  const response=NextResponse.next({request:{headers}});
  response.headers.set("Content-Security-Policy",csp);
  response.headers.set("Cache-Control","private, no-store");
  return response;
}
export const config={matcher:["/((?!_next/static|_next/image|favicon.ico|icon.svg).*)"]};
