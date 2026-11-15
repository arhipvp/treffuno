"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, ApiError, type Account } from "@/lib/api";
import { flowForCreation, recordCreated, useMeasurementOpening, useMeasurementResult } from "@/lib/measurement";
import type { components } from "@/lib/api-schema";
import { eventCopy, type EventCopy } from "@/lib/events-copy";
import type { Locale } from "@/lib/i18n";
import { clearToken } from "@/lib/token";
import Discussions, { TaskDiscussion, EventHistory } from "./Discussions";
import { discussionCopy } from "@/lib/discussion-copy";
import Preparation, { MyPreparation } from "./Preparation";
import { useResource, type Resource } from "@/lib/use-resource";
import FinanceWorkspace from "./FinanceWorkspace";
import Album, { IdentityMedia, Picture } from "./Materials";
import { ExportActions } from "./DataRights";
import { EventNotifications, GuestNotifications } from "./Notifications";
import { materialsCopy } from "@/lib/materials-copy";
import { financeCopy } from "@/lib/finance-copy";
import { preparationCopy } from "@/lib/preparation-copy";

type Schema=components["schemas"];
type Event=Schema["EventDTO"];
type Member=Schema["MemberDTO"];
type Invite=Schema["InvitationDTO"];
type Contact=Schema["ContactDTO"];
type Block=Schema["BlockDTO"];
type Profile=Schema["AccountSummary"];
type Preview=Schema["PreviewDTO"];
type Settings=Schema["SettingsDTO"];
type Policy=Schema["PolicyDTO"];
type Ownership=Schema["OwnershipDTO"];
type InviteLink=Schema["LinkDTO"];
type Page<T>={items:T[];next_cursor:string|null};
type Options=NonNullable<Parameters<typeof api>[1]>;
type Context={locale:Locale;t:EventCopy;href:(path:string)=>string};

function describe(error:unknown,t:EventCopy) {
  if(!(error instanceof ApiError))return t.network;
  const map:Record<string,string>={
    AUTHENTICATION_REQUIRED:t.signIn,EMAIL_VERIFICATION_REQUIRED:t.verifyFirst,ACCESS_DENIED:t.denied,NOT_FOUND:t.denied,
    INVITE_UNAVAILABLE:t.invalidLink,OFFER_UNAVAILABLE:t.invalidLink,OWNERSHIP_UNAVAILABLE:t.invalidLink,
    REVISION_CHANGED:t.conflict,WAITLIST_CHANGED:t.conflict,IDEMPOTENCY_CONFLICT:t.conflict,
    CAPACITY_CHANGED:t.capacityError,CAPACITY_BELOW_OCCUPANCY:t.capacityError,COMPANIONS_LIMIT:t.companionError,
    COMPANIONS_BELOW_OCCUPANCY:t.companionError,LOCAL_TIME_INVALID:t.invalidTime,LOCAL_TIME_AMBIGUOUS:t.ambiguousTime,
    EVENT_READ_ONLY:t.readonly,EVENT_STATE_CONFLICT:t.readonly,RATE_LIMITED:t.limit,AUTH_INVALID:t.passwordError,
    FEATURE_GATED:t.manualHint,DEPENDENCY_UNAVAILABLE:t.network,NETWORK_ERROR:t.network,
  };
  return map[error.code]??t.generic;
}
function useOperations(t:EventCopy) {
  const [pending,setPending]=useState(false),[error,setError]=useState<unknown>(null),[success,setSuccess]=useState("");
  const noticeId=useId();
  useEffect(()=>{
    if(!error)return;
    const field=error instanceof ApiError?error.fields[0]?.field:undefined;
    const name=field==="starts_at"?"starts_local":field==="ends_at"?"ends_local":field;
    const input=name?document.getElementsByName(name)[0]:null;
    const target=input instanceof HTMLElement?input:document.getElementById(noticeId);
    const previous=input?.getAttribute("aria-describedby");
    if(input){input.setAttribute("aria-invalid","true");input.setAttribute("aria-describedby",noticeId);}
    target?.focus();
    return()=>{if(input){input.removeAttribute("aria-invalid");if(previous)input.setAttribute("aria-describedby",previous);else input.removeAttribute("aria-describedby");}};
  },[error,noticeId]);
  const keys=useRef(new Map<string,string>());
  async function write<T>(path:string,options:Options={}) {
    const signature=JSON.stringify([path,options]);
    const key=keys.current.get(signature)??crypto.randomUUID();keys.current.set(signature,key);
    const result=await api<T>(path,{method:"POST",...options,key});
    keys.current.delete(signature);return result;
  }
  async function perform(action:()=>Promise<void>) {
    if(pending)return;
    setPending(true);setError(null);setSuccess("");
    try{await action();}catch(e){setError(e);}finally{setPending(false);}
  }
  return {pending,error,success,setSuccess,write,perform,notice:<>{error&&<div id={noticeId} tabIndex={-1} className="notice error" role="alert">{describe(error,t)}</div>}{success&&<div className="notice success" role="status">{success}</div>}</>};
}
function Heading({title,intro}:{title:string;intro?:string}) {return <div className="page-heading"><span className="eyebrow">TREFFUNO</span><h1>{title}</h1>{intro&&<p>{intro}</p>}</div>;}
function Field({name,label,type="text",value="",hint,required=false,max,min,disabled=false}:{name:string;label:string;type?:string;value?:string|number;hint?:string;required?:boolean;max?:number;min?:number;disabled?:boolean}) {
  return <div className="field"><label htmlFor={name}>{label}</label><input id={name} name={name} type={type} defaultValue={value} required={required} maxLength={max} min={min} disabled={disabled} autoComplete={type==="password"?"current-password":undefined} aria-describedby={hint?name+"-hint":undefined}/>{hint&&<small id={name+"-hint"}>{hint}</small>}</div>;
}
function Submit({pending,t,label}:{pending:boolean;t:EventCopy;label?:string}) {return <button type="submit" className="button primary" disabled={pending}>{pending?t.busy:label??t.save}</button>;}
function submit(e:FormEvent<HTMLFormElement>,action:(fd:FormData)=>void){e.preventDefault();action(new FormData(e.currentTarget));}
function str(fd:FormData,key:string){return String(fd.get(key)??"");}
function num(fd:FormData,key:string){return Number(fd.get(key)??0);}
function stateName(t:EventCopy,state:string){return t[state as keyof EventCopy]??t.generic;}
function date(value:string|null|undefined,zone:string,locale:Locale) {return value?new Intl.DateTimeFormat(locale,{dateStyle:"medium",timeStyle:"short",timeZone:zone}).format(new Date(value)):"";}
function More({resource,t}:{resource:Resource<Page<unknown>>;t:EventCopy}) {return resource.data?.next_cursor?<button className="button secondary" onClick={resource.more}>{t.more}</button>:null;}
function ResourceError({resource,t}:{resource:{error:unknown;loading:boolean};t:EventCopy}) {return <>{resource.loading&&<p role="status">{t.loading}</p>}{resource.error&&<div role="alert" className="notice error">{describe(resource.error,t)}</div>}</>;}

type DialogSpec={title:string;message:string;fields?:ReactNode;run:(fd:FormData)=>Promise<void>};
function Dialog({spec,close,t}:{spec:DialogSpec;close:()=>void;t:EventCopy}) {
  const ref=useRef<HTMLDialogElement>(null),ops=useOperations(t);
  useEffect(()=>{
    const element=ref.current,previous=document.activeElement;
    element?.showModal();
    return ()=>{element?.close();if(previous instanceof HTMLElement)previous.focus();};
  },[]);
  return <dialog ref={ref} className="confirm-dialog" aria-labelledby="dialog-title" onCancel={e=>{e.preventDefault();if(!ops.pending)close();}}>
    <form onSubmit={e=>submit(e,fd=>void ops.perform(async()=>{await spec.run(fd);close();}))}>
      <h2 id="dialog-title">{spec.title}</h2><p>{spec.message}</p>{spec.fields}{ops.notice}
      <div className="action-row"><button className="button secondary" type="button" disabled={ops.pending} onClick={close}>{t.cancel}</button><Submit pending={ops.pending} t={t} label={t.confirm}/></div>
    </form></dialog>;
}
function LinkResult({link,kind,ctx}:{link:InviteLink;kind:"i"|"join";ctx:Context}) {
  const [copied,setCopied]=useState(false),t=ctx.t;
  const value=typeof window!=="undefined"?window.location.origin+ctx.href(kind+"/"+link.id)+"#token="+link.token:"";
  return <div className="notice link-result"><label htmlFor="generated-link">{t.link}</label><input id="generated-link" readOnly value={value} onFocus={e=>e.currentTarget.select()}/>
    <button className="button secondary" onClick={()=>{void navigator.clipboard.writeText(value).then(()=>setCopied(true)).catch(()=>document.getElementById("generated-link")?.focus());}}>{copied?t.copied:t.copy}</button></div>;
}

