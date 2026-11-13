"use client";

import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, ApiError } from "@/lib/api";
import type { components } from "@/lib/api-schema";
import type { Locale } from "@/lib/i18n";
import { financeCopy, type FinanceCopy } from "@/lib/finance-copy";

type S = components["schemas"];
export type Person = S["FinancePersonDTO"];
type Expense = S["ExpenseDTO"];
export type Mutation = {
  title: string;
  path: string;
  method?: string;
  etag?: string;
  fields?: ReactNode;
  body: (data: FormData) => unknown;
  current?: () => Promise<{etag: string; summary: string}>;
};

const input = (data: FormData, name: string) => String(data.get(name) ?? "").trim();
export { input };

export function cents(value: string, locale: Locale, allowZero = false) {
  const normalized = locale === "de" ? value.replace(",", ".") : value;
  if (!/^\d{1,7}(\.\d{1,2})?$/.test(normalized) || (locale === "de" && value.includes("."))) {
    throw new ApiError("AMOUNT_INVALID", 422);
  }
  const [whole, fraction = ""] = normalized.split(".");
  const result = Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
  if (result > 100_000_000 || (result === 0 && !allowZero)) throw new ApiError("AMOUNT_INVALID", 422);
  return result;
}

export function money(value: number, locale: Locale) {
  return new Intl.NumberFormat(locale, { style: "currency", currency: "EUR" }).format(value / 100);
}

export function financeDate(value: string, locale: Locale) {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(
    new Date(value + "T00:00:00Z"),
  );
}

export function moneyInput(value: number | null | undefined, locale: Locale) {
  if (value == null) return "";
  const fraction = String(value % 100).padStart(2, "0");
  return String(Math.floor(value / 100)) + (locale === "de" ? "," : ".") + fraction;
}

export function personName(person: Person, t: FinanceCopy) {
  return (person.is_self ? t.you : person.name || t.anonymous) + (person.former ? " · " + t.former : "");
}

export function financeError(error: unknown, t: FinanceCopy) {
  if (!(error instanceof ApiError)) return t.generic;
  if ([401, 403, 404, 410].includes(error.status)) return t.denied;
  return ({
    REVISION_CHANGED: t.conflict, IDEMPOTENCY_CONFLICT: t.conflict, AMOUNT_INVALID: t.amountError,
    SPLIT_TOTAL_MISMATCH: t.mismatch, OVERPAYMENT_CONFIRMATION_REQUIRED: t.paymentLimit,
    FINANCIAL_MEMBER_UNAVAILABLE: t.unavailablePerson, SHARE_REQUIRED: t.noPeople,
  } as Record<string, string>)[error.code] ?? t.generic;
}

