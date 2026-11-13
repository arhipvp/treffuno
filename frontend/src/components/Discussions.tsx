"use client";
import Link from "next/link";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError } from "@/lib/api";
import type { components } from "@/lib/api-schema";
import type { Locale } from "@/lib/i18n";
import { discussionCopy, historyLabel } from "@/lib/discussion-copy";
import { clearDiscussionDrafts, clearDraft, draftFor, saveDraft } from "@/lib/discussion-drafts";
import { watchRefresh } from "@/lib/live";
import RichText from "./RichText";
import { Files, ParentFiles, Upload } from "./Materials";

type S=components["schemas"];
type EventDTO=S["EventDTO"];type Channel=S["ChannelDTO"];type Message=S["MessageDTO"];type Comment=S["CommentDTO"];type RecordDTO=Message|Comment;
type T=ReturnType<typeof discussionCopy>;
type Page<R>={items:R[];next_cursor:string|null};
type MessagePage=Page<Message>&{newer_cursor:string|null};
type ChannelPage=Page<Channel>&{general:Channel|null;allowed_actions:string[]};
type CommentPage=Page<Comment>&{allowed_actions:string[]};
type DialogSpec={title:string;record?:RecordDTO;channel?:Channel;mode:"edit"|"delete"|"topic"};

function errorText(error:unknown,t:T){if(!(error instanceof ApiError))return t.network;return ({REVISION_CHANGED:t.conflict,IDEMPOTENCY_CONFLICT:t.conflict,ACCESS_DENIED:t.disabled,NOT_FOUND:t.disabled,CHANNEL_READ_ONLY:t.readonly,EVENT_READ_ONLY:t.readonly,MODULE_DISABLED:t.disabled,RECORD_DELETED:t.deleted,MODERATION_REASON_REQUIRED:t.reasonRequired,RATE_LIMITED:t.limit,NETWORK_ERROR:t.network} as Record<string,string>)[error.code]??t.generic;}
function isPage(value:unknown):value is Page<unknown>{return typeof value==="object"&&value!==null&&"items" in value&&Array.isArray(value.items)&&"next_cursor" in value;}
function useData<R>(path:string|null,onData?:(value:R)=>void,onDenied?:()=>void){
  const denial=useRef(onDenied);useEffect(()=>{denial.current=onDenied;},[onDenied]);
  const callback=useRef(onData);useEffect(()=>{callback.current=onData;},[onData]);
  const pages=useRef(1);
  const [state,setState]=useState<{path:string|null;data:R|null;error:unknown}>({path:null,data:null,error:null}),serial=useRef(0);
  const reload=useCallback(async()=>{if(!path)return;const request=++serial.current;try{const result=await api<R>(path);if(isPage(result.data)){let cursor=result.data.next_cursor;for(let page=1;cursor&&page<pages.current;page++){const extra=await api<Page<unknown>>(path+(path.includes("?")?"&":"?")+"cursor="+encodeURIComponent(cursor));result.data.items.push(...extra.data.items);cursor=extra.data.next_cursor;}result.data.next_cursor=cursor;}if(request===serial.current){setState({path,data:result.data,error:null});callback.current?.(result.data);}}catch(error){if(request===serial.current){const lost=error instanceof ApiError&&[401,403,404,410].includes(error.status);setState(previous=>({path,data:lost?null:previous.data,error}));if(lost)denial.current?.();}}},[path]);
  useEffect(()=>{void Promise.resolve().then(reload);const stop=watchRefresh(reload,path??"",()=>{serial.current++;setState({path,data:null,error:new ApiError("ACCESS_DENIED",403)});denial.current?.();});const invalidate=()=>{serial.current++;};return()=>{invalidate();stop();};},[path,reload]);
  return {data:state.path===path?state.data:null,error:state.path===path?state.error:null,reload,more:async()=>{pages.current++;await reload();}};
}
function stamp(value:string,locale:Locale,zone:string){return new Intl.DateTimeFormat(locale,{dateStyle:"medium",timeStyle:"short",timeZone:zone}).format(new Date(value));}
function author(row:RecordDTO,t:T){return row.author_is_self?t.self:row.author_former?t.former:row.author_name||t.participant;}
function channelName(channel:Channel,t:T){return channel.kind==="general"&&channel.title==="General"?t.general:channel.title;}
function canRead(event:EventDTO){return event.modules.discussions||["owner","coorganizer"].includes(event.my_membership.role);}

