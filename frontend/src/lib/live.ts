import { UpdateFilter } from "./update-filter.ts";
import { clearDiscussionDrafts } from "./discussion-drafts.ts";
import { api, ApiError } from "./api.ts";

export type LiveState="connecting"|"live"|"polling";
let online=false,hasConnection=false;
export function liveAvailable(){return online;}
export function refreshViews(){window.dispatchEvent(new Event("treffuno:refresh"));}
export function revokeViews(eventId?:string){clearDiscussionDrafts(eventId);window.dispatchEvent(new CustomEvent("treffuno:revoke",{detail:{eventId}}));}

export function watchRefresh(refresh:()=>unknown,path="",denied?:()=>void){
  let timer:ReturnType<typeof setTimeout>|undefined;
  const update=()=>{if(document.visibilityState==="hidden")return;clearTimeout(timer);timer=setTimeout(()=>void refresh(),100);};
  const revoke=(event:Event)=>{
    const id=(event as CustomEvent<{eventId?:string}>).detail.eventId;
    if(!id||path.toLowerCase().includes(id.toLowerCase()))denied?.();
  };
  const focus=()=>{if(!hasConnection)update();};window.addEventListener("focus",focus);document.addEventListener("visibilitychange",focus);
  window.addEventListener("treffuno:refresh",update);window.addEventListener("treffuno:revoke",revoke);
  const interval=setInterval(()=>{if(document.visibilityState!=="hidden"&&(!online||/^\/events\/[a-f0-9-]{36}$/i.test(path)))void refresh();},15000);
  return()=>{clearTimeout(timer);clearInterval(interval);window.removeEventListener("focus",focus);document.removeEventListener("visibilitychange",focus);window.removeEventListener("treffuno:refresh",update);window.removeEventListener("treffuno:revoke",revoke);};
}


export function connectLive(accountId:string,eventId:string|undefined,lost:()=>void,state:(value:LiveState)=>void){
  hasConnection=true;
  let stopped=false,socket:WebSocket|undefined,retry:ReturnType<typeof setTimeout>|undefined,attempt=0,lastMessage=Date.now(),gating=false;
  const after=new Map<string,number>(),filter=new UpdateFilter();
  const authLost=()=>{online=false;revokeViews();lost();};
  const resync=async()=>{
    if(gating||stopped||document.visibilityState==="hidden")return;gating=true;
    try{await api(eventId?"/events/"+eventId:"/me");if(!stopped)refreshViews();}
    catch(error){
      if(stopped)return;
      if(error instanceof ApiError&&error.status===401)authLost();
      else if(error instanceof ApiError&&[403,404,410].includes(error.status)&&eventId)revokeViews(eventId);
    }
    finally{gating=false;}
  };
  const connect=()=>{
    if(stopped)return;state(attempt?"polling":"connecting");online=false;
    const current=new WebSocket(location.origin.replace(/^http/,"ws")+"/ws/v1/updates");
    socket=current;
    const active=()=>!stopped&&socket===current;
    const send=(value:unknown)=>{if(current.readyState===WebSocket.OPEN)current.send(JSON.stringify(value));};
    current.onopen=()=>{
      if(!active())return;
      lastMessage=Date.now();
      send({type:"subscribe",scope:"self",resource_id:accountId,after_revision:after.get("self")??0});
      if(eventId)send({type:"subscribe",scope:"event",resource_id:eventId,after_revision:after.get(eventId)??0});
    };
    current.onmessage=event=>{
      if(!active())return;lastMessage=Date.now();
      let message:Record<string,unknown>;try{message=JSON.parse(event.data);}catch{return;}
      if(message.type==="ping"){send({type:"pong"});return;}
      if(message.type==="subscribed"){
        online=true;attempt=0;state("live");after.set(message.scope==="self"?"self":String(message.resource_id),Number(message.current_revision));void resync();
      }else if(message.type==="resync_required")void resync();
      else if(message.type==="access_revoked"){
        if(message.scope==="self")authLost();else revokeViews(message.scope==="event"?String(message.resource_id):eventId);
      }else if(message.type==="resource_changed"){
        const revision=Number(message.revision),key=String(message.event_key),resource=String(message.resource_type)+":"+String(message.resource_id);
        if(!Number.isSafeInteger(revision)||!filter.accept(key,resource,revision))return;
        after.set(message.event_id?String(message.event_id):"self",revision);refreshViews();
      }
    };
    current.onclose=event=>{
      if(!active())return;
      socket=undefined;online=false;
      if(event.code===4401){authLost();return;}
      state("polling");const delay=Math.min(30,Math.max(1,2**Math.min(attempt++,5)*(0.8+Math.random()*0.4)));
      retry=setTimeout(connect,delay*1000);
    };
    current.onerror=()=>{if(active()){online=false;state("polling");}};
  };
  const focus=()=>void resync();window.addEventListener("focus",focus);document.addEventListener("visibilitychange",focus);
  const fallback=setInterval(()=>{if(!online)void resync();},15000);
  const heartbeat=setInterval(()=>{if(socket?.readyState===WebSocket.OPEN&&Date.now()-lastMessage>90000)socket.close();},30000);
  connect();
  return()=>{stopped=true;online=false;hasConnection=false;clearInterval(fallback);clearTimeout(retry);clearInterval(heartbeat);window.removeEventListener("focus",focus);document.removeEventListener("visibilitychange",focus);socket?.close();};
}
