"use client";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { discussionCopy } from "@/lib/discussion-copy";
import { watchRefresh } from "@/lib/live";
import { api, ApiError } from "@/lib/api";
import type { components } from "@/lib/api-schema";
import { eventCopy } from "@/lib/events-copy";
import type { Locale } from "@/lib/i18n";
import { parseQuantity, preparationCopy, quantity } from "@/lib/preparation-copy";

type S=components["schemas"];
type Event=S["EventDTO"];
type Program=S["ProgramDTO"];
type Task=S["TaskDTO"];
type Poll=S["PollDTO"];
type Bring=S["BringDTO"];
type Duty=S["DutyDTO"];
type Member=S["MemberDTO"];
type Item=Program|Task|Poll|Bring;
type Page<T>={items:T[];next_cursor:string|null;collection_etag?:string;allowed_actions?:string[]};
type Section="program"|"tasks"|"polls"|"bring";
type Options=NonNullable<Parameters<typeof api>[1]>;
type Ctx={locale:Locale;p:ReturnType<typeof preparationCopy>;t:ReturnType<typeof eventCopy>};
type DialogSpec={title:string;fields:ReactNode;run:(fd:FormData)=>Promise<void>;label?:string};
const sections:Section[]=["program","tasks","polls","bring"];

function usePage<T>(path:string,onDenied?:()=>void,all=false) {
  const [data,setData]=useState<Page<T>|null>(null),[error,setError]=useState<unknown>(null),[loading,setLoading]=useState(true);
  const pages=useRef(1),denied=useRef(onDenied),generation=useRef(0);
  const invalidate=useCallback(()=>{generation.current++;},[]);
  useEffect(()=>{denied.current=onDenied;},[onDenied]);
  const refresh=useCallback(async()=>{
    const request=++generation.current;
    try {
      const r=await api<Page<T>>(path);let cursor=r.data.next_cursor;
      for(let i=1;cursor&&(all||i<pages.current);i++) {
        const extra=await api<Page<T>>(path+"?cursor="+encodeURIComponent(cursor));r.data.items.push(...extra.data.items);cursor=extra.data.next_cursor;
      }
      if(request===generation.current){r.data.next_cursor=cursor;setData(r.data);setError(null);}
    }catch(e){if(request===generation.current){setError(e);if(e instanceof ApiError&&[401,403,404,410].includes(e.status)){setData(null);denied.current?.();}}}
    finally{if(request===generation.current)setLoading(false);}
  },[path,all]);
  useEffect(()=>{
    let active=true;void Promise.resolve().then(()=>{if(active)void refresh();});
    const stop=watchRefresh(refresh,path,()=>{invalidate();setData(null);setError(new ApiError("ACCESS_DENIED",403));denied.current?.();});
    return()=>{active=false;invalidate();stop();};
  },[refresh,path,invalidate]);
  return {data,error,loading,reload:refresh,more:()=>{pages.current++;void refresh();}};
}
function message(error:unknown,ctx:Ctx) {
  const {p,t}=ctx;
  if(!(error instanceof ApiError))return error instanceof Error&&error.message==="QUANTITY_INVALID"?t.generic:t.network;
  return ({REVISION_CHANGED:t.conflict,PROGRAM_CHANGED:t.conflict,IDEMPOTENCY_CONFLICT:t.conflict,ASSIGNMENT_EXISTS:t.conflict,
    LOCAL_TIME_INVALID:t.invalidTime,LOCAL_TIME_AMBIGUOUS:t.ambiguousTime,EVENT_READ_ONLY:t.readonly,MODULE_DISABLED:p.disabled,
    ACCESS_DENIED:t.denied,NOT_FOUND:t.denied,AUTHENTICATION_REQUIRED:t.signIn,BRING_REMAINDER_EXCEEDED:p.remainderError,
    BRING_BELOW_COMMITTED:p.remainderError,COUNT_MUST_BE_INTEGER:p.integer,POLL_CLOSED:p.pollClosed,POLL_DEFINITION_FROZEN:p.frozen,
    FULFILLMENT_REASON_REQUIRED:p.reasonRequired,POLL_DECISION_REASON_REQUIRED:p.reasonRequired} as Record<string,string>)[error.code]??t.generic;
}
function useWrites(ctx:Ctx) {
  const [pending,setPending]=useState(false),[error,setError]=useState<unknown>(null),[saved,setSaved]=useState(false),keys=useRef(new Map<string,string>());
  const notice=useRef<HTMLDivElement>(null);
  useEffect(()=>{if(error)notice.current?.focus();},[error]);
  async function write<T>(path:string,options:Options={}) {
    const sig=JSON.stringify([path,options]),key=keys.current.get(sig)??crypto.randomUUID();keys.current.set(sig,key);
    const result=await api<T>(path,{method:"POST",...options,key});keys.current.delete(sig);return result;
  }
  async function run(action:()=>Promise<void>,reportSaved=true) {
    if(pending)return;setPending(true);setError(null);setSaved(false);
    try{await action();setSaved(reportSaved);}catch(e){setError(e);}finally{setPending(false);}
  }
  return {pending,write,run,notice:<>{error&&<div ref={notice} tabIndex={-1} role="alert" className="notice error">{message(error,ctx)}</div>}{saved&&<p role="status" className="notice success">{ctx.t.saved}</p>}</>};
}
function form(e:FormEvent<HTMLFormElement>,run:(fd:FormData)=>void){e.preventDefault();run(new FormData(e.currentTarget));}
function text(fd:FormData,key:string){return String(fd.get(key)??"");}
function Field({name,label,value="",type="text",required=false,max=160}:{name:string;label:string;value?:string;type?:string;required?:boolean;max?:number}) {
  return <div className="field"><label htmlFor={name}>{label}</label><input id={name} name={name} type={type} defaultValue={value} required={required} maxLength={max}/></div>;
}
function Area({name,label,value="",max=10000}:{name:string;label:string;value?:string;max?:number}) {
  return <div className="field"><label htmlFor={name}>{label}</label><textarea id={name} name={name} defaultValue={value} rows={3} maxLength={max}/></div>;
}
function Select({name,label,value,options}:{name:string;label:string;value:string;options:[string,string][]}) {
  return <div className="field"><label htmlFor={name}>{label}</label><select id={name} name={name} defaultValue={value}>{options.map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></div>;
}
function Button({children,onClick,disabled=false}:{children:ReactNode;onClick:()=>void;disabled?:boolean}) {
  return <button type="button" className="button secondary" disabled={disabled} onClick={onClick}>{children}</button>;
}
function Dialog({spec,ctx,close}:{spec:DialogSpec;ctx:Ctx;close:()=>void}) {
  const ref=useRef<HTMLDialogElement>(null),ops=useWrites(ctx);
  useEffect(()=>{const element=ref.current,previous=document.activeElement;element?.showModal();return()=>{element?.close();if(previous instanceof HTMLElement)previous.focus();};},[]);
  return <dialog ref={ref} className="confirm-dialog preparation-dialog" aria-labelledby="prep-dialog-title" onCancel={e=>{e.preventDefault();if(!ops.pending)close();}}>
    <form onSubmit={e=>form(e,fd=>void ops.run(async()=>{await spec.run(fd);close();}))}>
      <h2 id="prep-dialog-title">{spec.title}</h2>{spec.fields}{ops.notice}<div className="action-row"><Button onClick={close} disabled={ops.pending}>{ctx.t.cancel}</Button><button type="submit" className="button primary" disabled={ops.pending}>{ops.pending?ctx.t.busy:spec.label??ctx.t.save}</button></div>
    </form></dialog>;
}
function EditVersion({path,etag,ctx}:{path:string;etag:string;ctx:Ctx}) {
  const [current,setCurrent]=useState(etag),[latest,setLatest]=useState<Item|null>(null),ops=useWrites(ctx);
  return <><input type="hidden" name="resource_etag" value={current}/>{latest&&<p className="notice warning">{ctx.t.latest}: {"question" in latest?latest.question:latest.title} · {latest.updated_at}</p>}{ops.notice}<Button onClick={()=>void ops.run(async()=>{const result=await api<Item>(path);setCurrent(result.etag);setLatest(result.data);})}>{ctx.t.overwrite}</Button></>;
}
export function localTime(value:string|null|undefined,zone:string) {
  if(!value)return "";
  return new Intl.DateTimeFormat("sv-SE",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date(value)).replace(" ","T");
}
function Time({prefix,label,value,zone,ctx}:{prefix:string;label:string;value?:string|null;zone:string;ctx:Ctx}) {
  return <div><Field name={prefix+"_local"} label={label} value={localTime(value,zone)} type="datetime-local"/><Select name={prefix+"_fold"} label={ctx.t.fold+" · "+label} value="" options={[["",ctx.t.choose],["0",ctx.t.earlier],["1",ctx.t.later]]}/></div>;
}
function timeInput(fd:FormData,prefix:string) {
  const value=text(fd,prefix+"_local"),fold=text(fd,prefix+"_fold");
  return {[prefix+"_local"]:value||null,...(value&&fold!==""?{[prefix+"_fold"]:Number(fold)}:{})};
}
function stamp(value:string|null|undefined,zone:string,locale:Locale) {
  return value?new Intl.DateTimeFormat(locale,{dateStyle:"medium",timeStyle:"short",timeZone:zone}).format(new Date(value)):"";
}
function named(ctx:Ctx,key:string) {return ctx.p[key as keyof typeof ctx.p]??key;}

export default function Preparation({event,locale,section,reloadEvent}:{event:Event;locale:Locale;section:string;reloadEvent:()=>void}) {
  const ctx={locale,p:preparationCopy(locale),t:eventCopy(locale)}, {p,t}=ctx;
  const tab=sections.includes(section as Section)?section as Section:"program";
  const [dialog,setDialog]=useState<DialogSpec|null>(null),base="/events/"+event.id+"/"+tab;
  const r=usePage<Item>(base,()=>setDialog(null)),members=usePage<Member>("/events/"+event.id+"/members",undefined,true),ops=useWrites(ctx);
  const zone=event.timezone??"Europe/Berlin",editable=["draft","planning","completed"].includes(event.lifecycle??"");
  const disabled=tab!=="program"&&!event.modules[tab];
  const canCreate=editable&&!disabled&&event.allowed_actions.includes(tab==="program"?"event.schedule.write":tab==="tasks"?"tasks.create":tab==="polls"?"polls.manage":"bring.manage");
  const refresh=async()=>{await r.reload();reloadEvent();};
  function confirm(title:string,run:(fd:FormData)=>Promise<void>,fields:ReactNode=null) {
    setDialog({title,fields,run:async fd=>{await run(fd);await refresh();},label:t.confirm});
  }
  function reason(title:string,run:(fd:FormData)=>Promise<void>,hint=t.danger) {
    confirm(title,run,<><p>{hint}</p><Field name="reason" label={t.reason} required max={1000}/></>);
  }
  async function action(item:Item,suffix:string,body:unknown={},etag=item.etag) {
    await ops.write(base+"/"+item.id+suffix,{body,etag,method:tab==="polls"&&suffix==="/vote"||tab==="bring"&&suffix==="/claim"?"PUT":"POST"});
  }
  function edit(item?:Item) {
    const title=item?p.edit:p.create;
    const common=(item??{}) as Partial<Program&Task&Bring>;
    let fields:ReactNode;
    if(tab==="polls")fields=<PollFields ctx={ctx} item={item as Poll|undefined} zone={zone}/>;
    else fields=<><Field name="title" label={p.title} value={common.title} required/>
      {tab==="program"?<><Area name="description" label={p.description} value={common.description}/><div className="two-fields"><Time prefix="starts" label={t.start} value={common.starts_at} zone={zone} ctx={ctx}/><Time prefix="ends" label={t.end} value={common.ends_at} zone={zone} ctx={ctx}/></div><Field name="location_label" label={p.location} value={common.location_label} max={500}/></>:
      tab==="tasks"?<><Area name="description" label={p.description} value={common.description}/><Field name="group_label" label={p.group} value={common.group_label} max={80}/><Time prefix="due" label={p.due} value={common.due_at} zone={zone} ctx={ctx}/>{(!common.state||["open","in_progress"].includes(common.state))&&<Select name="state" label={p.taskState} value={common.state??"open"} options={[["open",p.open],["in_progress",p.in_progress],["cancelled",p.cancelled]]}/>}<Select name="priority" label={p.priority} value={common.priority??"normal"} options={[["normal",p.normal],["high",p.high]]}/>
        {["owner","coorganizer"].includes(event.my_membership.role)&&event.allowed_actions.includes("tasks.assign")&&<Select name="assignment_mode" label={p.assignment} value={common.assignment_mode??"inherit"} options={[["inherit",p.inherit],["accept",p.accept],["direct",p.direct]]}/>}</>:
      <><Field name="group_label" label={p.group} value={common.group_label} max={80}/><UnitInput value={common.unit??"count"} ctx={ctx}/><Field name="required_quantity" label={p.required} value={quantity(common.required_quantity??"1.000",locale)} required/><Area name="note" label={p.note} value={common.note} max={2000}/></>}
    </>;
    setDialog({title,fields:<>{fields}{item&&<EditVersion path={base+"/"+item.id} etag={item.etag} ctx={ctx}/>}</>,run:async fd=>{
      let body:Record<string,unknown>;
      if(tab==="polls")body=pollInput(fd,zone,item as Poll|undefined);
      else {
        body={title:text(fd,"title")};
        if(tab==="program")body={...body,description:text(fd,"description"),location_label:text(fd,"location_label"),...timeInput(fd,"starts"),...timeInput(fd,"ends")};
        if(tab==="tasks")body={...body,description:text(fd,"description"),group_label:text(fd,"group_label"),priority:text(fd,"priority"),...(fd.has("state")?{state:text(fd,"state")} :{}),...timeInput(fd,"due"),...(fd.has("assignment_mode")?{assignment_mode:text(fd,"assignment_mode")}: {})};
        if(tab==="bring")body={...body,group_label:text(fd,"group_label"),unit:text(fd,"unit")==="__custom"?text(fd,"custom_unit"):text(fd,"unit"),required_quantity:parseQuantity(text(fd,"required_quantity"),locale),note:text(fd,"note")};
      }
      await ops.write(base+(item?"/"+item.id:""),{method:item?"PATCH":"POST",body,etag:item?text(fd,"resource_etag"):undefined});await refresh();
    }});
  }
  function assign(item:Task) {
    const targets=members.data?.items.filter(m=>m.account_id&&m.state==="accepted")??[];
    confirm(p.assign,fd=>action(item,"/assignment",{member_id:text(fd,"member_id")}),<Select name="member_id" label={p.assignee} value="" options={[["",t.choose],...targets.map(m=>[m.id,m.display_name] as [string,string])]}/>);
  }
  function promise(item:Bring) {
    confirm(p.promise,fd=>action(item,"/claim",{quantity:parseQuantity(text(fd,"quantity"),locale),state:"committed"},item.my_claim_etag),<><p>{p.remaining}: {quantity(item.remaining_quantity,locale)} {named(ctx,item.unit)}</p><Field name="quantity" label={p.quantity} value={quantity(item.my_claim?.quantity??"1.000",locale)} required/></>);
  }
  async function reorder(item:Program,delta:number) {
    const rows=r.data?.items as Program[];
    // Always fetch the complete current collection before constructing a reorder command.
    const all=await allProgram(event.id),ids=all.items.map(row=>row.id),index=ids.indexOf(item.id),target=index+delta;
    if(!rows||target<0||target>=ids.length)return;
    [ids[index],ids[target]]=[ids[target],ids[index]];
    await ops.write(base+"/reorder",{body:{ids},etag:r.data?.collection_etag});await refresh();
  }
  function decide(item:Poll) {
    confirm(p.decide,fd=>action(item,"/decision",{selected_option_id:text(fd,"selected_option_id")||null,decision_note:text(fd,"decision_note")}),<><Select name="selected_option_id" label={p.option} value="" options={[["",p.outside],...item.options.map(o=>[o.id,o.label] as [string,string])]}/><Area name="decision_note" label={p.decisionNote} max={2000}/></>);
  }
  function openSchedule(item?:Poll) {
    void ops.run(async()=>{
      // Polling the surrounding workspace may still be in flight after our last
      // write. Capture the event displayed in this confirmation independently.
      const current=(await api<Event>("/events/"+event.id)).data;
      const permission=item?.kind==="location"?"event.info.write":"event.schedule.write";
      if(!current.allowed_actions.includes(permission))throw new ApiError("ACCESS_DENIED",403);
      if(!["draft","planning","completed"].includes(current.lifecycle??""))throw new ApiError("EVENT_READ_ONLY",409);
      if(item&&!current.modules.polls)throw new ApiError("MODULE_DISABLED",409);
      setDialog({title:item?p.apply:p.shift,fields:<RescheduleFields ctx={ctx} event={current} poll={item}/>,label:t.confirm,run:async fd=>{
        const body=await rescheduleInput(fd,current,item);
        if(item)await action(item,"/apply",body);
        else await ops.write("/events/"+current.id+"/reschedule",{body,etag:current.etag});
        await refresh();
      }});
    },false);
  }
  if(disabled&&!["owner","coorganizer"].includes(event.my_membership.role))return <p role="alert" className="notice error">{t.denied}</p>;
  return <><h2>{p.preparation}</h2><p>{p.intro}</p><nav className="event-nav" aria-label={p.preparation}>{sections.filter(s=>s==="program"||event.modules[s]||["owner","coorganizer"].includes(event.my_membership.role)).map(s=><Link key={s} href={`/${locale}/events/${event.id}/preparation/${s}`} aria-current={tab===s?"page":undefined}>{p[s]}</Link>)}</nav>
    {disabled&&<p className="notice warning">{p.disabled}</p>}{r.loading&&<p role="status">{t.loading}</p>}{r.error&&<p role="alert" className="notice error">{message(r.error,ctx)}</p>}{ops.notice}
    {canCreate&&<div className="action-row"><Button onClick={()=>edit()}>{p.create}</Button>{tab==="program"&&<Button onClick={()=>openSchedule()}>{p.shift}</Button>}</div>}
    {r.data?.items.length===0&&<div className="panel empty-state">{p.empty}</div>}
    <div className="preparation-list">{r.data?.items.map(row=>{
      const a=(name:string)=>row.allowed_actions.includes(name),itemPath=base+"/"+row.id;
      return <article className="panel preparation-card" key={row.id}><h3>{"question" in row?row.question:row.title}</h3>
        {tab==="program"&&<><p>{stamp((row as Program).starts_at,zone,locale)} {(row as Program).ends_at&&" — "+stamp((row as Program).ends_at,zone,locale)}</p><p>{(row as Program).description}</p><p>{(row as Program).location_label}</p>{(row as Program).overlaps.length>0&&<p className="notice warning">{p.overlap}</p>}</>}
        {tab==="tasks"&&<><TaskDetails ctx={ctx} item={row as Task} zone={zone}/>{(event.modules.discussions||["owner","coorganizer"].includes(event.my_membership.role))&&<Link className="text-link" href={`/${locale}/events/${event.id}/preparation/tasks/${row.id}`}>{discussionCopy(locale).comments}</Link>}</>}
        {tab==="polls"&&<PollDetails ctx={ctx} item={row as Poll} zone={zone} vote={async ids=>{await action(row,"/vote",{option_ids:ids},(row as Poll).my_vote_etag);await refresh();}}/>}
        {tab==="bring"&&<BringDetails ctx={ctx} item={row as Bring} fulfill={(claimId,etag,fulfilled)=>{
          const run=(fd:FormData)=>ops.write(itemPath+`/claims/${claimId}/fulfillment`,{body:{fulfilled,reason:text(fd,"reason")},etag}).then(()=>{});
          if(fulfilled)confirm(p.fulfill,run);else reason(p.undoFulfill,run,p.correction);
        }}/>}
        <div className="action-row">
          {a("edit")&&<Button onClick={()=>edit(row)}>{p.edit}</Button>}
          {a("delete")&&<Button onClick={()=>reason(p.remove,fd=>ops.write(itemPath,{method:"DELETE",body:{reason:text(fd,"reason")},etag:row.etag}).then(()=>{}),p.deleteHint)}>{p.remove}</Button>}
          {tab==="program"&&a("reorder")&&<><Button onClick={()=>void ops.run(()=>reorder(row as Program,-1))}>{p.up}</Button><Button onClick={()=>void ops.run(()=>reorder(row as Program,1))}>{p.down}</Button></>}
          {a("assign")&&<Button onClick={()=>assign(row as Task)}>{p.assign}</Button>}
          {tab==="tasks"&&a("claim")&&<Button onClick={()=>void ops.run(async()=>{await action(row,"/claim");await refresh();})}>{p.claim}</Button>}
          {a("accept")&&<Button onClick={()=>confirm(p.acceptTask,()=>action(row,"/assignment/respond",{decision:"accept"}))}>{p.acceptTask}</Button>}
          {a("decline")&&<Button onClick={()=>reason(p.decline,fd=>action(row,"/assignment/respond",{decision:"decline",reason:text(fd,"reason")}))}>{p.decline}</Button>}
          {tab==="tasks"&&a("release")&&<Button onClick={()=>reason(p.release,fd=>action(row,"/assignment/release",{reason:text(fd,"reason")}))}>{p.release}</Button>}
          {a("complete")&&<><Button onClick={()=>void ops.run(async()=>{await ops.write(itemPath,{method:"PATCH",body:{state:"in_progress"},etag:row.etag});await refresh();})}>{p.start}</Button><Button onClick={()=>confirm(p.complete,()=>ops.write(itemPath,{method:"PATCH",body:{state:"done"},etag:row.etag}).then(()=>{}))}>{p.complete}</Button></>}
          {a("reopen")&&<Button onClick={()=>reason(p.reopen,fd=>action(row,"/reopen",{reason:text(fd,"reason")}))}>{p.reopen}</Button>}
          {a("open")&&<Button onClick={()=>confirm(p.openPoll,()=>action(row,"/open"))}>{p.openPoll}</Button>}
          {a("close")&&<Button onClick={()=>confirm(p.closePoll,()=>action(row,"/close"))}>{p.closePoll}</Button>}
          {a("decide")&&<Button onClick={()=>decide(row as Poll)}>{p.decide}</Button>}
          {a("apply")&&<Button onClick={()=>openSchedule(row as Poll)}>{p.apply}</Button>}
          {tab==="bring"&&a("claim")&&<Button onClick={()=>promise(row as Bring)}>{p.promise}</Button>}
          {tab==="bring"&&a("release")&&<Button onClick={()=>reason(p.release,fd=>{const own=(row as Bring).my_claim!;return ops.write(itemPath+"/claim",{method:"DELETE",body:{reason:text(fd,"reason")},etag:own.etag}).then(()=>{});})}>{p.release}</Button>}
        </div></article>;
    })}</div>{r.data?.next_cursor&&<Button onClick={r.more}>{t.more}</Button>}
    {dialog&&r.data&&<Dialog spec={dialog} ctx={ctx} close={()=>setDialog(null)}/>}</>;
}

function TaskDetails({ctx,item,zone}:{ctx:Ctx;item:Task;zone:string}) {
  return <><span className="status-pill">{named(ctx,item.state)}</span><p>{item.group_label} · {named(ctx,item.priority)}</p><p>{item.description}</p><p>{stamp(item.due_at,zone,ctx.locale)}</p><p>{ctx.p.assignee}: {item.assignee_name||ctx.p.unassigned} {item.assignment_state&&" · "+named(ctx,item.assignment_state)}</p>{item.limited&&<p>{ctx.p.limited}</p>}</>;
}
function PollDetails({ctx,item,zone,vote}:{ctx:Ctx;item:Poll;zone:string;vote:(ids:string[])=>Promise<void>}) {
  const ops=useWrites(ctx),{p,t}=ctx,formRef=useRef<HTMLFormElement>(null);
  return <><span className="status-pill">{named(ctx,item.state)} · {named(ctx,item.decision_status)}</span><p>{stamp(item.closes_at,zone,ctx.locale)}</p>{item.has_ever_voted&&<small>{p.frozen}</small>}
    <form ref={formRef} onSubmit={e=>form(e,fd=>void ops.run(()=>vote(fd.getAll("option_id").map(String))))}><fieldset disabled={!item.allowed_actions.includes("vote")||ops.pending}><legend>{p.option}</legend>{item.options.map(option=><label className="poll-option" key={option.id}><input type={item.mode==="single"?"radio":"checkbox"} name="option_id" value={option.id} defaultChecked={item.my_option_ids.includes(option.id)}/><span>{option.label}{option.starts_at&&<small>{stamp(option.starts_at,option.timezone||zone,ctx.locale)}</small>} · {option.votes} {p.votes}{item.selected_option_id===option.id&&" ✓"}</span></label>)}</fieldset>
      {ops.notice}{item.allowed_actions.includes("vote")&&<div className="action-row"><button className="button primary" disabled={ops.pending}>{ops.pending?t.busy:p.vote}</button><Button disabled={ops.pending} onClick={()=>void ops.run(async()=>{await vote([]);formRef.current?.querySelectorAll<HTMLInputElement>("input[name=option_id]").forEach(input=>{input.checked=false;});})}>{p.withdraw}</Button></div>}
    </form>{item.decision_note&&<p>{p.decisionNote}: {item.decision_note}</p>}{item.votes.map((v,i)=><small className="individual-vote" key={i}>{v.former?p.former:v.display_name}: {v.option_ids.map(id=>item.options.find(o=>o.id===id)?.label).join(", ")}</small>)}</>;
}
function BringDetails({ctx,item,fulfill}:{ctx:Ctx;item:Bring;fulfill:(id:string,etag:string,fulfilled:boolean)=>void}) {
  const {p,locale}=ctx;
  return <><p>{item.group_label}</p><p>{p.required}: {quantity(item.required_quantity,locale)} · {p.remaining}: {quantity(item.remaining_quantity,locale)} {named(ctx,item.unit)}</p><p>{p.fulfilled}: {quantity(item.fulfilled_quantity,locale)}</p><p>{item.note}</p>
    {item.claims.map(claim=><div className="bring-claim" key={claim.id}><p>{claim.former?p.former:claim.display_name} · {quantity(claim.quantity,locale)} · {named(ctx,claim.state)}</p>{(claim.is_self||item.allowed_actions.includes("fulfill_others"))&&!item.deleted&&item.allowed_actions.includes("claim")&&<Button onClick={()=>fulfill(claim.id,claim.etag,claim.state!=="fulfilled")}>{claim.state==="fulfilled"?p.undoFulfill:p.fulfill}</Button>}</div>)}</>;
}

function UnitInput({value,ctx}:{value:string;ctx:Ctx}) {
  const standard=["count","litre","kg"], [unit,setUnit]=useState(standard.includes(value)?value:"__custom");
  return <><div className="field"><label htmlFor="unit">{ctx.p.unit}</label><select id="unit" name="unit" value={unit} onChange={e=>setUnit(e.target.value)}>{standard.map(code=><option key={code} value={code}>{named(ctx,code)}</option>)}<option value="__custom">{ctx.p.other}</option></select></div>{unit==="__custom"&&<Field name="custom_unit" label={ctx.p.other} value={standard.includes(value)?"":value} required max={30}/>}</>;
}
function PollFields({ctx,item,zone}:{ctx:Ctx;item?:Poll;zone:string}) {
  const {p,t}=ctx,[kind,setKind]=useState(item?.kind??"custom"),[count,setCount]=useState(item?.options.length??2);
  const frozen=item?.has_ever_voted;
  return <><fieldset disabled={frozen}><Field name="question" label={p.question} value={item?.question} required max={200}/><div className="field"><label htmlFor="kind">{p.kind}</label><select id="kind" name="kind" value={kind} onChange={e=>setKind(e.target.value)}><option value="custom">{p.custom}</option><option value="date">{p.date}</option><option value="location">{p.venue}</option></select></div><Select name="mode" label={p.mode} value={item?.mode??"single"} options={[["single",p.single],["multiple",p.multiple]]}/>
    {Array.from({length:count},(_,index)=>{const option=item?.options[index];return <fieldset key={index}><legend>{p.option} {index+1}</legend><Field name={`option_${index}_label`} label={p.option+" "+(index+1)} value={option?.label} required max={200}/>{kind==="date"&&<><Field name={`option_${index}_timezone`} label={t.timezone+" "+(index+1)} value={option?.timezone||zone} required max={80}/><Time prefix={`option_${index}_starts`} label={t.start+" "+(index+1)} value={option?.starts_at} zone={option?.timezone||zone} ctx={ctx}/><Time prefix={`option_${index}_ends`} label={t.end+" "+(index+1)} value={option?.ends_at} zone={option?.timezone||zone} ctx={ctx}/></>}{kind==="location"&&<Field name={`option_${index}_location`} label={p.location+" "+(index+1)} value={option?.location_label} max={500}/>}</fieldset>;})}
    {!frozen&&<div className="action-row"><Button disabled={count>=20} onClick={()=>setCount(n=>n+1)}>{p.addOption}</Button><Button disabled={count<=2} onClick={()=>setCount(n=>n-1)}>{p.removeOption}</Button></div>}</fieldset>
    {frozen&&<p>{p.frozen}</p>}<Time prefix="closes" label={p.deadline} value={item?.closes_at} zone={zone} ctx={ctx}/><p>{p.deadlineHint}</p>
    <input type="hidden" name="option_count" value={count}/></>;
}
function pollInput(fd:FormData,zone:string,item?:Poll):Record<string,unknown> {
  // Deadline is converted from local wall time on the server, including its DST choice.
  const body:Record<string,unknown>=timeInput(fd,"closes");
  if(item?.has_ever_voted)return body;
  const kind=text(fd,"kind");Object.assign(body,{question:text(fd,"question"),kind,mode:text(fd,"mode")});
  body.options=Array.from({length:Number(text(fd,"option_count"))},(_,i)=>{
    const prefix=`option_${i}`,value:Record<string,unknown>={label:text(fd,prefix+"_label")};
    if(kind==="date") {
      value.timezone=text(fd,prefix+"_timezone")||zone;
      for(const side of ["starts","ends"]) {
        value[side+"_local"]=text(fd,prefix+"_"+side+"_local")||null;
        const fold=text(fd,prefix+"_"+side+"_fold");if(fold!=="")value[side+"_fold"]=Number(fold);
      }
    }
    if(kind==="location")value.location_label=text(fd,prefix+"_location")||value.label;
    return value;
  });return body;
}

async function allProgram(eventId:string) {
  const first=(await api<Page<Program>>("/events/"+eventId+"/program")).data;let cursor=first.next_cursor;
  while(cursor){const page=await api<Page<Program>>("/events/"+eventId+"/program?cursor="+encodeURIComponent(cursor));first.items.push(...page.data.items);cursor=page.data.next_cursor;}
  return first;
}
function shifted(value:string|null,zone:string,days:number) {
  const local=localTime(value,zone);if(!local)return "";
  const date=new Date(local+"Z");date.setUTCDate(date.getUTCDate()+days);return date.toISOString().slice(0,16);
}
function RescheduleFields({ctx,event,poll}:{ctx:Ctx;event:Event;poll?:Poll}) {
  const {p,t}=ctx,[program,setProgram]=useState<Page<Program>|null>(null),[error,setError]=useState<unknown>(null),[shift,setShift]=useState(!poll);
  const option=poll?.options.find(o=>o.id===poll.selected_option_id),zone=option?.timezone||event.timezone||"Europe/Berlin";
  const [start,setStart]=useState(localTime(option?.starts_at??event.starts_at,zone));
  useEffect(()=>{allProgram(event.id).then(setProgram).catch(setError);},[event.id]);
  const old=localTime(event.starts_at,event.timezone??zone).slice(0,10),next=start.slice(0,10),days=old&&next?Math.round((Date.parse(next)-Date.parse(old))/86400000):0;
  return <><p>{p.applyHint}</p>{poll?<p>{option?.label} · {stamp(option?.starts_at,zone,ctx.locale)}{option?.ends_at&&" — "+stamp(option.ends_at,zone,ctx.locale)} · {zone}</p>:<><Field name="timezone" label={t.timezone} value={zone} required max={80}/><div className="field"><label htmlFor="starts_local">{t.start}</label><input id="starts_local" name="starts_local" type="datetime-local" value={start} onChange={e=>setStart(e.target.value)}/></div><Select name="starts_fold" label={t.fold+" · "+t.start} value="" options={[["",t.choose],["0",t.earlier],["1",t.later]]}/><Time key={days} prefix="ends" label={t.end} value={event.ends_at?new Date(shifted(event.ends_at,event.timezone??zone,days)+"Z").toISOString():null} zone="UTC" ctx={ctx}/></>}
    {(!poll||poll.kind==="date")&&<><label className="check"><input name="shift" type="checkbox" checked={shift} onChange={e=>setShift(e.target.checked)}/>{p.shift}</label><p>{p.shiftHint}</p>{!old&&<p>{p.noShift}</p>}
    {error&&<p role="alert">{message(error,ctx)}</p>}{!program&&<p role="status">{t.loading}</p>}{shift&&program?.items.map(item=><fieldset key={item.id+":"+days}><legend>{item.title}</legend><input type="hidden" name="program_id" value={item.id}/><input type="hidden" name={`revision_${item.id}`} value={item.revision}/><ProposedTimes item={item} days={days} zone={event.timezone??zone} ctx={ctx} old={!!old}/></fieldset>)}
    <input type="hidden" name="program_etag" value={program?.collection_etag??""}/></>}
  </>;
}
function ProposedTimes({item,days,zone,ctx,old}:{item:Program;days:number;zone:string;ctx:Ctx;old:boolean}) {
  // Uncontrolled fields preserve the user's correction while the dialog is open.
  const start=old?shifted(item.starts_at,zone,days):localTime(item.starts_at,zone),end=old?shifted(item.ends_at,zone,days):localTime(item.ends_at,zone);
  return <><Time prefix={`program_${item.id}_starts`} label={ctx.t.start+" · "+item.title} value={start?new Date(start+"Z").toISOString():null} zone="UTC" ctx={ctx}/><Time prefix={`program_${item.id}_ends`} label={ctx.t.end+" · "+item.title} value={end?new Date(end+"Z").toISOString():null} zone="UTC" ctx={ctx}/></>;
}
async function rescheduleInput(fd:FormData,event:Event,poll?:Poll) {
  const shift=fd.has("shift"),body:Record<string,unknown>=poll?{event_etag:event.etag}:{event:{timezone:text(fd,"timezone"),...timeInput(fd,"starts"),...timeInput(fd,"ends")}};
  if(shift) {
    body.program_etag=text(fd,"program_etag");
    if(!body.program_etag)throw new ApiError("DEPENDENCY_UNAVAILABLE",503);
    body.program_items=fd.getAll("program_id").map(String).map(id=>{
      const row:Record<string,unknown>={id,revision:Number(text(fd,"revision_"+id)),starts_local:text(fd,`program_${id}_starts_local`)||null,ends_local:text(fd,`program_${id}_ends_local`)||null};
      for(const side of ["starts","ends"]) {const fold=text(fd,`program_${id}_${side}_fold`);if(fold!=="")row[side+"_fold"]=Number(fold);}
      return row;
    });
  }
  return body;
}

export function MyPreparation({locale}:{locale:Locale}) {
  const ctx={locale,p:preparationCopy(locale),t:eventCopy(locale)},{p,t}=ctx,r=usePage<Duty>("/me/preparation"),ops=useWrites(ctx),[dialog,setDialog]=useState<DialogSpec|null>(null);
  return <><h2 className="section-title">{p.myDuties}</h2>{r.error&&<p role="alert">{message(r.error,ctx)}</p>}{r.loading&&<p role="status">{t.loading}</p>}<div className="panel list-panel">{r.data?.items.length===0&&<p>{p.emptyDuties}</p>}{r.data?.items.map(duty=><article className="list-row" key={duty.id}><div><h3>{duty.title}</h3><p>{duty.event_title} · {named(ctx,duty.state)} {duty.quantity&&quantity(duty.quantity,locale)+" "+named(ctx,duty.unit)}</p><small>{stamp(duty.due_at,duty.timezone,locale)}</small>{!duty.can_read&&<p>{p.limited}</p>}</div><div className="action-row">
    {duty.can_read&&<Link className="button secondary" href={`/${locale}/events/${duty.event_id}/preparation/${duty.kind==="task"?"tasks":"bring"}`}>{p.preparation} →</Link>}
    {duty.allowed_actions.some(a=>["decline","release"].includes(a))&&<Button onClick={()=>setDialog({title:p.release,fields:<><p>{p.limited}</p><Field name="reason" label={t.reason} required max={1000}/></>,label:t.confirm,run:async fd=>{
      const suffix=duty.kind==="task"?(duty.state==="proposed"?"/assignment/respond":"/assignment/release"):"/claim";
      await ops.write(`/events/${duty.event_id}/${duty.kind==="task"?"tasks":"bring"}/${duty.resource_id}`+suffix,{method:duty.kind==="bring"?"DELETE":"POST",body:{reason:text(fd,"reason"),...(duty.kind==="task"&&duty.state==="proposed"?{decision:"decline"}:{})},etag:duty.etag});await r.reload();
    }})}>{duty.state==="proposed"?p.decline:p.release}</Button>}
  </div></article>)}</div>{r.data?.next_cursor&&<Button onClick={r.more}>{t.more}</Button>}{dialog&&<Dialog spec={dialog} ctx={ctx} close={()=>setDialog(null)}/>}</>;
}
