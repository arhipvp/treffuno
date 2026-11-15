import { useEffect } from "react";
import { api, type Account } from "./api";
import type { Locale } from "./i18n";

const scenario = "private_event_preparation";
type Flow = {flow_id: string; open_operation_id: string};
type Run = {opened: Promise<Flow | null>; seenAt: number; used: boolean};
type Ack = {flow: string; operation: string; key: string};

const runs = new Map<string, Run>();
const acknowledgments = new Map<string, Ack>();

export function clearMeasurement(account: string) {
  runs.delete(account);
  for (const key of acknowledgments.keys()) if (key.startsWith(account + ":")) acknowledgments.delete(key);
}

function open(account: string, locale: Locale, page: "events" | "event_create") {
  let run = runs.get(account);
  if (!run || run.used || Date.now() - run.seenAt >= 30 * 60 * 1000) {
    const opened = api<Flow>("/measurement/flows", {method:"POST", key:crypto.randomUUID(), body:{scenario_id:scenario,page,locale}})
      .then(result => result.data).catch(() => null);
    run = {opened, seenAt:Date.now(), used:false};
    runs.set(account, run);
  }
  run.seenAt = Date.now();
  return run;
}

function whenVisible(action: () => void, repeat = false) {
  function run() {
    if (document.visibilityState !== "visible") return;
    if (!repeat) document.removeEventListener("visibilitychange", run);
    action();
  }
  document.addEventListener("visibilitychange", run);
  run();
  return () => document.removeEventListener("visibilitychange", run);
}

function enabled(account: Account) {
  return account.email_verified && account.analytics_consent.available && account.analytics_consent.enabled;
}

export function useMeasurementOpening(account: Account, locale: Locale, page: "events" | "event_create", ready: boolean) {
  const active = enabled(account), id = account.id;
  useEffect(() => {
    if (!ready || !active) return;
    return whenVisible(() => { open(id, locale, page); }, true);
  }, [id, locale, page, ready, active]);
}

export async function flowForCreation(account: Account | undefined) {
  if (!account || !enabled(account)) return null;
  const run = runs.get(account.id);
  if (!run) return null;
  let timeout: ReturnType<typeof setTimeout> | undefined;
  try {
    const flow = await Promise.race([run.opened, new Promise<null>(resolve => { timeout = setTimeout(()=>resolve(null), 200); })]);
    return flow?.flow_id ?? null;
  } finally {
    clearTimeout(timeout);
  }
}

export function recordCreated(account: Account | undefined, event: string, flow: string | null, operation: string) {
  if (!account || !flow || !operation) return;
  const run = runs.get(account.id);
  if (run) run.used = true;
  acknowledgments.set(account.id + ":" + event, {flow,operation,key:crypto.randomUUID()});
}

export function useMeasurementResult(account: Account | undefined, event: string, visibleOverview: boolean) {
  const active = !!account && enabled(account), identity = account?.id;
  useEffect(() => {
    if (!identity || !active || !visibleOverview) return;
    const id = identity + ":" + event;
    const awaiting = acknowledgments.get(id);
    if (!awaiting) return;
    return whenVisible(() => {
      void api("/measurement/ack", {method:"POST", key:awaiting.key, body:{
        scenario_id:scenario, phase:"result_success", flow_id:awaiting.flow, operation_id:awaiting.operation,
      }}).then(() => acknowledgments.delete(id)).catch(() => {});
    });
  }, [identity,event,active,visibleOverview]);
}