function dialogAllowed(spec:DialogSpec,event:EventDTO,channel?:Channel|null){
  if(!event.modules.discussions||!["draft","planning","completed"].includes(event.lifecycle??""))return false;
  const write=event.allowed_actions.includes("discussions.write"),moderate=event.allowed_actions.includes("discussions.moderate");
  if(spec.mode==="topic")return spec.channel?moderate||spec.channel.kind==="topic"&&spec.channel.author_is_self&&write:write;
  if(spec.record&&"parent_type" in spec.record&&!event.modules[spec.record.parent_type==="task"?"tasks":"finances"])return false;
  return spec.mode==="delete"&&moderate||write&&!!spec.record?.author_is_self&&(!channel||channel.state==="open");
}

function Dialog({spec,event,locale,close,saved}:{spec:DialogSpec;event:EventDTO;locale:Locale;close:()=>void;saved:()=>Promise<void>}){
  const t=discussionCopy(locale),ref=useRef<HTMLDialogElement>(null),[pending,setPending]=useState(false),[error,setError]=useState<unknown>(null),[etag,setEtag]=useState(spec.record?.etag??spec.channel?.etag??""),[latest,setLatest]=useState<string|null>(null),keys=useRef(new Map<string,string>());
  const [attachments,setAttachments]=useState<string[]>([]),[uploading,setUploading]=useState(false);
  const record=spec.record;
  const uploadContext=record && ("channel_id" in record
    ? {context_type:"channel" as const,context_id:record.channel_id,binding_kind:"message" as const}
    : {context_type:record.parent_type,context_id:record.parent_id,binding_kind:"comment" as const});
  const path=spec.mode==="topic"?`/events/${event.id}/channels${spec.channel?"/"+spec.channel.id:""}`:`/events/${event.id}/${"channel_id" in spec.record!?"messages":"comments"}/${spec.record!.id}`;
  useEffect(()=>{const before=document.activeElement,dialog=ref.current;dialog?.showModal();return()=>{dialog?.close();if(before instanceof HTMLElement)before.focus();};},[]);
  async function submit(form:FormEvent<HTMLFormElement>){form.preventDefault();if(pending||uploading)return;const fd=new FormData(form.currentTarget);setPending(true);setError(null);
    const body=spec.mode==="topic"?{title:String(fd.get("title")??""),...(spec.channel?{state:fd.get("state")}: {})}:spec.mode==="delete"?{reason:String(fd.get("reason")??"")}:{body:String(fd.get("body")??""),attachment_ids:attachments};
    const method=spec.mode==="delete"?"DELETE":spec.mode==="topic"&&!spec.channel?"POST":"PATCH",signature=JSON.stringify([body,etag]),key=keys.current.get(signature)??crypto.randomUUID();keys.current.set(signature,key);
    try{await api(path,{method,body,key,etag:etag||undefined});await saved();close();}catch(e){setError(e);}finally{setPending(false);}
  }
  return <dialog ref={ref} className="confirm-dialog discussion-dialog" aria-labelledby="discussion-dialog-title" onCancel={e=>{e.preventDefault();if(!pending)close();}}><form onSubmit={e=>void submit(e)}><h2 id="discussion-dialog-title">{spec.title}</h2>
    {spec.mode==="topic"?<><label htmlFor="topic-title">{t.title}</label><input id="topic-title" name="title" required maxLength={160} defaultValue={spec.channel?.title??""}/>{spec.channel&&<><label htmlFor="topic-state">{t.state}</label><select id="topic-state" name="state" defaultValue={spec.channel.state}><option value="open">{t.open}</option><option value="archived">{t.archived}</option></select></>}</>:spec.mode==="delete"?<><p>{t.deleteHint}</p><label htmlFor="moderation-reason">{t.reason}</label><input id="moderation-reason" name="reason" maxLength={1000} required={!spec.record?.author_is_self||spec.record?.allowed_actions.includes("edit")===false}/></>:<><label htmlFor="edit-body">{t.message}</label><textarea id="edit-body" name="body" maxLength={10000} rows={6} defaultValue={spec.record?.body}/></>}
    {spec.mode==="edit"&&uploadContext&&event.allowed_actions.includes("media.upload")&&
      <Upload eventId={event.id} context={uploadContext} locale={locale} onBusy={setUploading}
        disabled={pending||attachments.length+(record?.attachments.length??0)>=10}
        onReady={id=>setAttachments(items=>[...items,id])}/>}
    {!!error&&<p role="alert" className="notice error">{errorText(error,t)}</p>}{latest!==null&&<div className="notice warning"><strong>{t.currentVersion}</strong><RichText body={latest}/></div>}
    {(spec.record||spec.channel)&&<button type="button" className="button secondary" onClick={()=>{void api<RecordDTO|Channel>(path).then(result=>{setEtag(result.data.etag);setLatest("body" in result.data?result.data.body:result.data.title);}).catch(setError);}}>{t.loadVersion}</button>}
    <div className="action-row"><button type="button" className="button secondary" disabled={pending} onClick={close}>{t.cancel}</button><button type="submit" className="button primary" disabled={pending||uploading}>{pending?t.sending:spec.mode==="delete"?t.confirm:t.save}</button></div></form></dialog>;
}

