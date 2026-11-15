
"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { api, ApiError } from "@/lib/api";
import { useResource } from "@/lib/use-resource";
import { refreshViews } from "@/lib/live";
import { clearToken } from "@/lib/token";
import type { Locale } from "@/lib/i18n";

const labels = {
  de: {
    title:"Benachrichtigungen", settings:"Benachrichtigungen einstellen", empty:"Keine Benachrichtigungen.",
    read:"Als gelesen markieren", unread:"Ungelesen", more:"Mehr laden", loading:"Wird geladen…",
    failed:"Die Aktion konnte nicht abgeschlossen werden.", stale:"Die Einstellungen wurden geändert. Lade sie neu.",
    save:"Speichern", saved:"Gespeichert", reload:"Neu laden", email:"E-Mail", inApp:"In Treffuno",
    mute:"Für diese Veranstaltung stummschalten", unmute:"Benachrichtigungen wieder aktivieren",
    calendar:"Kalender", download:"Kalenderdatei herunterladen", send:"Kalenderdatei per E-Mail anfordern",
    queued:"Die Anfrage wurde gespeichert.", subscription:"Benachrichtigungen für Gäste",
    synthetic:"Gib deine eigene synthetische Adresse mit @example.invalid ein.",
    changes:"Wichtige Änderungen", consent:"Ich möchte die ausgewählten E-Mails erhalten.",
    subscribe:"Bestätigung anfordern", checkMail:"Öffne die Bestätigung in der lokalen Mailbox.",
    verify:"Abonnement bestätigen", unsubscribe:"Benachrichtigungen abbestellen", scope:"Welche E-Mails?",
    confirmed:"Abonnement bestätigt.", removed:"Die Abbestellung wurde gespeichert.", invalid:"Der Link ist nicht verfügbar.",
    event:"Diese Veranstaltung", organizer:"Von diesem Organisator", global_invites:"Alle Einladungen", global_optional:"Alle optionalen E-Mails",
  },
  en: {
    title:"Notifications", settings:"Notification settings", empty:"No notifications.",
    read:"Mark as read", unread:"Unread", more:"Load more", loading:"Loading…",
    failed:"The action could not be completed.", stale:"The settings changed. Reload them and try again.",
    save:"Save", saved:"Saved", reload:"Reload", email:"Email", inApp:"In Treffuno",
    mute:"Mute this event", unmute:"Resume notifications",
    calendar:"Calendar", download:"Download calendar file", send:"Request calendar file by email",
    queued:"Your request was saved.", subscription:"Guest notifications",
    synthetic:"Use your own synthetic address ending in @example.invalid.",
    changes:"Important changes", consent:"I want to receive the selected emails.",
    subscribe:"Request confirmation", checkMail:"Open the confirmation in the local mailbox.",
    verify:"Confirm subscription", unsubscribe:"Unsubscribe from notifications", scope:"Which emails?",
    confirmed:"Subscription confirmed.", removed:"Your unsubscribe request was saved.", invalid:"This link is unavailable.",
    event:"This event", organizer:"From this organizer", global_invites:"All invitations", global_optional:"All optional emails",
  },
};

const types: Record<string, [string, string]> = {
  export_ready:["Export ist bereit", "Export ready"], owner_deletion:["Veranstaltung wird gelöscht", "Event scheduled for deletion"],
  invitation:["Einladung", "Invitation"], application_decision:["Entscheidung zur Anfrage", "Application decision"],
  seat_offer:["Platz verfügbar", "Place available"], task_assignment:["Neue Aufgabe", "New task"],
  task_due:["Frist nähert sich", "Task deadline approaching"], task_overdue:["Aufgabe überfällig", "Task overdue"],
  message:["Antwort oder Erwähnung", "Reply or mention"], comment:["Neuer Kommentar", "New comment"],
  important_event_change:["Veranstaltung geändert", "Event changed"], expense_approval:["Ausgabe prüfen", "Review an expense"],
  transfer_confirmation:["Überweisung prüfen", "Review a transfer"],
};

const groups: Record<string, [string, string]> = {
  invitations:["Einladungen und Teilnahme", "Invitations and participation"],
  important_changes:["Wichtige Änderungen", "Important changes"], tasks:["Aufgabenzuweisungen", "Task assignments"],
  task_reminders:["Fristerinnerungen", "Task deadline reminders"],
  chat:["Austausch", "Discussion"], finance:["Ausgaben", "Finances"], digest:["Tägliche Zusammenfassung", "Daily summary"],
  calendar:["Kalenderdateien", "Calendar files"],
};

type Notice = {id:string; type:string; path:string; created_at:string; read_at:string|null};
type Page = {items:Notice[]; unread_count:number; next_cursor:string|null};
type Category = {type_group:string; in_app:boolean; email:boolean};
type Preferences = {preferences:Category[]; muted_event_ids:string[]; etag:string};
const center = "/me/notifications";
const preferences = "/me/notification-preferences";

