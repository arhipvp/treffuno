"use client";
import { useCallback, useSyncExternalStore } from "react";
import { fragmentToken } from "./safe";
const values = new Map<string,string>();
const listeners = new Set<()=>void>();
export function useToken(key:string) {
  const subscribe=useCallback((listener:()=>void)=>{
    listeners.add(listener);
    const receive=()=>{
      const token=fragmentToken(window.location.hash);
      if(token) {
        values.set(key,token);
        window.history.replaceState(window.history.state,"",window.location.pathname+window.location.search);
        listeners.forEach(fn=>fn());
      }
    };
    receive();
    window.addEventListener("hashchange",receive);
    return ()=>{listeners.delete(listener);window.removeEventListener("hashchange",receive);};
  },[key]);
  const snapshot=useCallback(()=>values.get(key) ?? "",[key]);
  return useSyncExternalStore(subscribe,snapshot,()=>"");
}
export function clearToken(value:string) {
  for(const [key,token] of values) if(token===value) values.delete(key);
  listeners.forEach(fn=>fn());
}