function Composer({event,locale,path,allowed,reply,clearReply,saved,comment=false}:{event:EventDTO;locale:Locale;path:string;allowed:boolean;reply:string|null;clearReply:()=>void;saved:()=>Promise<void>;comment?:boolean}){
  const t=discussionCopy(locale),identity=event.my_membership.id+path,initial=draftFor(identity),[body,setBody]=useState(initial.body),[pending,setPending]=useState(false),[error,setError]=useState<unknown>(null),attempt=useRef({...initial}),input=useRef<HTMLTextAreaElement>(null);
  const [attachments,setAttachments]=useState<string[]>([]),[uploading,setUploading]=useState(false);
  const params=new URLSearchParams(path.split("?")[1]);
  const contextType=comment?(params.get("parent_type")==="task"?"task":"cost_item"):"channel";
  const contextId=comment?params.get("parent_id")!:path.split("/")[4];
  const quote=useData<Message>(reply?`/events/${event.id}/messages/${reply}`:null);
  useEffect(()=>{if(reply)input.current?.focus();},[reply]);
  async function submit(form:FormEvent<HTMLFormElement>){form.preventDefault();if(pending||uploading||(!body.trim()&&!attachments.length))return;setPending(true);setError(null);
    const parent=new URLSearchParams(path.split("?")[1]);
    const target=comment?{body,attachment_ids:attachments,parent_type:parent.get("parent_type"),parent_id:parent.get("parent_id")}:{body,attachment_ids:attachments,reply_to_id:reply};
    if(attempt.current.body!==body||attempt.current.reply!==reply)attempt.current={body,reply,key:crypto.randomUUID()};saveDraft(identity,attempt.current);
    try{await api(path.split("?")[0],{method:"POST",body:target,key:attempt.current.key});clearDraft(identity);setBody("");setAttachments([]);clearReply();attempt.current={body:"",reply:null,key:crypto.randomUUID()};await saved();input.current?.focus();}catch(e){setError(e);}finally{setPending(false);}
  }
  if(!allowed)return <p className="notice warning">{t.readonly}</p>;
  return <form className="message-composer" onSubmit={e=>void submit(e)}>{reply&&<div className="reply-preview"><strong>{t.replying}</strong>{quote.data&&(quote.data.deleted?<p>{t.deleted}</p>:<RichText body={quote.data.body.slice(0,240)}/>)}<button type="button" className="text-link" disabled={pending} onClick={clearReply}>{t.cancelReply}</button></div>}
    <label htmlFor={comment?"comment-body":"message-body"}>{comment?t.comment:t.message}</label><textarea ref={input} id={comment?"comment-body":"message-body"} name="body" disabled={pending} maxLength={10000} rows={3} value={body} onChange={e=>{setBody(e.target.value);saveDraft(identity,{body:e.target.value,reply,key:crypto.randomUUID()});}} onKeyDown={e=>{if(e.key==="Enter"&&(e.ctrlKey||e.metaKey)){e.preventDefault();e.currentTarget.form?.requestSubmit();}}} aria-describedby="send-hint"/><small id="send-hint">{t.hint}</small>
    {event.allowed_actions.includes("media.upload")&&<Upload eventId={event.id} context={{context_type:contextType,context_id:contextId,binding_kind:comment?"comment":"message"}}
      locale={locale} disabled={pending||attachments.length>=10} onBusy={setUploading}
      onReady={id=>{setAttachments(items=>[...items,id]);attempt.current.key=crypto.randomUUID();}}/>}
    {!!error&&<p role="alert" className="notice error">{errorText(error,t)}</p>}<button type="submit" className="button primary" disabled={pending||uploading||(!body.trim()&&!attachments.length)}>{pending?t.sending:t.send}</button>{pending&&<p role="status">{t.sending}</p>}</form>;
}

