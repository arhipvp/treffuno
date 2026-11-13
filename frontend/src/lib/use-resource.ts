"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { watchRefresh } from "./live";

type Options = NonNullable<Parameters<typeof api>[1]>;
type Page<T> = {items:T[];next_cursor:string|null};
export type Resource<T> = {data:T|null;etag:string;error:unknown;loading:boolean;reload:()=>void;more:()=>void};

function isPage(value:unknown):value is Page<unknown> {
  return typeof value==="object"&&value!==null&&"items" in value&&Array.isArray(value.items)&&"next_cursor" in value;
}
export function useResource<T>(path:string|null,options:Options={}) :Resource<T> {
  const [state,setState]=useState<{data:T|null;etag:string;error:unknown;loading:boolean}>({data:null,etag:"",error:null,loading:true});
  const [tick,setTick]=useState(0),pages=useRef(1);
  const encoded=JSON.stringify(options);
  useEffect(()=>{
    if(!path)return;
    let alive=true,running=false,generation=0;
    const refresh=async()=>{
      if(running)return;
      running=true;const request=++generation;
      try {
        const result=await api<T>(path,JSON.parse(encoded) as Options);
        if(isPage(result.data)) {
          let cursor=result.data.next_cursor;
          for(let i=1;i<pages.current&&cursor;i++) {
            const extra=await api<Page<unknown>>(path+(path.includes("?")?"&":"?")+"cursor="+encodeURIComponent(cursor));
            result.data.items.push(...extra.data.items);cursor=extra.data.next_cursor;
          }
          result.data.next_cursor=cursor;
        }
        if(alive&&request===generation)setState({data:result.data,etag:result.etag,error:null,loading:false});
      }catch(error){if(alive&&request===generation)setState(previous=>({data:error instanceof ApiError&&[401,403,404,410].includes(error.status)?null:previous.data,etag:previous.etag,error,loading:false}));}
      finally{running=false;}
    };
    void refresh();
    const stop=watchRefresh(refresh,path,()=>{generation++;if(alive)setState({data:null,etag:"",error:new ApiError("ACCESS_DENIED",403),loading:false});});
    return ()=>{alive=false;generation++;stop();};
  },[path,encoded,tick]);
  return {...state,reload:useCallback(()=>setTick(n=>n+1),[]),more:()=>{pages.current++;setTick(n=>n+1);}};
}