export default function EventsWorkspace({locale,path,account,token}:{locale:Locale;path:string;account:Account|null;token:string}) {
  const ctx:Context={locale,t:eventCopy(locale),href:p=>"/"+locale+"/"+p};
  if(path.startsWith("i/")||path.startsWith("join/"))return <PublicInvitation key={path} ctx={ctx} path={path} account={account} token={token}/>;
  if(!account)return null;
  if(path==="contacts")return <Contacts ctx={ctx}/>;
  if(path==="events/new")return <CreateEvent ctx={ctx} account={account}/>;
  if(path==="events")return <Dashboard ctx={ctx} account={account}/>;
  const [,id,...parts]=path.split("/"),section=parts.join("/");
  return <EventWorkspace key={id+section} ctx={ctx} id={id} section={section} account={account}/>;
}

function CreateEvent({ctx,account}:{ctx:Context;account:Account}) {
  useMeasurementOpening(account,ctx.locale,"event_create",true);
  return <section className="account-page"><Heading title={ctx.t.create} intro={ctx.t.dateHint}/><EventEditor ctx={ctx} account={account}/></section>;
}

function Dashboard({ctx,account}:{ctx:Context;account:Account}) {
  const {t,href}=ctx,events=useResource<Page<Event>>("/events"),inbox=useResource<Page<Invite>>("/me/invitations"),ops=useOperations(t);
  useMeasurementOpening(account,ctx.locale,"events",!!events.data);
  const router=useRouter();
  return <section className="account-page"><div className="heading-actions"><Heading title={t.events} intro={t.intro}/><Link href={href("events/new")} className="button primary">{t.create}</Link></div>
    <ResourceError resource={events} t={t}/><div className="event-grid">{events.data?.items.map(e=><Link className="panel event-card" href={href("events/"+e.id)} key={e.id}><span className="status-pill">{stateName(t,e.lifecycle??"draft")}</span><h2>{e.title}</h2><p>{date(e.starts_at,e.timezone??"Europe/Berlin",ctx.locale)||t.noDate}</p><p>{e.city||t.noPlace}</p></Link>)}</div>
    {events.data?.items.length===0&&<div className="panel empty-state"><h2>{t.empty}</h2><Link className="text-link" href={href("events/new")}>{t.create} →</Link></div>}
    <More resource={events} t={t}/><h2 className="section-title">{t.inbox}</h2><ResourceError resource={inbox} t={t}/>{ops.notice}
    <div className="panel list-panel">{inbox.data?.items.length===0&&<p>{t.noInvites}</p>}{inbox.data?.items.map(inv=><article className="list-row" key={inv.id}>
      <div><h3>{inv.preview.title}</h3><p>{inv.preview.organizer_name} · {stateName(t,inv.state)}</p><small>{date(inv.preview.starts_at,inv.preview.timezone,ctx.locale)||t.noDate}</small></div>
      <div className="action-row">{inv.claimable?<button className="button primary" disabled={ops.pending} onClick={()=>void ops.perform(async()=>{const r=await ops.write<Member>("/guest-invitations/"+inv.id+"/claim",{body:{}});ops.setSuccess(t.claimDone);inbox.reload();events.reload();if(r.data.state==="accepted")router.push(href("events/"+inv.event_id));})}>{t.claim}</button>:
        <Link className="button secondary" href={href("events/"+inv.event_id+"/invitation/"+inv.id)}>{t.overview} →</Link>}</div>
    </article>)}</div><More resource={inbox} t={t}/><MyPreparation locale={ctx.locale}/></section>;
}