function RecordCard({record,event,locale,action,reply,jump,reload}:{record:RecordDTO;event:EventDTO;locale:Locale;action:(mode:"edit"|"delete",record:RecordDTO)=>void;reply?:(id:string)=>void;jump?:(id:string)=>void;reload:()=>void}){
  const t=discussionCopy(locale);
  return <article className="message-card" data-message-id={record.id}><div className="message-meta"><strong>{author(record,t)}</strong><time dateTime={record.created_at}>{stamp(record.created_at,locale,event.timezone??"Europe/Berlin")}</time>{record.edited_at&&<span>{t.edited}</span>}</div>
    {"reply_preview" in record&&record.reply_preview&&<button type="button" className="reply-preview quote-button" aria-label={t.quote} onClick={()=>jump?.(record.reply_preview!.id)}>{record.reply_preview.deleted?t.deleted:record.reply_preview.body}</button>}
    {record.deleted?<p className="deleted-message">{t.deleted}</p>:<RichText body={record.body}/>}
    <Files rows={record.attachments} locale={locale} reload={reload}/>
    <div className="action-row">{reply&&!record.deleted&&<button className="text-link" onClick={()=>reply(record.id)}>{t.reply}</button>}{record.allowed_actions.includes("edit")&&<button className="text-link" onClick={()=>action("edit",record)}>{t.edit}</button>}{record.allowed_actions.includes("delete")&&<button className="text-link" onClick={()=>action("delete",record)}>{t.remove}</button>}</div></article>;
}

