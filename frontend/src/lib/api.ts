import type { components } from "./api-schema";
export type Account = components["schemas"]["Account"];
export type Session = components["schemas"]["Session"];
export class ApiError extends Error {
  code: string;
  status: number;
  fields: {field:string;code:string}[];
  constructor(code: string, status: number, fields: {field:string;code:string}[] = []) {
    super(code);
    this.code = code;
    this.status = status;
    this.fields = fields;
  }
}
export async function api<T>(path: string, options: {method?:string; body?:unknown; etag?:string; key?:string; headers?:Record<string,string>} = {}) {
  const method=options.method ?? "GET";
  const headers: Record<string,string>={Accept:"application/json",...options.headers};
  if(method!=="GET") {
    const r=await fetch("/api/v1/auth/csrf",{credentials:"same-origin",cache:"no-store"});
    if(!r.ok) throw new ApiError("DEPENDENCY_UNAVAILABLE",r.status);
    const csrf=(await r.json()).csrf_token as string;
    headers["X-CSRFToken"]=csrf ?? "";
    headers["Content-Type"]="application/json";
    if(options.key) headers["Idempotency-Key"]=options.key;
    if(options.etag) headers["If-Match"]=options.etag;
  }
  let r:Response;
  try {
    r=await fetch("/api/v1"+path,{method,headers,credentials:"same-origin",cache:"no-store",
      body:options.body===undefined?undefined:JSON.stringify(options.body)});
  } catch { throw new ApiError("NETWORK_ERROR",0); }
  const body=await r.json().catch(()=>({}));
  if(!r.ok) throw new ApiError(body.code ?? "REQUEST_FAILED",r.status,body.fields ?? []);
  return {data:body as T,etag:r.headers.get("ETag") ?? "",operationId:r.headers.get("X-Operation-Id") ?? ""};
}