function EventEditor({ctx,event,etag,onSaved,account}:{ctx:Context;event?:Event;etag?:string;onSaved?:()=>void;account?:Account}) {
  const {t,locale,href}=ctx,router=useRouter(),ops=useOperations(t);
  const canInfo=!event||event.allowed_actions.includes("event.info.write"),canSchedule=!event||event.allowed_actions.includes("event.schedule.write");
  const [initial]=useState(event),[baseTag,setBaseTag]=useState(etag),[latest,setLatest]=useState<{data:Event;etag:string}|null>(null);
  const submittedFlow=useRef<string|null|undefined>(undefined);
  function local(value:string|null|undefined) {
    if(!value)return "";
    const pieces=new Intl.DateTimeFormat("sv-SE",{timeZone:initial?.timezone??"Europe/Berlin",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date(value));
    return pieces.replace(" ","T");
  }
  async function save(fd:FormData,tag=baseTag) {
    const body:Record<string,unknown>={};
    for(const key of ["title","description","timezone","city","venue","online_url"] as const) {
      if(key==="timezone"?!canSchedule:!canInfo)continue;const val=str(fd,key);if(!initial||val!==(initial[key]??""))body[key]=val;
    }
    for(const side of canSchedule?["starts","ends"] as const:[]) {
      const value=str(fd,side+"_local");
      if(!initial||value!==local(initial[side+"_at" as "starts_at"|"ends_at"])||body.timezone!==undefined) {
        body[side+"_local"]=value||null;
        if(value&&str(fd,side+"_fold")!=="")body[side+"_fold"]=num(fd,side+"_fold");
      }
    }
    if(initial&&Object.keys(body).length===0){ops.setSuccess(t.saved);return;}
    if (!initial && submittedFlow.current === undefined) submittedFlow.current = await flowForCreation(account);
    const flow = submittedFlow.current ?? null;
    if (flow) body.measurement_flow_id = flow;
    try {
      const result=await ops.write<Event>(initial?"/events/"+initial.id:"/events",{method:initial?"PATCH":"POST",body,etag:tag});
      setLatest(null);setBaseTag(result.etag);ops.setSuccess(t.saved);
      if(initial)onSaved?.();else {
        recordCreated(account,result.data.id,flow,result.operationId);
        router.push(href("events/"+result.data.id));
      }
    }catch(error){
      if(initial&&error instanceof ApiError&&error.status===409){const current=await api<Event>("/events/"+initial.id);setLatest(current);}
      throw error;
    }
  }
  return <div className="panel"><form id="event-editor" onSubmit={e=>submit(e,fd=>void ops.perform(()=>save(fd)))}>
    <Field name="title" label={t.title} value={initial?.title??""} max={160} required disabled={!canInfo}/>
    <div className="field"><label htmlFor="description">{t.description}</label><textarea id="description" name="description" defaultValue={initial?.description??""} disabled={!canInfo} maxLength={10000} rows={4}/></div>
    <Field name="timezone" label={t.timezone} value={initial?.timezone??"Europe/Berlin"} disabled={!canSchedule} required max={80}/>
    <div className="two-fields">{(["starts","ends"] as const).map(side=><div key={side}><Field name={side+"_local"} label={side==="starts"?t.start:t.end} type="datetime-local" value={local(initial?.[side+"_at" as "starts_at"|"ends_at"])} hint={t.optional} disabled={!canSchedule}/>
      <div className="field"><label htmlFor={side+"_fold"}>{t.fold} · {side==="starts"?t.start:t.end}</label><select name={side+"_fold"} id={side+"_fold"} disabled={!canSchedule} defaultValue=""><option value="">{t.choose}</option><option value="0">{t.earlier}</option><option value="1">{t.later}</option></select></div></div>)}</div>
    <Field name="city" label={t.city} value={initial?.city??""} disabled={!canInfo} max={120}/><Field name="venue" label={t.venue} value={initial?.venue??""} disabled={!canInfo} max={500}/><Field name="online_url" label={t.online} type="url" value={initial?.online_url??""} disabled={!canInfo} max={2000}/>
    {ops.notice}{latest&&<div className="notice warning"><h3>{t.latest}</h3><p>{latest.data.title} · {latest.data.city||t.noPlace} · {date(latest.data.starts_at,latest.data.timezone??"Europe/Berlin",locale)||t.noDate}</p>
      <button className="button secondary" type="button" onClick={()=>void ops.perform(async()=>{const form=document.getElementById("event-editor") as HTMLFormElement;await save(new FormData(form),latest.etag);})}>{t.overwrite}</button></div>}
    <div className="action-row"><Submit pending={ops.pending} t={t}/><Link className="text-link" href={href(initial?"events/"+initial.id:"events")}>{t.cancel}</Link></div>
  </form></div>;
}

function EventWorkspace({ctx,id,section,account}:{ctx:Context;id:string;section:string;account:Account}) {
  if(section.split("/")[0]==="invitation")return <AccountInvitation ctx={ctx} eventId={id}/>;
  return <AuthorizedEvent ctx={ctx} id={id} section={section} account={account}/>;
}
function AuthorizedEvent({ctx,id,section,account}:{ctx:Context;id:string;section:string;account:Account}) {
  const {t,href}=ctx,r=useResource<Event>("/events/"+id),ops=useOperations(t),[dialog,setDialog]=useState<DialogSpec|null>(null),router=useRouter();
  const e=r.data,allowed=(right:string)=>e?.allowed_actions.includes(right)??false;
  useMeasurementResult(account,id,!!e&&!section);
  const finance=financeCopy(ctx.locale);
  const financeSection=/^(costs|balances|transfers)(?:\/|$)/.test(section);
  const financeAccess=Boolean(e?.allowed_actions.includes("finances.view")&&(e.modules.finances||["owner","coorganizer"].includes(e.my_membership.role)));
  function stateAction(action:string,title:string,message:string) {
    setDialog({title,message,fields:action==="cancel"?<Field name="reason" label={t.reason} required max={1000}/>:null,run:async fd=>{
      await ops.write("/events/"+id+"/"+action,{body:{reason:str(fd,"reason")},etag:r.etag});r.reload();
    }});
  }
  return <section className="account-page"><Link className="text-link" href={href("events")}>← {t.backEvents}</Link><ResourceError resource={r} t={t}/>
    {e&&<><div className="heading-actions"><Heading title={e.title??""} intro={stateName(t,e.lifecycle??"draft")}/><span className="status-pill">{stateName(t,e.my_membership.role)}</span></div>
    <nav className="event-nav" aria-label={t.overview}><Link href={href("events/"+id)} aria-current={!section?"page":undefined}>{t.overview}</Link>
      <Link href={href("events/"+id+"/preparation/program")} aria-current={section.startsWith("preparation")?"page":undefined}>{preparationCopy(ctx.locale).preparation}</Link>
      {(e.modules.discussions||["owner","coorganizer"].includes(e.my_membership.role))&&<Link href={href("events/"+id+"/chat")} aria-current={section.startsWith("chat")?"page":undefined}>{discussionCopy(ctx.locale).chat}</Link>}
      {allowed("album.view")&&(e.modules.album||["owner","coorganizer"].includes(e.my_membership.role))&&
        <Link href={href("events/"+id+"/photos")} aria-current={section==="photos"?"page":undefined}>{materialsCopy(ctx.locale).album}</Link>}
      {financeAccess&&<><Link href={href("events/"+id+"/costs")} aria-current={section.startsWith("costs")?"page":undefined}>{finance.costs}</Link>
        <Link href={href("events/"+id+"/balances")} aria-current={/^(balances|transfers)/.test(section)?"page":undefined}>{finance.balances}</Link></>}
      {allowed("history.view")&&<Link href={href("events/"+id+"/history")} aria-current={section==="history"?"page":undefined}>{discussionCopy(ctx.locale).history}</Link>}
      {allowed("members.view")&&<Link href={href("events/"+id+"/people")} aria-current={section==="people"?"page":undefined}>{t.people}</Link>}
      {allowed("members.invite")&&<Link href={href("events/"+id+"/invitations")} aria-current={section==="invitations"?"page":undefined}>{t.invitations}</Link>}
      {allowed("event.settings.write")&&<Link href={href("events/"+id+"/settings")} aria-current={section==="settings"?"page":undefined}>{t.settings}</Link>}</nav>
    {ops.notice}
    {section==="photos"?<Album key={JSON.stringify([e.allowed_actions,e.modules.album])} event={e} locale={ctx.locale}/>:financeSection?(financeAccess?<FinanceWorkspace key={JSON.stringify([e.finance_scope,e.allowed_actions,e.modules.finances])} event={e} section={section} locale={ctx.locale}/>:<p role="alert">{finance.denied}</p>):section.startsWith("chat")?<Discussions event={e} locale={ctx.locale} channelId={section.split("/")[1]}/>:section==="history"?<EventHistory event={e} locale={ctx.locale}/>:section.startsWith("preparation/tasks/")?<TaskDiscussion event={e} locale={ctx.locale} taskId={section.split("/")[2]}/>:section.startsWith("preparation")?<Preparation event={e} locale={ctx.locale} section={section.split("/")[1]??"program"} reloadEvent={r.reload}/>:section==="edit"?<EventEditor ctx={ctx} event={e} etag={r.etag} onSaved={()=>router.push(href("events/"+id))}/>:
      section==="settings"?<EventSettings ctx={ctx} event={e} reload={r.reload}/>:
      section==="people"?allowed("members.view")?<People ctx={ctx} event={e} eventTag={r.etag} reload={r.reload}/>:<p role="status">{t.denied}</p>:
      section==="invitations"?<Invitations ctx={ctx} event={e} reload={r.reload}/>:
      <><IdentityMedia eventId={e.id} currentId={e.cover_attachment_id} locale={ctx.locale} etag={r.etag}
        editable={allowed("event.info.write")&&allowed("media.upload")&&["draft","planning","completed"].includes(e.lifecycle??"")} onSaved={r.reload}/>
      <div className="panel event-information"><div className="event-facts"><p><strong>{date(e.starts_at,e.timezone??"Europe/Berlin",ctx.locale)||t.noDate}</strong>{e.ends_at&&<> — {date(e.ends_at,e.timezone??"Europe/Berlin",ctx.locale)}</>}<small>{e.timezone}</small></p><p>{e.city||t.noPlace}{e.venue&&<><br/>{e.venue}</>}{e.online_url&&<><br/><a href={e.online_url} rel="noreferrer" target="_blank">{t.online} ↗</a></>}</p></div>
        {e.description&&<p className="preserve-lines">{e.description}</p>}<p>{t.occupied}: {e.occupied_seats}{e.capacity?" / "+e.capacity:""}</p>
        {(allowed("event.info.write")||allowed("event.schedule.write"))&&["draft","planning","completed"].includes(e.lifecycle??"")&&<Link className="button secondary" href={href("events/"+id+"/edit")}>{t.edit}</Link>}
      </div>
      {allowed("event.export")&&<ExportActions scope="event" eventId={id} locale={ctx.locale}/>}
      <EventNotifications locale={ctx.locale} eventId={e.id}
        calendarEnabled={e.calendar_enabled===true}
        calendarReady={!!e.starts_at&&e.my_membership.rsvp==="yes"&&["planning","completed","archived"].includes(e.lifecycle??"")}/>
      {e.lifecycle==="planning"&&<div className="panel"><RsvpForm ctx={ctx} member={e.my_membership} limits={e} path={"/events/"+id+"/participation"} after={()=>r.reload()}/></div>}
      {e.ownership_candidate&&<OwnershipCard ctx={ctx} event={e} reload={r.reload}/>}
      <div className="panel action-panel"><div className="action-row">
        {e.lifecycle==="draft"&&allowed("event.info.write")&&<button className="button primary" onClick={()=>void ops.perform(async()=>{await ops.write("/events/"+id+"/open",{body:{},etag:r.etag});r.reload();})}>{t.openPlanning}</button>}
        {e.lifecycle==="planning"&&allowed("event.archive")&&<button className="button secondary" onClick={()=>stateAction("complete",t.complete,t.danger)}>{t.complete}</button>}
        {["planning","completed"].includes(e.lifecycle??"")&&allowed("event.archive")&&<button className="button secondary" onClick={()=>stateAction("archive",t.archive,t.archiveHint)}>{t.archive}</button>}
        {["archived","cancelled"].includes(e.lifecycle??"")&&allowed("event.archive")&&<button className="button secondary" onClick={()=>stateAction("reopen",t.reopen,t.danger)}>{t.reopen}</button>}
        {["planning","completed","archived"].includes(e.lifecycle??"")&&allowed("event.cancel")&&<button className="button secondary" onClick={()=>stateAction("cancel",t.cancelEvent,t.cancelHint)}>{t.cancelEvent}</button>}
        {allowed("event.delete")&&<button className="button danger-button" onClick={()=>setDialog({title:t.deleteEvent,message:t.deleteHint,fields:<Field name="password" label={t.password} type="password" required max={128}/>,run:async fd=>{await api("/auth/reauthenticate",{method:"POST",body:{password:str(fd,"password")}});await ops.write("/events/"+id,{method:"DELETE",body:{},etag:r.etag});router.push(href("events"));}})}>{t.deleteEvent}</button>}
        {e.my_membership.role!=="owner"&&<button className="button secondary" onClick={()=>setDialog({title:t.leave,message:t.leaveHint,run:async()=>{await ops.write("/events/"+id+"/leave",{body:{},etag:e.my_membership.etag});router.push(href("events"));}})}>{t.leave}</button>}
      </div></div></>}
    </>}{dialog&&<Dialog spec={dialog} t={t} close={()=>setDialog(null)}/>}</section>;
}

function RsvpForm({ctx,member,limits,path,headers={},after}:{ctx:Context;member?:Member;limits:{allow_companions?:boolean;max_companions?:number;timezone?:string};path:string;headers?:Record<string,string>;after:()=>void}) {
  const {t}=ctx,ops=useOperations(t);
  if(member?.state==="offered")return <div><p>{t.seatOffer} {date(member.offer_expires_at,limits.timezone??"Europe/Berlin",ctx.locale)}</p>{ops.notice}<button className="button primary" disabled={ops.pending} onClick={()=>void ops.perform(async()=>{await ops.write(path+"/offer",{body:{},etag:member.etag});after();})}>{t.acceptOffer}</button><button className="button secondary" disabled={ops.pending} onClick={()=>void ops.perform(async()=>{await ops.write(path,{body:{response:"no",accompanying_adults:0,accompanying_children:0},etag:member.etag});after();})}>{t.no}</button></div>;
  return <form onSubmit={e=>submit(e,fd=>void ops.perform(async()=>{await ops.write(path,{body:{response:str(fd,"response"),accompanying_adults:num(fd,"adults"),accompanying_children:num(fd,"children")},etag:member?.etag,headers});ops.setSuccess(t.responseSaved);after();}))}>
    {member&&<p className="status-pill">{stateName(t,member.state)}</p>}
    <div className="rsvp-options"><label><input type="radio" name="response" value="yes" defaultChecked={member?.rsvp!=="no"}/> {t.yes}</label>{member?.role!=="owner"&&<label><input type="radio" name="response" value="no" defaultChecked={member?.rsvp==="no"}/> {t.no}</label>}</div>
    {limits.allow_companions&&<div className="two-fields"><Field name="adults" label={t.adults} type="number" min={0} value={member?.accompanying_adults??0}/><Field name="children" label={t.children} type="number" min={0} value={member?.accompanying_children??0}/></div>}
    {ops.notice}<Submit pending={ops.pending} t={t} label={t.answer}/>
    {member?.paused&&<div className="notice"><p>{t.paused}</p><button className="button secondary" type="button" onClick={()=>void ops.perform(async()=>{await ops.write(path+"/waitlist/resume",{body:{},etag:member.etag});after();})}>{t.resume}</button></div>}
  </form>;
}

function AccountInvitation({ctx,eventId}:{ctx:Context;eventId:string}) {
  const {t,href}=ctx,ops=useOperations(t),[dialog,setDialog]=useState<DialogSpec|null>(null);
  // The invitation UUID is public metadata, never a bearer secret.
  const invitationId=typeof window!=="undefined"?window.location.pathname.split("/").at(-1):"";
  const inv=useResource<Invite>(invitationId?"/me/invitations/"+invitationId:null),member=useResource<Member>("/events/"+eventId+"/participation");
  return <section className="reading-page"><ResourceError resource={inv} t={t}/><ResourceError resource={member} t={t}/>{inv.data&&<><Heading title={inv.data.preview.title} intro={t.invitedBy+" "+inv.data.preview.organizer_name}/><div className="panel"><PreviewDetails ctx={ctx} preview={inv.data.preview}/>
    {member.data?.state==="accepted"?<><Link className="button primary" href={href("events/"+eventId)}>{t.overview} →</Link><RsvpForm key={member.data.revision} ctx={ctx} member={member.data} limits={inv.data.preview} path={"/events/"+eventId+"/participation"} after={()=>{member.reload();inv.reload();}}/></>:
      (inv.data.state==="active"||inv.data.state==="responded")&&member.data?<RsvpForm key={member.data.revision} ctx={ctx} member={member.data??undefined} limits={inv.data.preview} path={"/events/"+eventId+"/participation"} after={()=>{member.reload();inv.reload();}}/>:<p>{t.invalidLink}</p>}
    {member.data?.state==="accepted"&&<><OwnershipCard ctx={ctx} event={{id:eventId,timezone:inv.data.preview.timezone}} memberId={member.data.id} reload={()=>{member.reload();inv.reload();}}/>
      {member.data.role!=="owner"&&<button className="button secondary" onClick={()=>setDialog({title:t.leave,message:t.leaveHint,run:async()=>{await ops.write("/events/"+eventId+"/leave",{body:{},etag:member.data!.etag});member.reload();inv.reload();}})}>{t.leave}</button>}</>}
  </div></>}{dialog&&<Dialog spec={dialog} t={t} close={()=>setDialog(null)}/>}</section>;
}
function PreviewDetails({ctx,preview}:{ctx:Context;preview:Preview}) {return <><p>{date(preview.starts_at,preview.timezone,ctx.locale)||ctx.t.noDate} · {preview.timezone}</p><p>{preview.city||ctx.t.noPlace}{preview.venue&&<><br/>{preview.venue}</>}</p>{preview.description&&<p className="preserve-lines">{preview.description}</p>}</>;}
function PublicInvitation({ctx,path,account,token}:{ctx:Context;path:string;account:Account|null;token:string}) {
  const {t,href}=ctx,[kind,id]=path.split("/"),guest=kind==="i",ops=useOperations(t),[sent,setSent]=useState<Schema["GuestResponseDTO"]|null>(null);
  const headers={ [guest?"X-Invitation-Token":"X-Share-Token"]:token },base=(guest?"/guest-invitations/":"/shared-invitations/")+id;
  const r=useResource<Preview>(token?base+"/preview":null,{method:"POST",body:{},headers});
  if(sent)return <section className="form-page"><Heading title={t.responseSaved} intro={stateName(t,sent.state)}/><div className="panel"><p>{t.accountHint}</p><div className="action-row"><Link className="button primary" href={href(account?"events":"auth/register")}>{account?t.inbox:t.register}</Link><Link className="text-link" href={href("auth/login")}>{t.signIn}</Link></div></div>
    {["accepted","waitlisted","offered"].includes(sent.state)&&<GuestNotifications locale={ctx.locale} base={base} receipt={sent.guest_receipt} accepted={sent.state==="accepted"}/>}
  </section>;
  if(!token)return <section className="form-page"><Heading title={t.invalidLink}/></section>;
  return <section className="form-page"><ResourceError resource={r} t={t}/>{r.data&&<><Heading title={r.data.title} intro={t.invitedBy+" "+r.data.organizer_name}/><div className="panel"><PreviewDetails ctx={ctx} preview={r.data}/>{ops.notice}
    {guest?<form onSubmit={e=>submit(e,fd=>void ops.perform(async()=>{const result=await ops.write<Schema["GuestResponseDTO"]>(base+"/respond",{body:{response:str(fd,"response"),display_name:str(fd,"display_name"),accompanying_adults:num(fd,"adults"),accompanying_children:num(fd,"children")},headers});setSent(result.data);clearToken(token);}))}>
      <Field name="display_name" label={t.displayName} value={r.data.display_name??""} max={80}/>{r.data.is_seat_offer&&<p>{t.seatOffer} {date(r.data.offer_expires_at,r.data.timezone,ctx.locale)} · {t.adults}: {r.data.accompanying_adults} · {t.children}: {r.data.accompanying_children}</p>}<div className="rsvp-options"><label><input type="radio" name="response" value="yes" defaultChecked/> {t.yes}</label><label><input type="radio" name="response" value="no"/> {t.no}</label></div>
      {r.data.allow_companions&&!r.data.is_seat_offer&&<div className="two-fields"><Field name="adults" label={t.adults} type="number" value={0} min={0}/><Field name="children" label={t.children} type="number" value={0} min={0}/></div>}<Submit pending={ops.pending} t={t} label={t.answer}/></form>:
      account?.email_verified?<RsvpForm ctx={ctx} limits={r.data} path={base+"/join"} headers={headers} after={()=>window.location.assign(href("events"))}/>:
        <><p>{account?t.verifyFirst:t.sharedHint}</p><div className="action-row"><Link className="button primary" href={href(account?"events":"auth/login")+(account?"":"?return_to="+encodeURIComponent(href(path)))}>{account?t.overview:t.signIn}</Link>{!account&&<Link className="text-link" href={href("auth/register")+"?return_to="+encodeURIComponent(href(path))}>{t.register}</Link>}</div></>}
  </div></>}</section>;
}

// Settings, people and contacts are kept separate so polling cannot overwrite an open form.
function EventSettings({ctx,event,reload}:{ctx:Context;event:Event;reload:()=>void}) {
  const {t}=ctx,r=useResource<Settings>("/events/"+event.id+"/settings"),policy=useResource<Policy>("/events/"+event.id+"/roles");
  const [dialog,setDialog]=useState<DialogSpec|null>(null),ops=useOperations(t);
  return <><ResourceError resource={r} t={t}/>{r.data&&["draft","planning","completed"].includes(event.lifecycle??"")&&<SettingsForm ctx={ctx} initial={r.data} etag={r.etag} eventId={event.id} after={()=>{r.reload();reload();}}/>}
    {event.my_membership.role==="owner"&&["draft","planning","completed"].includes(event.lifecycle??"")&&<><div className="panel"><h2>{t.visibility}</h2><p>{stateName(t,event.visibility??"personal")}</p>{ops.notice}
      <button className="button secondary" disabled={ops.pending} onClick={()=>void ops.perform(async()=>{const snapshot=await api<Event>("/events/"+event.id);setDialog({title:t.visibility,message:t.sharedHint,fields:<div className="field"><label htmlFor="visibility">{t.visibility}</label><select name="visibility" id="visibility" defaultValue={snapshot.data.visibility}><option value="personal">{t.personal}</option><option value="unlisted">{t.unlisted}</option></select></div>,run:async fd=>{await ops.write("/events/"+event.id+"/visibility",{method:"PUT",body:{visibility:str(fd,"visibility")},etag:snapshot.etag});reload();}});})}>{t.visibility}</button></div>
      {policy.data&&<PolicyForm ctx={ctx} eventId={event.id} initial={policy.data} etag={policy.etag} after={()=>{policy.reload();reload();}}/>}</>}
    {dialog&&<Dialog spec={dialog} t={t} close={()=>setDialog(null)}/>}</>;
}
function SettingsForm({ctx,initial,etag,eventId,after}:{ctx:Context;initial:Settings;etag:string;eventId:string;after:()=>void}) {
  const {t}=ctx,p=preparationCopy(ctx.locale),finance=financeCopy(ctx.locale),[base,setBase]=useState({initial,etag}),[latest,setLatest]=useState<{data:Settings;etag:string}|null>(null),ops=useOperations(t);
  const endpoint="/events/"+eventId+"/settings";
  async function save(fd:FormData,version=base.etag) {
    const values:Record<string,unknown>={capacity:str(fd,"capacity")===""?null:num(fd,"capacity"),
      allow_companions:fd.has("allow_companions"),max_companions:fd.has("allow_companions")?num(fd,"max_companions"):0,
      waitlist_enabled:fd.has("waitlist_enabled"),join_policy:str(fd,"join_policy"),invitation_preview_exact_location:fd.has("exact_location"),calendar_enabled:fd.has("calendar_enabled"),task_assignment_default:str(fd,"task_assignment_default"),share_policy:str(fd,"share_policy")};
    const modules={...base.initial.modules};for(const name of ["tasks","polls","bring","discussions","finances","album"])modules[name]=fd.has("module_"+name);
    const body=Object.fromEntries(Object.entries(values).filter(([key,value])=>value!==base.initial[key as keyof Settings]));
    if(JSON.stringify(modules)!==JSON.stringify(base.initial.modules))body.modules=modules;
    if(!Object.keys(body).length){ops.setSuccess(t.saved);return;}
    try {
      const result=await ops.write<Settings>(endpoint,{method:"PATCH",etag:version,body});
      setBase({initial:result.data,etag:result.etag});setLatest(null);ops.setSuccess(t.saved);after();
    }catch(error){if(error instanceof ApiError&&error.code==="REVISION_CHANGED")setLatest(await api<Settings>(endpoint));throw error;}
  }
  return <div className="panel"><form id="settings-editor" onSubmit={e=>submit(e,fd=>void ops.perform(()=>save(fd)))}>
    <h2>{t.settings}</h2><Field name="capacity" label={t.capacity} type="number" value={base.initial.capacity??""} min={1} hint={t.unlimited}/>
    <label className="check"><input type="checkbox" name="allow_companions" defaultChecked={base.initial.allow_companions}/>{t.companions}</label>
    <Field name="max_companions" label={t.maxCompanions} type="number" value={base.initial.max_companions||4} min={0}/>
    <label className="check"><input type="checkbox" name="waitlist_enabled" defaultChecked={base.initial.waitlist_enabled}/>{t.waitlist}</label>
    <div className="field"><label htmlFor="join_policy">{t.joinPolicy}</label><select id="join_policy" name="join_policy" defaultValue={base.initial.join_policy}><option value="auto">{t.auto}</option><option value="request">{t.request}</option></select></div>
    <label className="check"><input type="checkbox" name="exact_location" defaultChecked={base.initial.invitation_preview_exact_location}/>{t.previewExact}</label>
    <label className="check"><input type="checkbox" name="calendar_enabled" defaultChecked={base.initial.calendar_enabled}/>{ctx.locale==="de"?"Kalender für diese Veranstaltung aktivieren":"Enable calendar for this event"}</label>
    <fieldset><legend>{discussionCopy(ctx.locale).chat}</legend><label className="check"><input type="checkbox" name="module_discussions" defaultChecked={Boolean(base.initial.modules.discussions)}/>{discussionCopy(ctx.locale).chat}</label></fieldset><fieldset><legend>{p.preparation}</legend>{(["tasks","polls","bring"] as const).map(name=><label className="check" key={name}><input type="checkbox" name={"module_"+name} defaultChecked={Boolean(base.initial.modules[name])}/>{p[name]}</label>)}<div className="field"><label htmlFor="task_assignment_default">{p.assignment}</label><select id="task_assignment_default" name="task_assignment_default" defaultValue={base.initial.task_assignment_default}><option value="accept">{p.accept}</option><option value="direct">{p.direct}</option></select></div></fieldset>
    <label className="check"><input type="checkbox" name="module_album" defaultChecked={Boolean(base.initial.modules.album)}/>{materialsCopy(ctx.locale).album}</label>
    <fieldset><legend>{finance.costs}</legend>
      <label className="check"><input type="checkbox" name="module_finances" defaultChecked={Boolean(base.initial.modules.finances)}/>{finance.costs}</label>
      <label className="field">{finance.sharePolicy}<select name="share_policy" defaultValue={base.initial.share_policy}>
        <option value="confirm">{finance.confirmShares}</option><option value="immediate">{finance.immediate}</option>
      </select></label>
    </fieldset>
    {ops.notice}{latest&&<div className="notice warning"><h3>{t.latest}</h3><p>{t.capacity}: {latest.data.capacity??t.unlimited} · {t.joinPolicy}: {stateName(t,latest.data.join_policy??"auto")}</p>
      <button type="button" className="button secondary" onClick={()=>void ops.perform(()=>save(new FormData(document.getElementById("settings-editor") as HTMLFormElement),latest.etag))}>{t.overwrite}</button></div>}
    <Submit pending={ops.pending} t={t}/>
  </form></div>;
}
const preparationRights:Record<string,keyof ReturnType<typeof preparationCopy>>={"tasks.create":"tasksCreate","tasks.edit.any":"tasksEdit","tasks.delete.any":"tasksDelete","tasks.assign":"tasksAssign","tasks.claim":"tasksClaim","polls.manage":"pollsManage","bring.manage":"bringManage"};
const discussionRights:Record<string,keyof ReturnType<typeof discussionCopy>>={"discussions.write":"writeRight","discussions.moderate":"moderateRight","history.view":"historyRight"};
const financeRights:Record<string,keyof ReturnType<typeof financeCopy>>={"finances.create":"createRight","finances.edit.any":"editRight","finances.record_for_other":"otherRight"};
const mediaRights:Record<string,(locale:Locale)=>string>={
  "media.upload":locale=>locale==="de"?"Dateien hochladen":"Upload files",
  "media.delete.any":locale=>locale==="de"?"Fremde Dateien löschen":"Delete others’ files",
  "album.view":locale=>materialsCopy(locale).album,
};
const policyLabels:Record<string,keyof EventCopy>={"event.view":"viewRight","event.info.write":"infoRight","event.schedule.write":"scheduleRight","event.settings.write":"settingsRight","members.view":"membersRight","members.invite":"inviteRight","members.manage":"manageRight","event.archive":"archiveRight","event.cancel":"cancelRight"};
function permissionLabel(key:string,locale:Locale){return key in mediaRights?mediaRights[key](locale):key in financeRights?financeCopy(locale)[financeRights[key]]:key in discussionRights?discussionCopy(locale)[discussionRights[key]]:key in preparationRights?preparationCopy(locale)[preparationRights[key]]:eventCopy(locale)[policyLabels[key]];}
function PolicyForm({ctx,eventId,initial,etag,after}:{ctx:Context;eventId:string;initial:Policy;etag:string;after:()=>void}) {
  const {t}=ctx,finance=financeCopy(ctx.locale),ops=useOperations(t),[base,setBase]=useState({initial,etag}),[latest,setLatest]=useState<{data:Policy;etag:string}|null>(null);
  const endpoint="/events/"+eventId+"/roles";
  async function save(fd:FormData,current=base.initial,version=base.etag) {
    const body={coorganizer:{...current.coorganizer},participant:{...current.participant}};
    for(const role of ["coorganizer","participant"] as const)for(const key of [...Object.keys(policyLabels),...Object.keys(preparationRights),...Object.keys(discussionRights),...Object.keys(financeRights),...Object.keys(mediaRights)]) {
      const value=fd.has(role+":"+key);
      if(value!==Boolean(base.initial[role][key]))body[role][key]=value;
    }
    for(const role of ["coorganizer","participant"] as const) {
      const view=String(fd.get(role+":finances.view"));
      if(view!==base.initial[role]["finances.view"])body[role]["finances.view"]=view;
      if(body[role]["finances.view"]==="none")body[role]["finances.create"]=false;
    }
    for(const role of ["coorganizer","participant"] as const)if(!body[role]["members.view"])body[role]["tasks.assign"]=false;
    for(const role of ["coorganizer","participant"] as const)if(!body[role]["event.view"])for(const key of Object.keys(body[role]))body[role][key]=key==="finances.view"?"none":false;
    try {
      const result=await ops.write<Policy>(endpoint,{method:"PUT",body,etag:version});
      for(const role of ["coorganizer","participant"] as const)for(const key of [...Object.keys(policyLabels),...Object.keys(preparationRights),...Object.keys(discussionRights),...Object.keys(financeRights),...Object.keys(mediaRights)]) {
        const input=document.getElementById(role+":"+key) as HTMLInputElement|null;
        if(input)input.checked=Boolean(result.data[role][key]);
      }
      for(const role of ["coorganizer","participant"] as const) {
        const input=document.getElementById(role+":finances.view") as HTMLSelectElement|null;
        if(input)input.value=String(result.data[role]["finances.view"]);
      }
      setBase({initial:result.data,etag:result.etag});setLatest(null);ops.setSuccess(t.saved);after();
    }catch(error){if(error instanceof ApiError&&error.code==="REVISION_CHANGED")setLatest(await api<Policy>(endpoint));throw error;}
  }
  return <div className="panel"><h2>{t.rolePolicy}</h2><p>{t.roleHint}</p><form id="policy-editor" onSubmit={e=>submit(e,fd=>void ops.perform(()=>save(fd)))}>
    <div className="policy-scroll"><table className="policy-table"><thead><tr><th>{t.role}</th><th>{t.coorganizer}</th><th>{t.participant}</th></tr></thead><tbody>{[...Object.entries(policyLabels),...Object.entries(preparationRights),...Object.entries(discussionRights),...Object.entries(financeRights),...Object.entries(mediaRights)].map(([permission])=><tr key={permission}><th scope="row">{permissionLabel(permission,ctx.locale)}</th>{(["coorganizer","participant"] as const).map(role=><td key={role}><input id={role+":"+permission} type="checkbox" name={role+":"+permission} defaultChecked={Boolean(base.initial[role][permission])} aria-label={t[role]+" · "+permissionLabel(permission,ctx.locale)}/></td>)}</tr>)}
      <tr><th scope="row">{finance.viewRight}</th>{(["coorganizer","participant"] as const).map(role=><td key={role}>
        <select id={role+":finances.view"} name={role+":finances.view"} defaultValue={String(base.initial[role]["finances.view"])} aria-label={t[role]+" · "+finance.viewRight}>
          {(["all","own","none"] as const).map(scope=><option key={scope} value={scope}>{finance[scope]}</option>)}
        </select>
      </td>)}</tr></tbody></table></div>
    {ops.notice}{latest&&<div className="notice warning"><h3>{t.latest}</h3><ul>{(["coorganizer","participant"] as const).flatMap(role=>[...Object.entries(policyLabels),...Object.entries(preparationRights),...Object.entries(discussionRights),...Object.entries(financeRights),...Object.entries(mediaRights)].filter(([key])=>latest.data[role][key]!==base.initial[role][key]).map(([key])=><li key={role+key}>{t[role]} · {permissionLabel(key,ctx.locale)}: {Boolean(latest.data[role][key])?"✓":"—"}</li>))}</ul>
      <button type="button" className="button secondary" onClick={()=>void ops.perform(()=>save(new FormData(document.getElementById("policy-editor") as HTMLFormElement),latest.data,latest.etag))}>{t.overwrite}</button></div>}
    <Submit pending={ops.pending} t={t}/></form></div>;
}

function People({ctx,event,eventTag,reload}:{ctx:Context;event:Event;eventTag:string;reload:()=>void}) {
  const {t}=ctx,r=useResource<Page<Member>>("/events/"+event.id+"/members"),ownership=useResource<Ownership>(event.my_membership.role==="owner"?"/events/"+event.id+"/ownership":null),ops=useOperations(t),[dialog,setDialog]=useState<DialogSpec|null>(null);
  const manage=event.allowed_actions.includes("members.manage"),owner=event.my_membership.role==="owner",editable=["draft","planning","completed"].includes(event.lifecycle??"");
  const refresh=()=>{r.reload();reload();ownership.reload();};
  function action(m:Member,op:string,label:string,reason=false) {setDialog({title:label,message:op==="members"?t.leaveHint:t.danger,fields:reason?<Field name="reason" label={t.reason} required max={1000}/>:null,run:async fd=>{await ops.write("/events/"+event.id+"/"+(op==="members"?"members/"+m.id:op.replace("{id}",m.id)),{method:op==="members"?"DELETE":"POST",body:reason?{reason:str(fd,"reason")}: {},etag:m.etag});refresh();}});}
  return <><ResourceError resource={r} t={t}/>{ops.notice}<div className="panel list-panel">{r.data?.items.map(m=><article className="list-row member-row" key={m.id}><div><Picture id={m.avatar_id} eventId={event.id} label="" className="media-avatar" fallback={(m.display_name||t.guest).slice(0,1).toUpperCase()}/><h2>{m.display_name||t.guest}</h2><p>{stateName(t,m.role)} · {stateName(t,m.state)}</p><small>{t.adults}: {m.accompanying_adults} · {t.children}: {m.accompanying_children}</small>{m.offer_expires_at&&<p>{t.seatOffer} {date(m.offer_expires_at,event.timezone??"Europe/Berlin",ctx.locale)}</p>}</div>
    <div className="member-actions">{owner&&editable&&m.role!=="owner"&&m.account_id&&m.state==="accepted"&&<form onSubmit={e=>submit(e,fd=>void ops.perform(async()=>{await ops.write("/events/"+event.id+"/members/"+m.id,{method:"PATCH",body:{role:str(fd,"role")},etag:m.etag});refresh();}))}><label className="sr-only" htmlFor={"role-"+m.id}>{t.role}</label><select name="role" id={"role-"+m.id} defaultValue={m.role}><option value="participant">{t.participant}</option><option value="coorganizer">{t.coorganizer}</option></select><button className="button secondary" disabled={ops.pending}>{t.changeRole}</button></form>}
      {manage&&m.role!=="owner"&&(owner||m.role!=="coorganizer")&&<div className="action-row">{m.state==="requested"&&<><button className="button secondary" onClick={()=>action(m,"members/{id}/approve",t.approve)}>{t.approve}</button><button className="button secondary" onClick={()=>action(m,"members/{id}/reject",t.reject,true)}>{t.reject}</button></>}
        {m.state==="waitlisted"&&<button className="button secondary" onClick={()=>action(m,"waitlist/{id}/offer",t.offer)}>{t.offer}</button>}{m.state==="waitlisted"&&<button className="button secondary" onClick={()=>setDialog({title:t.moveFirst,message:t.danger,fields:<Field name="reason" label={t.reason} required max={1000}/>,run:async fd=>{
          const rows:Member[]=[];let cursor:string|null=null;
          do {const result:{data:Page<Member>;etag:string}=await api<Page<Member>>("/events/"+event.id+"/members"+(cursor?"?cursor="+encodeURIComponent(cursor):""));rows.push(...result.data.items);cursor=result.data.next_cursor;}while(cursor);
          const waiting=rows.filter(row=>row.state==="waitlisted").sort((a,b)=>(a.queued_at??"").localeCompare(b.queued_at??"")||a.id.localeCompare(b.id));
          await ops.write("/events/"+event.id+"/waitlist/reorder",{body:{ids:[m.id,...waiting.filter(row=>row.id!==m.id).map(row=>row.id)],reason:str(fd,"reason")},etag:eventTag});refresh();
        }})}>{t.moveFirst}</button>}
        {!["removed","left"].includes(m.state)&&<button className="button danger-button" onClick={()=>action(m,"members",t.remove,true)}>{t.remove}</button>}</div>}
    </div></article>)}</div><More resource={r} t={t}/>
    {owner&&editable&&r.data&&<div className="panel"><h2>{t.handover}</h2><p>{t.handoverHint}</p>{ownership.data?<><p>{t.ownershipExpires} {date(ownership.data.expires_at,event.timezone??"Europe/Berlin",ctx.locale)}</p><button className="button secondary" onClick={()=>setDialog({title:t.revokeOwnership,message:t.danger,run:async()=>{await ops.write("/events/"+event.id+"/ownership",{method:"DELETE",body:{},etag:eventTag});refresh();}})}>{t.revokeOwnership}</button></>:
      <button className="button secondary" onClick={()=>setDialog({title:t.handover,message:t.handoverHint,fields:<><div className="field"><label htmlFor="candidate">{t.candidate}</label><select id="candidate" name="candidate" required defaultValue=""><option value="" disabled>{t.choose}</option>{r.data!.items.filter(m=>m.account_id&&m.role!=="owner"&&m.state==="accepted").map(m=><option value={m.id} key={m.id}>{m.display_name}</option>)}</select></div><Field name="password" label={t.password} type="password" required max={128}/></>,run:async fd=>{await ops.write("/events/"+event.id+"/ownership",{body:{candidate_member_id:str(fd,"candidate"),password:str(fd,"password")},etag:eventTag});refresh();}})}>{t.handover}</button>}</div>}
    {dialog&&<Dialog spec={dialog} t={t} close={()=>setDialog(null)}/>}</>;
}
function OwnershipCard({ctx,event,reload,memberId}:{ctx:Context;event:{id:string;timezone?:string};reload:()=>void;memberId?:string}) {
  const r=useResource<Ownership>("/events/"+event.id+"/ownership"),{t}=ctx,[dialog,setDialog]=useState<DialogSpec|null>(null);
  return r.data&&(!memberId||memberId===r.data.candidate_member_id)?<div className="panel"><h2>{t.acceptOwnership}</h2><p>{t.handoverHint}</p><p>{t.ownershipExpires} {date(r.data.expires_at,event.timezone??"Europe/Berlin",ctx.locale)}</p><button className="button primary" onClick={()=>setDialog({title:t.acceptOwnership,message:t.danger,run:async()=>{await api("/events/"+event.id+"/ownership/accept",{method:"POST",body:{offer_id:r.data!.id},etag:r.etag,key:crypto.randomUUID()});reload();r.reload();}})}>{t.acceptOwnership}</button>{dialog&&<Dialog spec={dialog} t={t} close={()=>setDialog(null)}/>}</div>:null;
}

function AccountSearch({ctx,select}:{ctx:Context;select:(profile:Profile)=>void}) {
  const [matches,setMatches]=useState<Profile[]|null>(null),ops=useOperations(ctx.t),t=ctx.t;
  return <><form className="search-form" onSubmit={e=>submit(e,fd=>void ops.perform(async()=>{const r=await api<Page<Profile>>("/accounts?nickname="+encodeURIComponent(str(fd,"nickname")));setMatches(r.data.items);}))}><Field name="nickname" label={t.username} required max={30}/><Submit pending={ops.pending} t={t} label={t.search}/></form>{ops.notice}
    {matches?.length===0&&<p role="status">{t.noAccount}</p>}{matches?.map(profile=><div className="search-result" key={profile.id}><span>{profile.display_name} · @{profile.nickname}</span><button className="button secondary" onClick={()=>select(profile)}>{t.choose}</button></div>)}</>;
}
function Invitations({ctx,event,reload}:{ctx:Context;event:Event;reload:()=>void}) {
  const {t}=ctx,r=useResource<Page<Invite>>("/events/"+event.id+"/invitations"),contacts=useResource<Page<Contact>>("/me/contacts"),ops=useOperations(t),[target,setTarget]=useState<Profile|null>(null),[link,setLink]=useState<{value:InviteLink;kind:"i"|"join"}|null>(null),[dialog,setDialog]=useState<DialogSpec|null>(null);
  async function create(body:Record<string,unknown>) {
    const result=await ops.write<Schema["InviteCreatedDTO"]>("/events/"+event.id+"/invitations",{body});
    if(result.data.link)setLink({value:result.data.link,kind:"i"});else ops.setSuccess(t.saved);
    r.reload();reload();
  }
  return <>{!["draft","planning"].includes(event.lifecycle??"")?<p className="notice">{t.readonly}</p>:<div className="two-panels"><div className="panel"><h2>{t.inviteAccount}</h2><AccountSearch ctx={ctx} select={setTarget}/>
    {contacts.data&&contacts.data.items.some(c=>c.profile)&&<div className="field"><label htmlFor="saved-contact">{t.contacts}</label><select id="saved-contact" defaultValue="" onChange={e=>{const c=contacts.data!.items.find(c=>c.id===e.target.value);if(c?.profile)setTarget(c.profile);}}><option value="">{t.choose}</option>{contacts.data.items.filter(c=>c.profile).map(c=><option key={c.id} value={c.id}>{c.label}</option>)}</select></div>}
    {target&&<form onSubmit={e=>submit(e,fd=>void ops.perform(()=>create({purpose:fd.has("management")||event.lifecycle==="draft"?"management":"participation",requested_role:fd.has("management")||event.lifecycle==="draft"?"coorganizer":"participant",target_account_id:target.id})))}><p><strong>{target.display_name}</strong> · @{target.nickname}</p>{event.my_membership.role==="owner"&&<label className="check"><input type="checkbox" name="management" disabled={event.lifecycle==="draft"} defaultChecked={event.lifecycle==="draft"}/>{t.management}</label>}<Submit pending={ops.pending} t={t} label={t.invite}/></form>}
    </div>{event.lifecycle==="planning"&&<div className="panel"><h2>{t.inviteGuest}</h2><p>{t.manualHint}</p><form onSubmit={e=>submit(e,fd=>void ops.perform(()=>create({purpose:"participation",guest_label:str(fd,"guest_label")})))}><Field name="guest_label" label={t.guestLabel} max={80}/><Submit pending={ops.pending} t={t} label={t.inviteGuest}/></form></div>}</div>}
    {ops.notice}{link&&<LinkResult ctx={ctx} link={link.value} kind={link.kind}/>}
    {event.visibility==="unlisted"&&<div className="panel"><h2>{t.unlisted}</h2><p>{t.sharedHint}</p><button className="button secondary" onClick={()=>setDialog({title:t.rotate,message:t.rotateHint,run:async()=>{const result=await ops.write<InviteLink>("/events/"+event.id+"/share-link/rotate",{body:{}});setLink({value:result.data,kind:"join"});reload();}})}>{t.rotate}</button></div>}
    <ResourceError resource={r} t={t}/><div className="panel list-panel">{r.data?.items.length===0&&<p>{t.noInvites}</p>}{r.data?.items.map(inv=><article className="list-row" key={inv.id}><div><h3>{inv.target_name||t.guest}</h3><p>{stateName(t,inv.state)} · {date(inv.expires_at,event.timezone??"Europe/Berlin",ctx.locale)}</p></div><div className="action-row">{inv.state==="active"&&<>{inv.can_rotate&&event.lifecycle==="planning"&&<button className="button secondary" onClick={()=>setDialog({title:t.rotate,message:t.rotateHint,run:async()=>{const result=await ops.write<InviteLink>("/events/"+event.id+"/invitations/"+inv.id+"/rotate",{body:{},etag:inv.etag});setLink({value:result.data,kind:"i"});r.reload();}})}>{t.rotate}</button>}
      <button className="button danger-button" onClick={()=>setDialog({title:t.revoke,message:t.revocationHint,run:async()=>{await ops.write("/events/"+event.id+"/invitations/"+inv.id,{method:"DELETE",body:{},etag:inv.etag});r.reload();reload();}})}>{t.revoke}</button></>}</div></article>)}</div><More resource={r} t={t}/>{dialog&&<Dialog spec={dialog} t={t} close={()=>setDialog(null)}/>}</>;
}

function Contacts({ctx}:{ctx:Context}) {
  const {t}=ctx,r=useResource<Page<Contact>>("/me/contacts"),suggestions=useResource<Page<Profile>>("/me/contact-suggestions"),blocks=useResource<Page<Block>>("/me/blocks"),ops=useOperations(t),[target,setTarget]=useState<Profile|null>(null),[dialog,setDialog]=useState<DialogSpec|null>(null);
  const refresh=()=>{setTarget(null);r.reload();suggestions.reload();blocks.reload();};
  return <section className="account-page"><Heading title={t.contacts} intro={t.privacy}/><div className="panel"><AccountSearch key={blocks.data?.items.map(b=>b.id).join(",")??""} ctx={ctx} select={setTarget}/>{target&&<><p>{target.display_name} · @{target.nickname}</p><form onSubmit={e=>submit(e,fd=>void ops.perform(async()=>{await ops.write("/me/contacts",{body:{target_account_id:target.id,label:str(fd,"label"),note:str(fd,"note")}});ops.setSuccess(t.savedContact);refresh();}))}><Field name="label" label={t.contactLabel} value={target.display_name} required max={80}/><Field name="note" label={t.note} max={1000}/><Submit pending={ops.pending} t={t} label={t.saveContact}/></form></>}{ops.notice}</div>
    <ResourceError resource={r} t={t}/><div className="panel list-panel">{r.data?.items.length===0&&<p>{t.noContacts}</p>}{r.data?.items.map(contact=><article className="list-row" key={contact.id}><div><h2>{contact.label}</h2><p>{contact.profile?contact.profile.display_name+" · @"+contact.profile.nickname:t.privateProfile}</p>{contact.note&&<p>{contact.note}</p>}</div><div className="action-row">
      <button className="button secondary" onClick={()=>setDialog({title:t.edit,message:t.note,fields:<><Field name="label" label={t.contactLabel} value={contact.label} required max={80}/><Field name="note" label={t.note} value={contact.note} max={1000}/></>,run:async fd=>{await ops.write("/me/contacts/"+contact.id,{method:"PATCH",body:{label:str(fd,"label"),note:str(fd,"note")},etag:contact.etag});refresh();}})}>{t.edit}</button>
      <button className="button danger-button" onClick={()=>setDialog({title:t.deleteContact,message:t.danger,run:async()=>{await ops.write("/me/contacts/"+contact.id,{method:"DELETE",body:{},etag:contact.etag});refresh();}})}>{t.deleteContact}</button>
      <button className="button secondary" onClick={()=>setDialog({title:t.block,message:t.blockHint,run:async()=>{await ops.write("/me/blocks",{body:{organizer_id:contact.target_account_id,scope:"organizer"}});refresh();}})}>{t.block}</button>
    </div></article>)}</div><More resource={r} t={t}/>
    <h2 className="section-title">{t.suggestions}</h2><div className="panel">{suggestions.data?.items.map(profile=><div className="list-row" key={profile.id}><p>{profile.display_name} · @{profile.nickname}</p><button className="button secondary" onClick={()=>setTarget(profile)}>{t.choose}</button></div>)}</div><More resource={suggestions} t={t}/>
    <h2 className="section-title">{t.blocks}</h2><div className="panel"><p>{t.blockHint}</p><button className="button secondary" disabled={ops.pending} onClick={()=>void ops.perform(async()=>{await ops.write("/me/blocks",{body:{scope:"global_invites"}});refresh();})}>{t.blockAll}</button>{blocks.data?.items.length===0&&<p>{t.noBlocks}</p>}{blocks.data?.items.map(block=><div className="list-row" key={block.id}><p>{block.scope==="organizer"?t.block+" · "+(r.data?.items.find(c=>c.target_account_id===block.organizer_id)?.label??t.owner):t.blockAll}</p><button className="button secondary" onClick={()=>void ops.perform(async()=>{await ops.write("/me/blocks/"+block.id,{method:"DELETE",body:{},etag:block.etag});refresh();})}>{t.unblock}</button></div>)}</div>{dialog&&<Dialog spec={dialog} t={t} close={()=>setDialog(null)}/>}</section>;
}