function Thread({channel,event,locale}:{channel:Channel;event:EventDTO;locale:Locale}){
  const t=discussionCopy(locale),path=`/events/${event.id}/channels/${channel.id}/messages`,[data,setData]=useState<MessagePage|null>(null),[error,setError]=useState<unknown>(null),[dialog,setDialog]=useState<DialogSpec|null>(null),[reply,setReply]=useState<string|null>(draftFor(event.my_membership.id+path).reply),[atBottom,setAtBottom]=useState(true),log=useRef<HTMLDivElement>(null),pages=useRef(1),anchor=useRef<string|null>(null),items=useRef<Message[]>([]),serial=useRef(0),sticky=useRef(true),position=useRef<{id:string;y:number}|null>(null),jumpTarget=useRef<string|null>(null);
  const reload=useCallback(async()=>{
    const request=++serial.current;const root=log.current;
    if(root&&!sticky.current){const visible=Array.from(root.querySelectorAll<HTMLElement>("[data-message-id]")).find(el=>el.getBoundingClientRect().bottom>=root.getBoundingClientRect().top);if(visible)position.current={id:visible.dataset.messageId!,y:visible.getBoundingClientRect().top};}
    try{
      const result=await api<MessagePage>(path+(anchor.current?"?anchor_id="+anchor.current:""));let cursor=result.data.next_cursor;let rows=[...result.data.items],count=1;const oldest=items.current[0]?.id;
      while(cursor&&(count<pages.current||!!oldest&&!rows.some(row=>row.id===oldest))){const extra=await api<MessagePage>(path+"?cursor="+encodeURIComponent(cursor));rows.push(...extra.data.items);cursor=extra.data.next_cursor;count++;}
      rows=Array.from(new Map(rows.map(row=>[row.id,row])).values()).sort((a,b)=>a.position-b.position);
      if(request===serial.current){items.current=rows;setData({...result.data,items:rows,next_cursor:cursor});setError(null);setDialog(previous=>previous?.record&&!rows.find(row=>row.id===previous.record!.id)?.allowed_actions.includes(previous.mode)?null:previous);}
    }catch(e){if(request===serial.current){setError(e);if(e instanceof ApiError&&[401,403,404,410].includes(e.status)){setData(null);setDialog(null);items.current=[];clearDiscussionDrafts(event.id);}}}
  },[path,event.id,setDialog]);
  useEffect(()=>{void Promise.resolve().then(reload);const stop=watchRefresh(reload,path,()=>{serial.current++;setData(null);setDialog(null);items.current=[];});const invalidate=()=>{serial.current++;};return()=>{invalidate();stop();};},[reload,path]);
  useLayoutEffect(()=>{const root=log.current;if(!root||!data)return;if(jumpTarget.current){root.querySelector<HTMLElement>(`[data-message-id="${jumpTarget.current}"]`)?.scrollIntoView({block:"center"});jumpTarget.current=null;}else if(sticky.current&&!anchor.current)root.scrollTop=root.scrollHeight;else if(position.current){const el=root.querySelector<HTMLElement>(`[data-message-id="${position.current.id}"]`);if(el)root.scrollTop+=el.getBoundingClientRect().top-position.current.y;}position.current=null;},[data]);

  const last=data?.items.at(-1)?.id,marked=useRef("");
  useEffect(()=>{if(!last||!atBottom||document.visibilityState==="hidden"||marked.current===last||anchor.current)return;marked.current=last;void api(`/events/${event.id}/channels/${channel.id}/read`,{method:"POST",body:{last_message_id:last},key:crypto.randomUUID()}).catch(()=>{marked.current="";});},[last,atBottom,event.id,channel.id]);
  const chooseReply=(id:string|null)=>{setReply(id);const identity=event.my_membership.id+path;saveDraft(identity,{...draftFor(identity),reply:id,key:crypto.randomUUID()});};
  const newest=()=>{anchor.current=null;pages.current=1;items.current=[];sticky.current=true;setAtBottom(true);void reload();};
  const jump=(id:string)=>{anchor.current=id;pages.current=1;items.current=[];sticky.current=false;setAtBottom(false);jumpTarget.current=id;void reload();};
  return <section className="thread" aria-label={channelName(channel,t)}><div className="heading-actions"><h3>{channelName(channel,t)}</h3><button className="button secondary" onClick={newest}>{t.latest}</button></div>{channel.state==="archived"&&<p className="notice warning">{t.archived}</p>}
    {!!error&&<p role="alert" className="notice error">{errorText(error,t)}</p>}{!data&&!error&&<p role="status">{t.loading}</p>}
    <div ref={log} className="chat-log" tabIndex={0} aria-label={t.messages} role="log" aria-live="polite" aria-relevant="additions text" onScroll={()=>{const root=log.current;if(root){const bottom=root.scrollHeight-root.scrollTop-root.clientHeight<48;sticky.current=bottom;setAtBottom(bottom);}}}>
      {data?.next_cursor&&<button className="button secondary load-older" onClick={()=>{sticky.current=false;setAtBottom(false);pages.current++;void reload();}}>{t.older}</button>}
      {data?.items.length===0&&<p className="empty-state">{t.empty}</p>}{data?.items.map(record=><RecordCard key={record.id} record={record} event={event} locale={locale} action={(mode,value)=>setDialog({title:mode==="edit"?t.edit:t.remove,mode,record:value})} reply={channel.allowed_actions.includes("send")?chooseReply:undefined} jump={jump} reload={reload}/>)}
    </div><Composer key={channel.id} event={event} locale={locale} path={path} allowed={channel.allowed_actions.includes("send")} reply={reply} clearReply={()=>chooseReply(null)} saved={async()=>{sticky.current=true;anchor.current=null;await reload();}}/>
    {dialog&&dialogAllowed(dialog,event,channel)&&<Dialog spec={dialog} event={event} locale={locale} close={()=>setDialog(null)} saved={reload}/>}</section>;
}

