"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { api, ApiError, type Account, type Session } from "@/lib/api";
import { copy, type Locale } from "@/lib/i18n";
import { clearToken, useToken } from "@/lib/token";
import { localReturn } from "@/lib/safe";
import LiveUpdates from "./LiveUpdates";
import { revokeViews, watchRefresh } from "@/lib/live";
import EventsWorkspace from "./EventsWorkspace";
import { PersonalFinances } from "./FinanceWorkspace";
import { IdentityMedia } from "./Materials";
import Notifications, { MailAction, NotificationLink, NotificationPreferences } from "./Notifications";
import { Privacy, Staff, privacyLabel } from "./DataRights";
import { financeCopy } from "@/lib/finance-copy";

type Fields=Record<string,string>;
export default function App({locale,path,returnTo}:{locale:Locale;path:string;returnTo?:string}) {
  const t=copy[locale],router=useRouter();
  const [account,setAccount]=useState<Account|null>(null);
  const [loaded,setLoaded]=useState(false);
  const [connectionError,setConnectionError]=useState(false);
  const [etag,setEtag]=useState("");
  const [pending,setPending]=useState(false);
  const [message,setMessage]=useState("");
  const [bad,setBad]=useState(false);
  const [fields,setFields]=useState<Fields>({});
  const [sent,setSent]=useState(false);
  const [needsPassword,setNeedsPassword]=useState(false);
  const [sessions,setSessions]=useState<Session[]>([]);
  const [nextCursor,setNextCursor]=useState<string|null>(null);
  const token=useToken(path);
  const url=(p:string)=>"/"+locale+(p?"/"+p:"");
  const limited=account?.state==="deletion_pending";
  const protectedPage=path==="account/privacy"||path==="staff"||path==="account"||path==="account/sessions"||path.startsWith("account/finances")||path.startsWith("events")||path==="contacts"||path==="notifications"||path==="account/notifications";
  useEffect(()=>{
    let alive=true;
    api<Account>("/me").then(r=>{if(alive){setAccount(r.data);setEtag(r.etag);}})
      .catch(e=>{if(alive&&(!(e instanceof ApiError)||e.status!==401))setConnectionError(true);})
      .finally(()=>{if(alive)setLoaded(true);});
    const stop=watchRefresh(()=>{void api<Account>("/me").catch(error=>{if(alive&&error instanceof ApiError&&error.status===401){revokeViews();setAccount(null);setSessions([]);}});},"/me",()=>{if(alive){setAccount(null);setSessions([]);}});
    return ()=>{alive=false;stop();};
  },[]);
  useEffect(()=>{
    let alive=true;
    if(path==="account/sessions"&&account) api<{items:Session[];next_cursor:string|null}>("/me/sessions")
      .then(r=>{if(alive){setSessions(r.data.items);setNextCursor(r.data.next_cursor);}}).catch(()=>{if(alive)setConnectionError(true);});
    const stop=path==="account/sessions"?watchRefresh(()=>{void api<{items:Session[];next_cursor:string|null}>("/me/sessions").then(r=>{if(alive){setSessions(r.data.items);setNextCursor(r.data.next_cursor);}}).catch(()=>{});},"/me/sessions"):()=>{};
    return ()=>{alive=false;stop();};
  },[path,account]);
  function describe(e:unknown) {
    if(!(e instanceof ApiError)) return t.network;
    const messages:Record<string,string>={
      AUTH_INVALID:t.authInvalid,AUTHENTICATION_REQUIRED:t.signedOut,
      EMAIL_VERIFICATION_REQUIRED:t.verifyRequired,VERIFICATION_PROOF_REQUIRED:t.proof,
      RATE_LIMITED:t.limit,CSRF_FAILED:t.csrf,REVISION_CHANGED:t.conflict,
      TOKEN_UNAVAILABLE:t.invalidLink,NICKNAME_UNAVAILABLE:t.nicknameUnavailable,
      NICKNAME_CHANGE_LIMIT:t.nicknameLimit,NETWORK_ERROR:t.network,DEPENDENCY_UNAVAILABLE:t.network,
      REAUTHENTICATION_REQUIRED:t.proof,EMAIL_UNAVAILABLE:t.invalid,
    };
    return messages[e.code] ?? t.generic;
  }
  async function perform(action:()=>Promise<void>) {
    if(pending)return;
    setPending(true);setMessage("");setFields({});setBad(false);
    try {await action();}
    catch(e) {
      setBad(true);
      setMessage(describe(e));
      if(e instanceof ApiError) {
        setFields(Object.fromEntries(e.fields.map(f=>[f.field,f.field==="password"?t.weakPassword:t.invalid])));
        if(e.code==="VERIFICATION_PROOF_REQUIRED")setNeedsPassword(true);
      }
    } finally {setPending(false);}
  }
  function submit(event:FormEvent<HTMLFormElement>,action:(fd:FormData)=>Promise<void>) {
    event.preventDefault();
    const fd=new FormData(event.currentTarget);
    void perform(()=>action(fd));
  }
  function value(fd:FormData,key:string){return String(fd.get(key) ?? "");}
  function field(name:string,label:string,options:{type?:string;hint?:string;auto?:string;initial?:string;min?:number;max?:number;required?:boolean}={}) {
    return <div className="field"><label htmlFor={name}>{label}</label>
      <input id={name} name={name} type={options.type??"text"} defaultValue={options.initial}
        autoComplete={options.auto} required={options.required!==false} minLength={options.min} maxLength={options.max}
        aria-invalid={fields[name]?true:undefined} aria-describedby={fields[name]?name+"-error":options.hint?name+"-hint":undefined}/>
      {options.hint&&<small id={name+"-hint"}>{options.hint}</small>}
      {fields[name]&&<span className="field-error" id={name+"-error"}>{fields[name]}</span>}</div>;
  }
  function button(label:string=t.save){return <button className="button primary" disabled={pending} type="submit">{pending?t.busy:label}</button>;}
  function notice(){return message?<div role={bad?"alert":"status"} className={"notice "+(bad?"error":"success")}>{message}</div>:null;}
  function heading(title:string,intro:string){return <div className="page-heading"><span className="eyebrow">TREFFUNO</span><h1>{title}</h1><p>{intro}</p></div>;}
  function panel(title:string,intro:string,children:ReactNode){return <section className="form-page">{heading(title,intro)}<div className="panel">{children}</div></section>;}
  const other=locale==="de"?"en":"de";
  const destination=localReturn(returnTo??"",url("events"));
  const query=returnTo?"?return_to="+encodeURIComponent(destination):"";
  const otherPath="/"+other+(path?"/"+path:"")+query;
  const otherHref=otherPath+(token?"#token="+encodeURIComponent(token):"");
  let content:ReactNode;
  if(protectedPage&&!loaded) content=<section className="form-page"><p role="status">{t.loading}</p></section>;
  else if(protectedPage&&connectionError&&!account) content=panel(t.network,"",<button className="button" onClick={()=>window.location.reload()}>{t.retry}</button>);
  else if(protectedPage&&!account) content=panel(t.signedOut,t.signedOutIntro,<Link className="button primary" href={url("auth/login")}>{t.login}</Link>);
  else if(protectedPage&&limited&&path!=="account/privacy") content=panel(privacyLabel(locale),"",<Link className="button secondary" href={url("account/privacy")}>{privacyLabel(locale)}</Link>);
  else if(path==="account/privacy"&&account?.email_verified) content=<Privacy locale={locale} onDeleted={()=>{revokeViews();setAccount(null);router.push(url("auth/login")+"?return_to="+encodeURIComponent(url("account/privacy")));}}/>;
  else if(path==="staff"&&account?.is_staff) content=<Staff locale={locale}/>;
  else if(path==="staff"||path==="account/privacy") content=panel(t.verifyRequired,t.verifyPending,<Link href={url("account")}>{t.account}</Link>);
  else if(path==="auth/register") content=panel(t.registerTitle,t.registerIntro,
    sent?<>{notice()}<h2>{t.checkInbox}</h2><p>{t.privacyNote}</p><Link className="text-link" href={url("auth/login")+query}>{t.backLogin} →</Link></>:
    <form onSubmit={e=>submit(e,async fd=>{
      if(value(fd,"password")!==value(fd,"confirmation")){setBad(true);setMessage(t.mismatch);return;}
      await api("/auth/register",{method:"POST",body:{email:value(fd,"email"),password:value(fd,"password"),
        nickname:value(fd,"nickname"),display_name:value(fd,"display_name"),locale,adult_confirmed:fd.get("adult")==="on"}});
      setSent(true);setMessage(t.sent);
    })}>
      {field("display_name",t.displayName,{auto:"nickname",max:80})}
      {field("nickname",t.nickname,{hint:t.nicknameHint,auto:"username",min:3,max:30})}
      {field("email",t.email,{type:"email",auto:"email",max:254})}
      {field("password",t.password,{type:"password",auto:"new-password",min:12,max:128,hint:t.passwordHint})}
      {field("confirmation",t.confirmPassword,{type:"password",auto:"new-password",min:12,max:128})}
      <label className="check"><input name="adult" type="checkbox" required/>{t.adult}</label>
      {notice()}{button(t.start)}<p className="form-footer"><Link href={url("auth/login")}>{t.login}</Link></p>
    </form>);
  else if(path==="auth/login") content=panel(t.loginTitle,t.loginIntro,<form onSubmit={e=>submit(e,async fd=>{
    const r=await api<Account>("/auth/login",{method:"POST",body:{email:value(fd,"email"),password:value(fd,"password")}});
    setAccount(r.data);router.push(r.data.state==="deletion_pending"?url("account/privacy"):r.data.email_verified?destination:url("account"));
  })}>
    {field("email",t.email,{type:"email",auto:"username",max:254})}
    {field("password",t.password,{type:"password",auto:"current-password",max:128})}
    <Link className="text-link subtle-link" href={url("auth/forgot")}>{t.forgot}</Link>
    {notice()}{button(t.login)}<p className="form-footer"><Link href={url("auth/register")}>{t.start}</Link></p>
  </form>);
  else if(path==="auth/forgot") content=panel(t.forgotTitle,t.forgotIntro,<form onSubmit={e=>submit(e,async fd=>{
    await api("/auth/password-reset",{method:"POST",body:{email:value(fd,"email")}});setMessage(t.sent);
  })}>{field("email",t.email,{type:"email",auto:"email",max:254})}{notice()}{button(t.send)}<p className="form-footer"><Link href={url("auth/login")}>{t.backLogin}</Link></p></form>);
  else if(path==="auth/verify") content=panel(t.verifyTitle,t.verifyIntro,
    sent?<>{notice()}<Link className="button primary" href={url("auth/login")}>{t.login}</Link></>:
    !token?<><div role="status" className="notice">{t.invalidLink}</div><Link href={url("auth/login")}>{t.backLogin}</Link></>:
    <form onSubmit={e=>submit(e,async fd=>{
      const body:{token:string;password?:string}={token};
      if(needsPassword)body.password=value(fd,"password");
      await api("/auth/verify-email",{method:"POST",body});
      setSent(true);setMessage(t.verified);clearToken(token);
    })}>{needsPassword&&field("password",t.password,{type:"password",auto:"current-password",hint:t.proof,max:128})}
      {notice()}{button(t.verify)}</form>);
  else if(path==="auth/reset") content=panel(t.resetTitle,t.passwordHint,
    sent?<>{notice()}<Link className="button primary" href={url("auth/login")}>{t.login}</Link></>:
    !token?<><div role="status" className="notice">{t.invalidLink}</div><Link href={url("auth/forgot")}>{t.send}</Link></>:
    <form onSubmit={e=>submit(e,async fd=>{
      if(value(fd,"password")!==value(fd,"confirmation")){setBad(true);setMessage(t.mismatch);return;}
      await api("/auth/password-reset/complete",{method:"POST",body:{token,password:value(fd,"password")}});
      setSent(true);setMessage(t.resetDone);setAccount(null);clearToken(token);
    })}>{field("password",t.password,{type:"password",auto:"new-password",min:12,max:128})}
      {field("confirmation",t.confirmPassword,{type:"password",auto:"new-password",min:12,max:128})}{notice()}{button(t.reset)}</form>);
  else if(path==="notifications/verify"||path==="notifications/unsubscribe") content=<MailAction locale={locale} token={token} verify={path==="notifications/verify"}/>;
  else if(path==="notifications"&&account?.email_verified) content=<Notifications locale={locale}/>;
  else if(path==="account/notifications"&&account?.email_verified) content=<NotificationPreferences locale={locale}/>;
  else if((path==="notifications"||path==="account/notifications")&&account) content=panel(t.verifyRequired,t.verifyPending,<Link className="text-link" href={url("account")}>{t.account}</Link>);
  else if(path==="account"&&account) content=<section className="account-page">{heading(t.profileTitle,t.profileIntro)}
    <div className="account-grid"><div className="panel"><form onSubmit={e=>submit(e,async fd=>{
      const r=await api<Account>("/me",{method:"PATCH",etag,key:crypto.randomUUID(),body:{
        display_name:value(fd,"display_name"),nickname:value(fd,"nickname"),locale:value(fd,"locale"),
        timezone:value(fd,"timezone"),discoverable:fd.get("discoverable")==="on"}});
      setAccount(r.data);setEtag(r.etag);setMessage(t.changed);
    })}>
      {field("display_name",t.displayName,{initial:account.display_name,max:80})}
      {field("nickname",t.nickname,{initial:account.nickname,min:3,max:30,hint:t.nicknameHint})}
      <div className="field"><label htmlFor="locale">{t.locale}</label><select id="locale" name="locale" defaultValue={account.locale}><option value="de">Deutsch</option><option value="en">English</option></select></div>
      {field("timezone",t.timezone,{initial:account.timezone,max:80})}
      <label className="check"><input name="discoverable" type="checkbox" defaultChecked={account.discoverable}/>{t.discoverable}</label>
      {notice()}{button()}
    </form></div>
    <aside className="panel side-panel"><IdentityMedia accountId={account.id} currentId={account.avatar_id} locale={locale}
      editable={account.email_verified} etag={etag} onSaved={()=>void api<Account>("/me").then(result=>{setAccount(result.data);setEtag(result.etag);})}/><h2>{account.display_name}</h2><p>@{account.nickname}</p><p className="private-email">{account.email}</p>
      {account.email_verified&&<Link className="button secondary" href={url("account/privacy")}>{privacyLabel(locale)}</Link>}
      {account.is_staff&&<Link className="button secondary" href={url("staff")}>{locale==="de"?"Systemstatus":"System status"}</Link>}
      <Link className="button secondary" href={url("account/sessions")}>{t.sessions} →</Link>
      <button className="button secondary" disabled={pending} onClick={()=>void perform(async()=>{
        await api("/auth/logout",{method:"POST",body:{}});revokeViews();setAccount(null);router.push(url(""));
      })}>{t.logout}</button>
      <details><summary>{t.emailChange}</summary><p>{t.emailChangeHint}</p><form onSubmit={e=>submit(e,async fd=>{
        await api("/auth/reauthenticate",{method:"POST",body:{password:value(fd,"current_password")}});
        await api("/me/email-change",{method:"POST",key:crypto.randomUUID(),body:{email:value(fd,"new_email")}});
        setMessage(t.sent);
      })}>{field("new_email",t.newEmail,{type:"email",auto:"email",max:254})}
        {field("current_password",t.currentPassword,{type:"password",auto:"current-password",max:128})}{button(t.send)}</form></details>
    </aside></div></section>;
  else if(path==="account/sessions"&&account) content=<section className="account-page">{heading(t.sessions,t.sessionIntro)}{notice()}
    <div className="panel"><div className="session-list">{sessions.map(item=><article className="session" key={item.id}>
      <div><h2>{item.is_current?t.currentSession:t.otherSession}</h2><p>{t.since} {new Intl.DateTimeFormat(locale,{dateStyle:"medium",timeStyle:"short",timeZone:account.timezone}).format(new Date(item.issued_at))}</p></div>
      <button className="button secondary" disabled={pending} onClick={()=>void perform(async()=>{
        await api("/me/sessions/"+item.id,{method:"DELETE"});
        if(item.is_current){setAccount(null);router.push(url("auth/login"));}
        else{setSessions(list=>list.filter(row=>row.id!==item.id));setMessage(t.changed);}
      })}>{t.endSession}</button></article>)}</div>
      {nextCursor&&<button className="button secondary" disabled={pending} onClick={()=>void perform(async()=>{
        const r=await api<{items:Session[];next_cursor:string|null}>("/me/sessions?cursor="+encodeURIComponent(nextCursor));
        setSessions(items=>[...items,...r.data.items]);setNextCursor(r.data.next_cursor);
      })}>{locale==="de"?"Weitere laden":"Load more"}</button>}
      <Link className="text-link" href={url("account")}>← {t.account}</Link></div></section>;
  else if(path.startsWith("account/finances")) content=<section className="account-page">
    {account?.email_verified?<PersonalFinances path={path} locale={locale}/>:<p className="notice warning">{t.verifyPending}</p>}
  </section>;
  else if((path.startsWith("events")||path==="contacts")&&account?.email_verified||path.startsWith("i/")||path.startsWith("join/")) content=<EventsWorkspace locale={locale} path={path} account={account} token={token}/>;
  else if((path.startsWith("events")||path==="contacts")&&account) content=<section className="account-page">
    {heading(t.welcome+", "+account.display_name+".",t.dashboardIntro)}
    {!account.email_verified&&<div className="notice warning"><p>{t.verifyPending}</p>
      <button className="button secondary" disabled={pending} onClick={()=>void perform(async()=>{
        await api("/auth/email-verification",{method:"POST",body:{email:account.email}});setMessage(t.sent);
      })}>{t.resend}</button></div>}
    {notice()}<div className="panel empty-state"><span className="empty-icon" aria-hidden="true">✳</span><h2>{t.emptyEvents}</h2><p>{t.emptyEventsHint}</p>
      <Link className="text-link" href={url("account")}>{t.account} →</Link></div></section>;
  else if(path==="help") content=<section className="reading-page">{heading(t.helpTitle,t.helpIntro)}
    <div className="panel"><ol className="help-steps">{[t.help1,t.help2,t.help3].map((p,i)=><li key={i}><span>{i+1}</span><p>{p}</p></li>)}</ol>
      <Link className="button primary" href={url(account?"account":"auth/register")}>{account?t.account:t.start}</Link></div></section>;
  else if(path==="example") content=<section className="reading-page">{heading(t.demoTitle,t.demoIntro)}
    <div className="demo-banner">{t.demoLabel}</div><Example locale={locale}/></section>;
  else content=<section className="hero"><div className="hero-copy"><span className="eyebrow">{t.eyebrow}</span><h1>{t.tagline}</h1><p className="lead">{t.intro}</p>
    <div className="hero-actions"><Link className="button primary" href={url(account?"events":"auth/register")}>{account?t.events:t.start}<span aria-hidden="true">↗</span></Link>
      <Link className="text-link" href={url("example")}>{t.example} →</Link></div>
    <p className="hero-note">{t.privacyNote}</p><div className="small-rule"/><span className="hero-caption">DE / EN · Treffuno</span></div>
    <div className="hero-visual"><div className="orbit orbit-one"/><div className="orbit orbit-two"/><Example locale={locale} compact/></div></section>;

  return <><a href="#main" className="skip-link">{locale==="de"?"Zum Inhalt":"Skip to content"}</a>
    <header className="header"><Link href={url("")} className="brand" aria-label="Treffuno"><span className="brand-mark" aria-hidden="true"><i/><i/></span>treffuno<span className="brand-dot">.</span></Link>
      <nav aria-label={locale==="de"?"Hauptnavigation":"Main navigation"}>
        <Link className="nav-help" href={url("help")}>{t.help}</Link>
        <Link className="language" href={otherHref} lang={other} onClick={e=>{
          const dirty=Array.from(document.querySelectorAll<HTMLInputElement>("form input")).some(input=>input.type!=="checkbox"&&input.value!==input.defaultValue);
          if(dirty&&!window.confirm(t.discard)){e.preventDefault();return;}
          if(token&&!e.ctrlKey&&!e.metaKey&&!e.shiftKey&&!e.altKey&&e.button===0){e.preventDefault();router.push(otherPath);}
        }}>{other.toUpperCase()}</Link>
        {account?<><Link href={url(limited?"account/privacy":"account")} className="nav-account">{t.account}</Link><button className="nav-logout" disabled={pending} onClick={()=>void perform(async()=>{
          await api("/auth/logout",{method:"POST",body:{}});revokeViews();setAccount(null);router.push(url(""));
        })}>{t.logout}</button></>:<Link className="button nav-button" href={url("auth/login")}>{t.login}</Link>}
      </nav></header>
    {account?.email_verified&&!limited&&<nav className="workspace-nav" aria-label={locale==="de"?"Persönlicher Bereich":"Personal space"}><Link href={url("events")}>{t.events}</Link><Link href={url("contacts")}>{locale==="de"?"Kontakte":"Contacts"}</Link><Link href={url("account/finances")}>{financeCopy(locale).statements}</Link><NotificationLink locale={locale}/></nav>}
    {account?.email_verified&&!limited&&<LiveUpdates accountId={account.id} eventId={path.includes("/invitation/")?undefined:path.match(/^events\/([a-f0-9-]{36})/i)?.[1].toLowerCase()} locale={locale} onLost={()=>{setAccount(null);setSessions([]);}}/>}
    <main id="main">{content}</main><footer><Link className="footer-brand" href={url("")}>treffuno.</Link><p>{t.footer}</p><Link href={url("help")}>{t.help}</Link></footer></>;
}
function Example({locale,compact=false}:{locale:Locale;compact?:boolean}) {
  const t=copy[locale];
  return <div className={"example-card "+(compact?"compact":"")}><div className="example-cover"><span aria-hidden="true" className="sun"/><div className="hill hill-one"/><div className="hill hill-two"/><span className="example-tag">{t.demoLabel}</span></div>
    <div className="example-content"><p className="eyebrow">{t.date}</p><h2>{t.demoTitle}</h2><p className="example-subtitle">{t.together}</p><div className="example-divider"/><h3>{t.prep}</h3>
      {[t.demoTask1,t.demoTask2,t.demoTask3].map((label,i)=><div className="example-task" key={label}><span aria-hidden="true" className={"task-dot "+(i===0?"checked":"")}>{i===0?"✓":""}</span><span>{label}</span><span className="task-state">{i===0?t.done:t.open}</span></div>)}
    </div></div>;
}