function message(error:unknown, locale:Locale) {
  const t = labels[locale];
  if (error instanceof ApiError && error.code === "REVISION_CHANGED") return t.stale;
  if (error instanceof ApiError && [401, 403, 404, 410].includes(error.status)) return t.invalid;
  if (error instanceof ApiError && error.code === "CALENDAR_UNAVAILABLE") {
    return locale === "de" ? "Die Kalenderdatei ist noch nicht verfügbar." : "The calendar file is not available yet.";
  }
  if (error instanceof ApiError && error.code === "CALENDAR_EMAIL_DISABLED") {
    return locale === "de" ? "Kalender-E-Mails sind deaktiviert." : "Calendar emails are disabled.";
  }
  return t.failed;
}

function useAction(locale:Locale) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  async function submit(action: () => Promise<unknown>, success:string) {
    if (pending) return;
    setPending(true);
    setError("");
    setStatus("");
    try {
      await action();
      setStatus(success);
    } catch (e) {
      setError(message(e, locale));
    } finally {
      setPending(false);
    }
  }
  const feedback = <>{error && <p className="notice error" role="alert">{error}</p>}
    {status && <p className="notice" role="status">{status}</p>}</>;
  return {pending, submit, feedback};
}

export function NotificationLink({locale}:{locale:Locale}) {
  const t = labels[locale];
  const page = useResource<Page>(center);
  return <Link href={"/" + locale + "/notifications"}>
    {t.title}{!!page.data?.unread_count && <span aria-label={t.unread}> · {page.data.unread_count}</span>}
  </Link>;
}

export default function Notifications({locale}:{locale:Locale}) {
  const t = labels[locale];
  const page = useResource<Page>(center);
  const action = useAction(locale);
  const [selected, setSelected] = useState<string[]>([]);
  function mark(event:FormEvent) {
    event.preventDefault();
    void action.submit(async () => {
      await api(center + "/read", {method:"POST", body:{ids:selected}, key:crypto.randomUUID()});
      setSelected([]);
      refreshViews();
    }, t.saved);
  }
  return <section className="account-page">
    <h1>{t.title}</h1><Link className="text-link" href={"/" + locale + "/account/notifications"}>{t.settings}</Link>
    {page.loading && <p role="status">{t.loading}</p>}
    {!!page.error && <p role="alert">{message(page.error, locale)}</p>}
    {page.data && <form className="panel" onSubmit={mark}>
      <p>{t.unread} · {page.data.unread_count}</p>
      {!page.data.items.length && <p>{t.empty}</p>}
      <ul className="finance-list">{page.data.items.map(row => <li key={row.id} className="list-row">
        <div><Link href={"/" + locale + "/" + row.path} className="text-link">{types[row.type]?.[locale === "de" ? 0 : 1] ?? t.title}</Link>
          <p><time dateTime={row.created_at}>{new Intl.DateTimeFormat(locale, {dateStyle:"medium", timeStyle:"short"}).format(new Date(row.created_at))}</time></p>
        </div>
        {!row.read_at && <label className="check"><input type="checkbox" checked={selected.includes(row.id)}
          onChange={e => setSelected(e.target.checked ? [...selected, row.id] : selected.filter(id => id !== row.id))}/>{t.read}</label>}
      </li>)}</ul>
      {action.feedback}
      {selected.length > 0 && <button className="button primary" disabled={action.pending}>{t.read}</button>}
      {page.data.next_cursor && <button type="button" className="button secondary" onClick={page.more}>{t.more}</button>}
    </form>}
  </section>;
}

export function NotificationPreferences({locale}:{locale:Locale}) {
  const t = labels[locale];
  const resource = useResource<Preferences>(preferences);
  return <section className="account-page"><h1>{t.settings}</h1>
    {resource.loading && <p role="status">{t.loading}</p>}
    {!!resource.error && <p role="alert">{message(resource.error, locale)}</p>}
    {resource.data && <PreferenceForm value={resource.data} locale={locale} reload={resource.reload}/>}
  </section>;
}

function PreferenceForm({value, locale, reload}:{value:Preferences; locale:Locale; reload:()=>void}) {
  const t = labels[locale];
  const action = useAction(locale);
  const [draft, setDraft] = useState(value.preferences);
  const [etag, setTag] = useState(value.etag);
  function submit(event:FormEvent) {
    event.preventDefault();
    void action.submit(async () => {
      const result = await api<Preferences>(preferences, {
        method:"PATCH", etag, key:crypto.randomUUID(), body:{preferences:draft},
      });
      setDraft(result.data.preferences);
      setTag(result.etag);
      reload();
    }, t.saved);
  }
  return <form className="panel" onSubmit={submit}>
    {draft.map(group => <fieldset className="notification-category" key={group.type_group}>
      <legend>{groups[group.type_group]?.[locale === "de" ? 0 : 1]}</legend>
      {(["in_app", "email"] as const).filter(channel => channel === "email" || !["calendar","digest"].includes(group.type_group)).map(channel =>
        <label className="check" key={channel}><input type="checkbox" checked={group[channel]}
          onChange={e => setDraft(draft.map(item => item === group ? {...item, [channel]:e.target.checked} : item))}/>
          {channel === "email" ? t.email : t.inApp}</label>)}
    </fieldset>)}
    {action.feedback}
    {etag !== value.etag && <button type="button" className="button secondary" onClick={() => {setDraft(value.preferences); setTag(value.etag);}}>{t.reload}</button>}
    <button className="button primary" disabled={action.pending}>{t.save}</button>
  </form>;
}

