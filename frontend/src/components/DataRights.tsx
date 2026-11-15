"use client";
import Link from "next/link";
import {useEffect, useRef, useState, type FormEvent} from "react";
import {api, ApiError, type Account} from "@/lib/api";
import type {components} from "@/lib/api-schema";
import type {Locale} from "@/lib/i18n";
import {useResource} from "@/lib/use-resource";
import {MeasurementPreference, MeasurementUsage} from "./Measurement";

type Schema = components["schemas"];
type ExportScope = "account" | "event" | "photos";
type Format = "json" | "csv" | "zip";
const words = {
  de: {
    privacy: "Datenschutz und Daten", export: "Daten exportieren", account: "Konto", event: "Veranstaltung",
    photos: "Fotoalbum", history: "Exportverlauf", download: "Herunterladen", more: "Mehr anzeigen",
    delete: "Konto löschen", deletion: "Kontolöschung", confirm: "Löschung anfordern", password: "Passwort",
    intro: "Der Arbeitszugriff endet sofort. Melde dich erneut an, um sieben Tage lang Exporte herunterzuladen oder Veranstaltungen zu übertragen.",
    login: "Erneut anmelden", until: "Verfügbar bis", due: "Löschung vorgesehen bis",
    pending: "In Warteschlange", running: "Wird erstellt", ready: "Bereit", failed: "Fehlgeschlagen",
    expired: "Abgelaufen", cancel: "Abbrechen", loading: "Wird geladen …", stale: "Erstelle einen neuen Export.",
    error: "Die Aktion konnte nicht abgeschlossen werden.", limit: "Bitte versuche es später erneut.",
    offer: "Übertragung anbieten", offered: "Angebot wartet auf Annahme", revoke: "Angebot zurückziehen",
    staff: "Systemstatus", totp: "Code aus der Authenticator-App", recovery: "Wiederherstellungscode",
    verify: "Bestätigen", staffError: "Der Code konnte nicht bestätigt werden.",
    database: "Datenbank", queue: "Warteschlange", storage: "Speicher", mail: "Zustellung",
    exports: "Exporte", deletions: "Löschungen", deliveries: "Zustellaufträge", gates: "Funktionsfreigaben",
    ok: "Verfügbar", limited: "Begrenzt", local: "Lokaler Posteingang", smtp: "SMTP-Relay", disabled: "Deaktiviert",
    sending: "Wird gesendet", overdue: "Überfällig", completed: "Abgeschlossen", delivery_unknown: "Unbekannter Zustellstatus",
    external_mail: "Externe E-Mail", third_party_email: "E-Mail-Adressen Dritter", analytics: "Analyse", public_events: "Öffentliche Veranstaltungen",
  },
  en: {
    privacy: "Privacy and data", export: "Export data", account: "Account", event: "Event",
    photos: "Photo album", history: "Export history", download: "Download", more: "Load more",
    delete: "Delete account", deletion: "Account deletion", confirm: "Request deletion", password: "Password",
    intro: "Workspace access ends immediately. Sign in again to download exports or transfer events for seven days.",
    login: "Sign in again", until: "Available until", due: "Deletion due by",
    pending: "Queued", running: "Preparing", ready: "Ready", failed: "Failed",
    expired: "Expired", cancel: "Cancel", loading: "Loading …", stale: "Create a new export.",
    error: "The action could not be completed.", limit: "Please try again later.",
    offer: "Offer transfer", offered: "Offer awaiting acceptance", revoke: "Withdraw offer",
    staff: "System status", totp: "Code from your authenticator app", recovery: "Recovery code",
    verify: "Verify", staffError: "The code could not be verified.",
    database: "Database", queue: "Queue", storage: "Storage", mail: "Mail",
    exports: "Exports", deletions: "Deletions", deliveries: "Delivery jobs", gates: "Feature gates",
    ok: "Available", limited: "Limited", local: "Local inbox", smtp: "SMTP relay", disabled: "Disabled",
    sending: "Sending", overdue: "Overdue", completed: "Completed", delivery_unknown: "Unknown delivery status",
    external_mail: "External email", third_party_email: "Third-party email", analytics: "Analytics", public_events: "Public events",
  },
};

export function privacyLabel(locale:Locale) {return words[locale].privacy;}

function message(locale:Locale, cause:unknown) {
  const copy = words[locale];
  if (cause instanceof ApiError) {
    if (cause.status === 429) return copy.limit;
    if (cause.code.startsWith("EXPORT_") && cause.status === 410) return copy.stale;
  }
  return copy.error;
}

