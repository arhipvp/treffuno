"use client";

import { useState } from "react";
import { api, ApiError, type Account } from "@/lib/api";
import type { components } from "@/lib/api-schema";
import type { Locale } from "@/lib/i18n";
import { clearMeasurement } from "@/lib/measurement";
import { useResource } from "@/lib/use-resource";

export function MeasurementPreference({account,locale}: {account:Account;locale:Locale}) {
  const [value,setValue] = useState(account.analytics_consent);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const de = locale === "de";
  if (!value.available && !value.enabled) return null;
  async function change() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const {data} = await api<typeof value>("/me/analytics-consent", {method:"PUT", key:crypto.randomUUID(), body:{
        enabled:!value.enabled,consent_version:value.consent_version,
      }});
      clearMeasurement(account.id);
      setValue(data);
    } catch (cause) {
      setError(cause instanceof ApiError && cause.code === "MEASUREMENT_ERASURE_PENDING"
        ? (de ? "Die bisherige Nutzungshistorie wird noch gelöscht." : "Your previous usage history is still being erased.")
        : (de ? "Die Einstellung konnte nicht gespeichert werden." : "The preference could not be saved."));
    } finally {
      setBusy(false);
    }
  }
  return <section className="panel"><h2>{de ? "Freiwillige Nutzungsanalyse" : "Optional usage analytics"}</h2>
    <p>{de ? "Mit deiner Zustimmung messen wir, wie oft die Veranstaltungsplanung geöffnet, begonnen und abgeschlossen wird. Du kannst die Zustimmung jederzeit widerrufen." : "With your consent, we count when event planning is opened, started and completed. You can withdraw consent at any time."}</p>
    <p role="status">{value.enabled ? (de ? "Zugestimmt" : "Opted in") : (de ? "Ausgeschaltet" : "Off")}</p>
    <button className="button secondary" type="button" disabled={busy} onClick={()=>void change()}>{value.enabled ? (de ? "Zustimmung widerrufen" : "Withdraw consent") : (de ? "Nutzungsanalyse erlauben" : "Allow usage analytics")}</button>
    {error && <p role="alert" className="notice error">{error}</p>}
  </section>;
}

export function MeasurementUsage({locale}: {locale:Locale}) {
  const {data,error,loading} = useResource<components["schemas"]["Usage"]>("/staff/usage");
  const de = locale === "de";
  const labels = de ? ["Ausstehend","Zugestellt","Abgelaufen","Fehlgeschlagen","Offene Löschungen"] : ["Pending","Delivered","Expired","Failed","Pending erasures"];
  return <section className="panel"><h2>{de ? "Nutzungsanalyse" : "Usage analytics"}</h2>
    {loading && <p role="status">{de ? "Wird geladen …" : "Loading…"}</p>}
    {!!error && <p role="alert">{de ? "Status unbekannt" : "Status unknown"}</p>}
    {data && <>
      <p role="status">{data.status === "unknown" ? (de ? "Status unbekannt" : "Status unknown") : data.status === "stale" ? (de ? "Status veraltet" : "Status stale") : (de ? "Zustellung bestätigt" : "Delivery confirmed")}</p>
      {data.last_success_at && <p>{de ? "Letzter Erfolg" : "Last success"} <time dateTime={data.last_success_at}>{new Date(data.last_success_at).toLocaleString(locale)}</time></p>}
      <dl>{[data.pending,data.delivered,data.expired,data.failed,data.erasures_pending].map((count,index)=>
        <div key={index}><dt>{labels[index]}</dt><dd>{count}</dd></div>)}</dl>
    </>}
  </section>;
}