export function FinanceDialog({ mutation, locale, close, saved, refresh }: {
  mutation: Mutation; locale: Locale; close: () => void; saved: () => void; refresh: () => void;
}) {
  const t = financeCopy(locale);
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const errorNotice = useRef<HTMLParagraphElement>(null);
  const request = useRef<{key: string; signature: string} | null>(null);
  const mounted = useRef(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [latest, setLatest] = useState<{etag: string; summary: string} | null>(null);

  useEffect(() => {
    mounted.current = true;
    const trigger = document.activeElement;
    const element = dialog.current;
    element?.showModal();
    return () => {
      mounted.current = false;
      element?.close();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus();
    };
  }, []);
  useEffect(() => { if (error) errorNotice.current?.focus(); }, [error]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const body = mutation.body(data);
      const etag = latest?.etag ?? mutation.etag;
      const signature = JSON.stringify([body, etag]);
      if (!request.current || request.current.signature !== signature) {
        request.current = { key: crypto.randomUUID(), signature };
      }
      await api(mutation.path, { method: mutation.method ?? "POST", body, etag, key: request.current.key });
      if (mounted.current) { saved(); close(); }
    } catch (failure) {
      if (mounted.current) {
        if (failure instanceof ApiError && [401, 403, 404, 410].includes(failure.status)) { refresh(); close(); }
        else setError(failure);
      }
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  async function review() {
    if (!mutation.current) return;
    setBusy(true);
    try {
      const value = await mutation.current();
      if (mounted.current) setLatest(value);
    } catch (failure) {
      if (mounted.current) setError(failure);
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  return <dialog ref={dialog} className="confirm-dialog finance-dialog" aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); if (!busy) close(); }}>
    <form onSubmit={event => void submit(event)}>
      <h2 id={titleId}>{mutation.title}</h2>
      {mutation.fields}
      {Boolean(error) && <p ref={errorNotice} tabIndex={-1} role="alert" className="notice error">{financeError(error, t)}</p>}
      {error instanceof ApiError && error.code === "REVISION_CHANGED" && mutation.current && !latest &&
        <button type="button" className="button secondary" disabled={busy} onClick={() => void review()}>{t.reload}</button>}
      {latest && <p className="notice warning" role="status">{t.latest} · {latest.summary}</p>}
      <div className="action-row">
        <button type="submit" className="button primary" disabled={busy}>{t.save}</button>
        <button type="button" className="button secondary" disabled={busy} onClick={close}>{t.close}</button>
      </div>
    </form>
  </dialog>;
}

export function Field({ name, label, value, type = "text", required = false, maxLength, decimal }: {
  name: string; label: string; value?: string | number; type?: string; required?: boolean; maxLength?: number; decimal?: boolean;
}) {
  return <label className="field">{label}<input name={name} type={type} defaultValue={value} required={required}
    maxLength={maxLength} inputMode={decimal ? "decimal" : undefined}/></label>;
}

export function PersonField({ name, label, people, t, value }: {
  name: string; label: string; people: Person[]; t: FinanceCopy; value?: string;
}) {
  return <label className="field">{label}
    <select name={name} aria-label={label} required defaultValue={value ?? ""}>
      <option value="" disabled>{label}</option>
      {people.map(person => <option key={person.member_id} value={person.member_id}>{personName(person, t)}</option>)}
    </select>
  </label>;
}

export function ExpenseFields({ locale, people, payers, expense, self }: {
  locale: Locale; people: Person[]; payers: Person[]; expense?: Expense; self: string;
}) {
  const t = financeCopy(locale);
  const [method, setMethod] = useState(expense?.method ?? "equal");
  const [selected, setSelected] = useState(() => new Set(expense ? expense.shares.map(share => share.member_id) : [self]));
  return <>
    <Field name="amount" label={t.actual} value={moneyInput(expense?.amount_cents, locale)} decimal required/>
    <Field name="occurred_on" label={t.date} type="date" value={expense?.occurred_on ?? new Date().toLocaleDateString("sv-SE")} required/>
    <PersonField name="payer_member_id" label={t.payer} people={payers} value={expense?.payer_member_id ?? self} t={t}/>
    <label className="field">{t.split}<select name="method" aria-label={t.split} value={method} onChange={event => setMethod(event.target.value as Expense["method"])}>
      {(["equal", "exact", "weights", "percent"] as const).map(value => <option key={value} value={value}>{t[value]}</option>)}
    </select></label>
    <fieldset className="finance-split"><legend>{t.sharePeople}</legend>
      {people.map(person => {
        const id = person.member_id;
        const share = expense?.shares.find(row => row.member_id === id);
        const name = personName(person, t);
        return <div key={id} className="finance-split-row">
          <label className="check"><input type="checkbox" name="member" value={id} checked={selected.has(id)}
            onChange={event => { const next = new Set(selected); if (event.target.checked) next.add(id); else next.delete(id); setSelected(next); }}/>
            {name}
          </label>
          {selected.has(id) && method === "exact" && <Field name={id} label={t.amount + " · " + name}
            value={moneyInput(share?.amount_cents, locale)} required decimal/>}
          {selected.has(id) && method === "weights" && <Field name={id} label={t.weight + " · " + name}
            value={share?.input_weight ?? 1} type="number" required/>}
          {selected.has(id) && method === "percent" && <Field name={id} label={t.percentValue + " · " + name}
            value={moneyInput(share?.basis_points, locale)} required decimal/>}
        </div>;
      })}
    </fieldset>
  </>;
}

export function expenseBody(data: FormData, locale: Locale) {
  const method = input(data, "method") as S["SplitRequest"]["method"];
  const members = data.getAll("member").map(String);
  if (members.length === 0) throw new ApiError("SHARE_REQUIRED", 422);
  const shares = members.map(member_id => {
    const raw = input(data, member_id);
    if (method === "exact") return { member_id, amount_cents: cents(raw, locale, true) };
    if (method === "weights") return { member_id, weight: Number(raw) };
    if (method === "percent") return { member_id, basis_points: cents(raw, locale, true) };
    return { member_id };
  });
  return {
    payer_member_id: input(data, "payer_member_id"),
    occurred_on: input(data, "occurred_on"),
    amount_cents: cents(input(data, "amount"), locale),
    split: { method, shares },
  };
}
