"use client";
import { useEffect, useRef, useState } from "react";
import { connectLive, type LiveState } from "@/lib/live";
import type { Locale } from "@/lib/i18n";

export default function LiveUpdates({accountId,eventId,locale,onLost}:{accountId:string;eventId?:string;locale:Locale;onLost:()=>void}){
  const lost=useRef(onLost);useEffect(()=>{lost.current=onLost;},[onLost]);
  const [state,setState]=useState<LiveState>("connecting");
  useEffect(()=>connectLive(accountId,eventId,()=>lost.current(),setState),[accountId,eventId]);
  return state==="polling"?<p className="live-status" role="status">{locale==="de"?"Live-Verbindung unterbrochen. Aktualisierung alle 15 Sekunden.":"Live connection interrupted. Refreshing every 15 seconds."}</p>:null;
}