export function ExportActions({scope,eventId,locale,onCreated}:{scope:ExportScope;eventId?:string;locale:Locale;onCreated?:()=>void}) {
  const t = words[locale];
  const [job, setJob] = useState<Schema["ExportDTO"]|null>(null);
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const key = useRef<{format:Format;value:string}|null>(null);
  const formats:Format[] = scope === "photos" ? ["zip"] : scope === "event" ? ["json", "csv"] : ["json"];
  async function start(format:Format) {
    setError(""); setWorking(true);
    if (key.current?.format !== format) key.current = {format, value:crypto.randomUUID()};
    try {
      const response = await api<Schema["ExportDTO"]>("/exports", {
        method:"POST", key:key.current.value, body:{scope,format,...(eventId ? {event_id:eventId}: {})},
      });
      key.current = null;
      setJob(response.data);
      onCreated?.();
    } catch (cause) {
      if (!(cause instanceof ApiError) || cause.status !== 0) key.current = null;
      setError(message(locale,cause));
    } finally { setWorking(false); }
  }
  return <div className="action-row">
    {formats.map(format => <button className="button secondary" type="button" key={format} disabled={working}
      onClick={()=>void start(format)}>{t.export} · {format.toUpperCase()}</button>)}
    {job && <Link href={"/"+locale+"/account/privacy"} className="text-link">{t.history}</Link>}
    {error && <p className="notice error" role="alert">{error}</p>}
  </div>;
}

function ExportRow({job,locale}:{job:Schema["ExportDTO"];locale:Locale}) {
  const t = words[locale];
  const [error,setError] = useState("");
  async function download() {
    setError("");
    try {
      const response = await api<Schema["ExportDTO"]>("/exports/"+job.id);
      if (response.data.state !== "ready") {setError(t.stale);return;}
      const anchor = document.createElement("a");
      anchor.href = "/api/v1/exports/"+job.id+"/download";
      anchor.download = "treffuno-"+job.scope+"."+job.format;
      anchor.click();
    } catch (cause) {setError(message(locale,cause));}
  }
  return <li className="list-row"><div>
    <strong>{t[job.scope as ExportScope] ?? t.export} · {job.format.toUpperCase()}</strong>
    <p><time dateTime={job.created_at}>{new Date(job.created_at).toLocaleString(locale)}</time> · {t[job.state as keyof typeof t] ?? t.failed}</p>
    {error&&<p role="alert" className="notice error">{error}</p>}
  </div>{job.state==="ready"&&<button className="button secondary" type="button" onClick={()=>void download()}>{t.download}</button>}</li>;
}

export function Privacy({locale,account,onDeleted}:{locale:Locale;account:Account;onDeleted:()=>void}) {
  const t = words[locale];
  const status = useResource<Schema["DeletionDTO"]>("/me/deletion");
  const history = useResource<Schema["ExportPage"]>("/exports");
  const [error,setError] = useState("");
  const [working,setWorking] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const {reload} = history;
  useEffect(()=>{
    if(!history.data?.items.some(item=>["pending","running"].includes(item.state)))return;
    const timer=setInterval(()=>{if(document.visibilityState==="visible")reload();},3000);
    return ()=>clearInterval(timer);
  },[history.data,reload]);
  async function request(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if(working)return;
    setWorking(true);
    setError("");
    const data = new FormData(event.currentTarget);
    try {
      await api("/me/deletion",{method:"POST",body:{scope:"account",password:data.get("password")}});
      dialog.current?.close();
      onDeleted();
    } catch(cause) {setError(message(locale,cause));}
    finally {setWorking(false);}
  }
  return <section className="account-page"><h1>{t.privacy}</h1>
    {account.state==="active"&&<MeasurementPreference account={account} locale={locale}/>}
    <section className="panel"><h2>{t.history}</h2><ExportActions scope="account" locale={locale} onCreated={reload}/>
      {history.loading&&<p role="status">{t.loading}</p>}
      {!!history.error&&<p role="alert">{message(locale,history.error)}</p>}
      <ul className="finance-list">{history.data?.items.map(job=><ExportRow key={job.id} job={job} locale={locale}/>)}</ul>
      {history.data?.next_cursor&&<button className="button secondary" onClick={history.more}>{t.more}</button>}
    </section>
    <section className="panel"><h2>{t.deletion}</h2>
      {status.loading&&<p role="status">{t.loading}</p>}
      {!!status.error&&<p role="alert">{message(locale,status.error)}</p>}
      {status.data?.state==="active"&&<button className="button danger-button" onClick={()=>{setError("");dialog.current?.showModal();}}>{t.delete}</button>}
      {status.data?.grace_until&&<p>{t.until} <time dateTime={status.data.grace_until}>{new Date(status.data.grace_until).toLocaleString(locale)}</time></p>}
      {status.data?.due_at&&<p>{t.due} <time dateTime={status.data.due_at}>{new Date(status.data.due_at).toLocaleString(locale)}</time></p>}
      {status.data?.owned_events.map(event=><Ownership key={event.id} event={event} locale={locale} refresh={status.reload}/>)}
    </section>
    <dialog className="confirm-dialog finance-dialog" ref={dialog} aria-labelledby="confirm-deletion">
      <form onSubmit={e=>void request(e)}><h2 id="confirm-deletion">{t.delete}</h2>
        <p>{t.intro}</p>
        <label className="field">{t.password}<input name="password" type="password" autoComplete="current-password" required maxLength={128}/></label>
        {error&&<p role="alert" className="notice error">{error}</p>}
        <div className="action-row">
          <button className="button secondary" type="button" onClick={()=>dialog.current?.close()}>{t.cancel}</button>
          <button className="button danger-button" disabled={working}>{t.confirm}</button>
        </div>
      </form>
    </dialog>
  </section>;
}