export default function Discussions({event,locale,channelId}:{event:EventDTO;locale:Locale;channelId?:string}){
  const t=discussionCopy(locale),path=`/events/${event.id}/channels`,[dialog,setDialog]=useState<DialogSpec|null>(null),r=useData<ChannelPage>(path,value=>setDialog(previous=>previous&&!previous.channel&&!value.allowed_actions.includes("create")?null:previous),()=>setDialog(null)),detail=useData<Channel>(channelId?path+"/"+channelId:null,value=>setDialog(previous=>previous?.channel&&!value.allowed_actions.includes("edit")?null:previous),()=>setDialog(null));
  const readable=canRead(event),channel=channelId?detail.data:r.data?.general;
  useEffect(()=>{if(!readable||!event.modules.discussions)clearDiscussionDrafts(event.id);},[readable,event.id,event.modules.discussions]);
  if(!readable)return <p role="alert" className="notice error">{t.disabled}</p>;
  return <><h2>{t.chat}</h2>{!!r.error&&<p role="alert" className="notice error">{errorText(r.error,t)}</p>}<nav className="channel-nav" aria-label={t.topics}>{r.data?.general&&<Link href={`/${locale}/events/${event.id}/chat`} aria-current={!channelId?"page":undefined}>{channelName(r.data.general,t)}{r.data.general.unread_count>0&&<span className="unread-badge">{r.data.general.unread_count} {t.unread}</span>}</Link>}{(r.data?.items??[]).map(item=><Link key={item.id} href={`/${locale}/events/${event.id}/chat/${item.id}`} aria-current={channelId===item.id?"page":undefined}>{item.title}{item.state==="archived"&&" · "+t.archived}{item.unread_count>0&&<span className="unread-badge">{item.unread_count} {t.unread}</span>}</Link>)}</nav>
    {r.data?.allowed_actions.includes("create")&&<button className="button secondary" onClick={()=>setDialog({title:t.newTopic,mode:"topic"})}>{t.newTopic}</button>}
    {r.data?.next_cursor&&<button className="button secondary" onClick={()=>void r.more()}>{t.more}</button>}
    {!!detail.error&&<p role="alert">{errorText(detail.error,t)}</p>}{channel?.allowed_actions.includes("edit")&&<button className="button secondary" onClick={()=>setDialog({title:t.editTopic,mode:"topic",channel})}>{t.editTopic}</button>}
    {channel&&<Thread key={channel.id} channel={channel} event={event} locale={locale}/>}{dialog&&dialogAllowed(dialog,event,channel)&&<Dialog spec={dialog} event={event} locale={locale} close={()=>setDialog(null)} saved={async()=>{await r.reload();await detail.reload();}}/>}</>;
}

