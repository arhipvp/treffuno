export function fragmentToken(hash:string):string {
  const token=new URLSearchParams(hash.replace(/^#/,"")).get("token") ?? "";
  return /^[A-Za-z0-9_-]{40,256}$/.test(token) ? token : "";
}
export function localReturn(value:string,fallback="/de/events"):string {
  if(!/^\/(de|en)\//.test(value) || value.includes("\\") || /[\r\n]/.test(value)) return fallback;
  return value;
}