function Ownership({event,locale,refresh}:{event:Schema["OwnedEvent"];locale:Locale;refresh:()=>void}) {
  const t = words[locale];
  const [error,setError] = useState("");
  const [working,setWorking] = useState(false);
  async function send(form?:FormEvent<HTMLFormElement>) {
    form?.preventDefault();
    if (working) return;
    const target = form?.currentTarget;
    const fields = target ? new FormData(target) : null;
    setWorking(true);setError("");
    try {
      await api("/events/"+event.id+"/ownership",{
        method:fields?"POST":"DELETE",etag:event.etag,key:crypto.randomUUID(),
        body:fields?{candidate_member_id:fields.get("candidate"),password:fields.get("password")}:{},
      });
      target?.reset();
      refresh();
    } catch(cause) {setError(message(locale,cause));}
    finally {setWorking(false);}
  }
  return <article><h3>{event.title}</h3>
    {event.offer_id ? <div className="action-row"><p>{t.offered}</p><button className="button secondary" type="button" disabled={working}
      onClick={()=>void send()}>{t.revoke}</button></div>:
      event.candidates.length>0&&<form onSubmit={e=>void send(e)}>
        <label className="field">{t.offer}<select name="candidate" required>{event.candidates.map(row=><option key={row.id} value={row.id}>{row.name}</option>)}</select></label>
        <label className="field">{t.password}<input name="password" type="password" required autoComplete="current-password"/></label>
        <button className="button secondary" disabled={working}>{t.offer}</button>
      </form>}
    {error&&<p role="alert" className="notice error">{error}</p>}
  </article>;
}

export function Staff({locale}:{locale:Locale}) {
  const t=words[locale];
  const status=useResource<Schema["StaffStatus"]>("/staff/status");
  const [kind,setKind]=useState("totp");
  const [error,setError]=useState("");
  const [working,setWorking]=useState(false);
  const needsMfa=status.error instanceof ApiError&&status.error.code==="MFA_REQUIRED";
  function label(key:string) {return t[key as keyof typeof t]??t.error;}
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields=new FormData(event.currentTarget);
    setWorking(true);setError("");
    try{await api("/auth/mfa/verify",{method:"POST",body:{kind,code:fields.get("code")}});status.reload();}
    catch(cause){setError(cause instanceof ApiError&&cause.status===429?t.limit:t.staffError);}
    finally{setWorking(false);}
  }
  return <section className="account-page"><h1>{t.staff}</h1>
    {status.loading&&<p role="status">{t.loading}</p>}
    {needsMfa?<form className="panel" onSubmit={e=>void submit(e)}>
      <label className="field">{t.verify}<select value={kind} onChange={e=>setKind(e.target.value)}>
        <option value="totp">{t.totp}</option><option value="recovery">{t.recovery}</option>
      </select></label>
      <label className="field">{kind==="totp"?t.totp:t.recovery}<input name="code" required maxLength={32}
        inputMode={kind==="totp"?"numeric":"text"} autoComplete="one-time-code"/></label>
      {error&&<p role="alert">{error}</p>}
      <button className="button primary" disabled={working}>{t.verify}</button>
    </form>:status.error?<p role="alert">{t.error}</p>:status.data&&
      <><div className="panel">{Object.entries(status.data).map(([key,value])=><section key={key}><h2>{label(key)}</h2>
      {typeof value==="object"?<dl>{Object.entries(value).map(([name,count])=><div key={name}>
        <dt>{label(name)}</dt><dd>{typeof count==="boolean"?(count?t.ok:t.disabled):Number(count)}</dd>
      </div>)}</dl>:<p>{label(value)}</p>}</section>)}</div><MeasurementUsage locale={locale}/></>}
  </section>;
}