async function download(path:string, headers?:Record<string,string>) {
  const response = await fetch("/api/v1" + path, {headers, cache:"no-store", credentials:"same-origin"});
  if (!response.ok) throw new ApiError("CALENDAR_UNAVAILABLE", response.status);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = "treffuno.ics";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function EventNotifications({locale,eventId,calendarReady,calendarEnabled}:{locale:Locale;eventId:string;calendarReady:boolean;calendarEnabled:boolean}) {
  const t = labels[locale];
  const data = useResource<Preferences>(preferences);
  const action = useAction(locale);
  const muted = !!data.data?.muted_event_ids.includes(eventId);
  const canMail = calendarEnabled && !muted && data.data?.preferences.some(row => row.type_group === "calendar" && row.email);
  const path = "/events/" + eventId;
  return <section className="panel event-information"><h2>{t.title}</h2>
    <div className="action-row">
      {data.data && <button className="button secondary" disabled={action.pending} onClick={() => void action.submit(async () => {
        await api(preferences, {method:"PATCH", etag:data.etag, key:crypto.randomUUID(), body:{event:{event_id:eventId,muted:!muted}}});
        data.reload();
      }, t.saved)}>{muted ? t.unmute : t.mute}</button>}
      {calendarReady && <button className="button secondary" disabled={action.pending}
        onClick={() => void action.submit(() => download(path + "/calendar.ics"), "")}>{t.download}</button>}
      {calendarReady && canMail && <button className="button secondary" disabled={action.pending} onClick={() => void action.submit(
        () => api(path + "/calendar", {method:"POST", body:{}, key:crypto.randomUUID()}), t.queued)}>{t.send}</button>}
    </div>{action.feedback}
  </section>;
}

export function GuestNotifications({locale,base,receipt,accepted}:{locale:Locale;base:string;receipt:string;accepted:boolean}) {
  const t = labels[locale];
  const action = useAction(locale);
  const headers = {"X-Guest-Receipt":receipt};
  const [requested, setRequested] = useState(false);
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    void action.submit(async () => {
      await api(base + "/subscription", {method:"POST", headers, key:crypto.randomUUID(), body:{
        email:fields.get("email"), calendar:fields.has("calendar"), important_changes:fields.has("important_changes"),
        requested_by_recipient:fields.has("consent"), locale,
      }});
      setRequested(true);
    }, t.checkMail);
  }
  return <section className="panel notification-panel"><h2>{t.subscription}</h2>
    {!requested && <form onSubmit={submit}>
      <label className="field">{t.synthetic}<input name="email" type="email" autoComplete="email" required/></label>
      <label className="check"><input type="checkbox" name="calendar"/>{t.calendar}</label>
      <label className="check"><input type="checkbox" name="important_changes"/>{t.changes}</label>
      <label className="check"><input type="checkbox" name="consent" required/>{t.consent}</label>
      <button className="button primary" disabled={action.pending}>{t.subscribe}</button>
    </form>}
    {accepted && <button className="button secondary" disabled={action.pending} onClick={() => void action.submit(
      () => download(base + "/calendar.ics", headers), "")}>{t.download}</button>}
    {action.feedback}
  </section>;
}

export function MailAction({locale,token,verify}:{locale:Locale;token:string;verify:boolean}) {
  const t = labels[locale];
  const action = useAction(locale);
  const [done, setDone] = useState(false);
  const title = verify ? t.verify : t.unsubscribe;
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    void action.submit(async () => {
      await api(verify ? "/guest-notifications/verify" : "/notifications/unsubscribe",
        {method:"POST", body:verify ? {token} : {token, scope:fields.get("scope")}});
      setDone(true);
      clearToken(token);
    }, verify ? t.confirmed : t.removed);
  }
  return <section className="form-page"><h1>{title}</h1><div className="panel">
    {token && !done ? <form onSubmit={submit}>
      {!verify && <label className="field">{t.scope}<select name="scope" defaultValue="global_optional">
        {(["global_optional","global_invites","event","organizer"] as const).map(key => <option key={key} value={key}>{t[key]}</option>)}
      </select></label>}
      <button className="button primary" disabled={action.pending}>{title}</button>
    </form> : !done && <p>{t.invalid}</p>}
    {action.feedback}
  </div></section>;
}