export function TaskDiscussion({event,locale,taskId}:{event:EventDTO;locale:Locale;taskId:string}){
  const t=discussionCopy(locale),task=useData<S["TaskDTO"]>(`/events/${event.id}/tasks/${taskId}`);
  return <><Link className="text-link" href={`/${locale}/events/${event.id}/preparation/tasks`}>← {t.backTasks}</Link><h2>{t.taskDetails}</h2>
    {!!task.error&&<p role="alert">{errorText(task.error,t)}</p>}
    {task.data&&(event.modules.tasks||["owner","coorganizer"].includes(event.my_membership.role))&&<div className="panel"><h3>{task.data.title}</h3><p>{task.data.description}</p>
      <ParentFiles event={event} locale={locale} kind="task" parentId={taskId}
        endpoint={"/events/"+event.id+"/tasks/"+taskId} etag={task.data.etag}
        rows={task.data.attachments} editable={task.data.allowed_actions.includes("edit")} reload={()=>void task.reload()}/>
    </div>}
    <ParentComments event={event} locale={locale} parentType="task" parentId={taskId}/>
  </>;
}

export function ParentComments({event,locale,parentType,parentId}:{event:EventDTO;locale:Locale;parentType:"task"|"cost_item";parentId:string}){
  const parentModule=parentType==="task"?"tasks":"finances",organizer=["owner","coorganizer"].includes(event.my_membership.role);
  const readable=canRead(event)&&(event.modules[parentModule]||organizer);
  useEffect(()=>{if(!readable)clearDiscussionDrafts(event.id);},[readable,event.id]);
  if(!readable)return <p role="alert">{discussionCopy(locale).disabled}</p>;
  const path=`/events/${event.id}/comments?parent_type=${parentType}&parent_id=${parentId}`;
  return <CommentThread key={path} event={event} locale={locale} path={path}/>;
}

function CommentThread({event,locale,path}:{event:EventDTO;locale:Locale;path:string}){
  const t=discussionCopy(locale),[dialog,setDialog]=useState<DialogSpec|null>(null);
  const comments=useData<CommentPage>(path,value=>setDialog(previous=>previous?.record&&!value.items.find(row=>row.id===previous.record!.id)?.allowed_actions.includes(previous.mode)?null:previous),()=>{
    setDialog(null);
    clearDraft(event.my_membership.id+path);
  });
  return <>
    <section className="task-comments"><h3>{t.comments}</h3>{!!comments.error&&<p role="alert">{errorText(comments.error,t)}</p>}{comments.data?.items.length===0&&<p>{t.emptyComments}</p>}{comments.data?.items.slice().reverse().map(record=><RecordCard key={record.id} record={record} event={event} locale={locale} action={(mode,value)=>setDialog({mode,title:mode==="edit"?t.edit:t.remove,record:value})} reload={comments.reload}/>)}{comments.data?.next_cursor&&<button className="button secondary" onClick={()=>void comments.more()}>{t.more}</button>}{comments.data&&<Composer event={event} locale={locale} path={path} allowed={comments.data.allowed_actions.includes("create")} reply={null} clearReply={()=>{}} saved={comments.reload} comment/>}</section>
    {dialog&&dialogAllowed(dialog,event)&&comments.data?.items.find(row=>row.id===dialog.record?.id)?.allowed_actions.includes(dialog.mode)&&<Dialog spec={dialog} event={event} locale={locale} close={()=>setDialog(null)} saved={comments.reload}/>}</>;
}

export function EventHistory({event,locale}:{event:EventDTO;locale:Locale}){
  const t=discussionCopy(locale),r=useData<Page<S["HistoryDTO"]>>(`/events/${event.id}/history`);
  return <><h2>{t.history}</h2>{!r.data&&!r.error&&<p role="status">{t.loading}</p>}{!!r.error&&<p role="alert">{errorText(r.error,t)}</p>}<div className="panel history-list">{r.data?.items.length===0&&<p>{t.emptyHistory}</p>}{r.data?.items.map(row=><article className="list-row" key={row.id}><div><p>{historyLabel(row.action,locale)}</p><small>{row.actor_is_self?t.self:row.actor_name||t.participant} · {stamp(row.created_at,locale,event.timezone??"Europe/Berlin")}</small></div>{row.path&&<Link aria-label={historyLabel(row.action,locale)} href={`/${locale}/${row.path}`}>→</Link>}</article>)}</div>{r.data?.next_cursor&&<button className="button secondary" onClick={()=>void r.more()}>{t.more}</button>}</>;
}
