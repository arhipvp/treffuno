"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { components } from "@/lib/api-schema";
import { financeCopy, type FinanceCopy } from "@/lib/finance-copy";
import type { Locale } from "@/lib/i18n";
import { useResource } from "@/lib/use-resource";
import { ParentComments } from "./Discussions";
import { Files, ParentFiles } from "./Materials";
import {
  cents, expenseBody, ExpenseFields, Field, financeDate, FinanceDialog, financeError, input, money, moneyInput,
  type Mutation, type Person, PersonField, personName,
} from "./FinanceForm";

type S = components["schemas"];
type Event = S["EventDTO"];
type Cost = S["CostDTO"];
type Group = S["GroupDTO"];
type Transfer = S["TransferDTO"];
type Balance = S["BalancesDTO"];
type Expense = S["ExpenseDTO"];
type Share = S["ShareDTO"];
type Member = S["MemberDTO"];
type Page<T> = { items: T[]; next_cursor: string | null };

function label(value: string, t: FinanceCopy) {
  return t[value as keyof FinanceCopy] ?? value;
}

function RowButton({ name, run, disabled }: {name: string; run: () => void; disabled?: boolean}) {
  return <button type="button" className="button secondary" onClick={run} disabled={disabled}>{name}</button>;
}

function Problem({ error, t, loading }: {error: unknown; t: FinanceCopy; loading?: boolean}) {
  if (error) return <p role="alert" className="notice error">{financeError(error, t)}</p>;
  if (loading) return <p role="status">{t.loading}</p>;
  return null;
}

function More({ cursor, load, t }: {cursor?: string | null; load: () => void; t: FinanceCopy}) {
  return cursor ? <RowButton name={t.more} run={load}/> : null;
}

function mergePeople(...sets: Person[][]) {
  return [...new Map(sets.flat().map(person => [person.member_id, person])).values()];
}

function fromExpense(expense?: Expense | null) {
  return expense ? [expense.payer, ...expense.shares.map(share => share.member)] : [];
}

function usePeople(event?: Event) {
  const path = event?.allowed_actions.includes("members.view") ? "/events/" + event.id + "/members" : null;
  const members = useResource<Page<Member>>(path);
  const self = event?.my_membership.id;
  const people: Person[] = self ? [{member_id: self, is_self: true, name: "", former: false}] : [];
  if (path) {
    for (const row of members.data?.items ?? []) {
      if (row.account_id && row.state === "accepted" && row.id !== self) {
        people.push({ member_id: row.id, is_self: false, name: row.display_name ?? "", former: false });
      }
    }
  }
  return {people, next: members.data?.next_cursor, more: members.more};
}

function useMutations(reload: () => void, error: unknown) {
  const [mutation, set] = useState<Mutation | null>(null);
  const [saved, markSaved] = useState(false);
  const denied = error instanceof ApiError && [401, 403, 404, 410].includes(error.status);
  useEffect(() => {
    if (denied) {
      const timer = setTimeout(() => { set(null); markSaved(false); }, 0);
      return () => clearTimeout(timer);
    }
  }, [denied]);
  return {
    mutation: denied ? null : mutation,
    set: (value: Mutation | null) => { set(value); if (value) markSaved(false); },
    saved: saved && !denied,
    refresh: reload,
    success: () => { reload(); markSaved(true); },
  };
}

function groupMutation(path: string, t: FinanceCopy, group?: Group, remove = false): Mutation {
  return {
    title: remove ? t.delete + " · " + group?.title : group ? t.edit + " · " + group.title : t.create_group,
    path: path + (group ? "/" + group.id : ""), method: remove ? "DELETE" : group ? "PATCH" : "POST",
    etag: group?.etag, fields: remove ? <p>{t.ungrouped}</p> : <>
      <Field name="title" label={t.title} value={group?.title} maxLength={80} required/>
      <Field name="sort_key" label={t.sort} value={group?.sort_key ?? 0} type="number" required/>
    </>,
    body: data => remove ? {} : {title: input(data, "title"), sort_key: Number(input(data, "sort_key"))},
  };
}

function ItemFields({ item, groups, tasks, locale }: {
  item?: Cost; groups: Group[]; tasks: S["TaskDTO"][]; locale: Locale;
}) {
  const t = financeCopy(locale);
  const paid = item?.state === "paid";
  return <>
    {!paid && <Field name="title" label={t.title} value={item?.title} required maxLength={160}/>}
    <label className="field">{t.group}<select name="group_id" aria-label={t.group} defaultValue={item?.group_id ?? ""}>
      <option value="">{t.ungrouped}</option>
      {groups.map(group => <option key={group.id} value={group.id}>{group.title}</option>)}
    </select></label>
    <label className="field">{t.note}<textarea name="note" defaultValue={item?.note ?? ""} maxLength={2000}/></label>
    {!paid && <Field name="estimate" label={t.estimate} value={moneyInput(item?.estimated_amount_cents, locale)} decimal/>}
    {!paid && tasks.length > 0 && <label className="field">{t.task}
      <select name="task_id" aria-label={t.task} defaultValue={item?.task_id ?? ""}>
        <option value="">—</option>{tasks.map(task => <option key={task.id} value={task.id}>{task.title}</option>)}
      </select>
    </label>}
  </>;
}

function metadata(data: FormData, locale: Locale, paid = false) {
  const base = {group_id: input(data, "group_id") || null, note: input(data, "note")};
  if (paid) return base;
  const estimate = input(data, "estimate");
  return {
    ...base, title: input(data, "title"),
    ...(data.has("task_id") ? {task_id: input(data, "task_id") || null} : {}),
    estimated_amount_cents: estimate ? cents(estimate, locale, true) : null,
  };
}

function CostRows({ rows, href, locale }: {rows: Cost[]; href: (id: string) => string; locale: Locale}) {
  const t = financeCopy(locale);
  return <>{rows.length === 0 && <p>{t.empty}</p>}
    {rows.map(item => <article className="list-row" key={item.id}>
      <div><h3><Link href={href(item.id)}>{item.title || t.history}</Link></h3>
        <p>{label(item.state, t)}{item.estimated_amount_cents != null && " · " + t.estimate + " " + money(item.estimated_amount_cents, locale)}</p>
      </div>
      {item.expense && <strong>{money(item.expense.amount_cents, locale)}</strong>}
    </article>)}
  </>;
}

function Costs({ event, locale }: {event: Event; locale: Locale}) {
  const t = financeCopy(locale);
  const root = "/events/" + event.id;
  const href = "/" + locale + root + "/costs/";
  const costs = useResource<S["CostList"]>(root + "/costs");
  const groups = useResource<S["GroupList"]>(root + "/expense-groups");
  const tasks = useResource<Page<S["TaskDTO"]>>(event.modules.tasks ? root + "/tasks" : null);
  const participants = usePeople(event);
  const ops = useMutations(() => { costs.reload(); groups.reload(); }, costs.error);
  const available = (groups.data?.items ?? []).slice().sort((a, b) => a.sort_key - b.sort_key || a.title.localeCompare(b.title, locale));
  const rows = costs.data?.items ?? [];
  const self = event.my_membership.id;
  const payers = event.allowed_actions.includes("finances.record_for_other") ? participants.people : participants.people.filter(row => row.is_self);

  function create(paid: boolean) {
    ops.set({
      title: paid ? t.create_paid : t.create_plan, path: root + "/costs",
      fields: <>
        <ItemFields groups={available} tasks={tasks.data?.items ?? []} locale={locale}/>
        {paid && <ExpenseFields locale={locale} people={participants.people} payers={payers} self={self}/>}
      </>,
      body: data => ({...metadata(data, locale), ...(paid ? {expense: expenseBody(data, locale)} : {})}),
    });
  }

  return <section aria-label={t.costs}>
    <h2>{t.costs}</h2>
    <Problem error={costs.error} loading={costs.loading} t={t}/>
    {costs.data && <>
      <div className="action-row">
        {costs.data.allowed_actions.includes("create_plan") && <RowButton name={t.create_plan} run={() => create(false)}/>}
        {costs.data.allowed_actions.includes("create_paid") && <RowButton name={t.create_paid} run={() => create(true)}/>}
        {groups.data?.allowed_actions.includes("create") && <RowButton name={t.create_group} run={() => ops.set(groupMutation(root + "/expense-groups", t))}/>}
        <More cursor={participants.next} load={participants.more} t={t}/>
      </div>
      {ops.saved && <p role="status" className="notice success">{t.saved}</p>}
      <div className="panel list-panel">
        {available.map(group => <section className="finance-group" key={group.id}>
          <div className="action-row"><h3>{group.title}</h3>
            {group.allowed_actions.map(action => <RowButton key={action} name={label(action, t)}
              run={() => ops.set(groupMutation(root + "/expense-groups", t, group, action === "delete"))}/>)}
          </div>
          <CostRows rows={rows.filter(item => item.group_id === group.id)} href={id => href + id} locale={locale}/>
        </section>)}
        <section className="finance-group"><h3>{t.ungrouped}</h3>
          <CostRows rows={rows.filter(item => !available.some(group => group.id === item.group_id))} href={id => href + id} locale={locale}/>
        </section>
      </div>
      <div className="action-row"><More cursor={costs.data.next_cursor} load={costs.more} t={t}/><More cursor={groups.data?.next_cursor} load={groups.more} t={t}/></div>
    </>}
    {ops.mutation && <FinanceDialog mutation={ops.mutation} locale={locale} close={() => ops.set(null)} saved={ops.success} refresh={ops.refresh}/>}
  </section>;
}

function ExpenseCard({ expense, locale, confirm, shareAction }: {
  expense: Expense; locale: Locale; confirm?: () => void; shareAction?: (share: Share, action: string) => void;
}) {
  const t = financeCopy(locale);
  return <div className="finance-expense">
    <p><strong>{money(expense.amount_cents, locale)}</strong> · {personName(expense.payer, t)} · {financeDate(expense.occurred_on, locale)}</p>
    <p>{label(expense.method, t)} · {expense.is_void ? t.voided : expense.superseded ? t.superseded : label(expense.payer_state, t)}</p>
    {expense.reason && <p>{expense.reason}</p>}
    {confirm && expense.allowed_actions.includes("confirm_payer") && <RowButton name={t.confirm_payer} run={confirm}/>}
    {expense.shares.length > 0 && <ul className="finance-list" aria-label={t.shares}>
      {expense.shares.map(share => <li key={share.id}>
        <div>{personName(share.member, t)} · {money(share.amount_cents, locale)} · {label(share.state, t)}</div>
        {share.reason && <p>{share.reason}</p>}
        {shareAction && <div className="action-row">{share.allowed_actions.map(action =>
          <RowButton key={action} name={label(action, t)} run={() => shareAction(share, action)}/>)}</div>}
      </li>)}
    </ul>}
  </div>;
}

function CostDetail({ eventId, costId, event, locale }: {eventId: string; costId: string; event?: Event; locale: Locale}) {
  const t = financeCopy(locale);
  const root = "/events/" + eventId;
  const path = root + "/costs/" + costId;
  const suffix = event ? "" : "?scope=own";
  const resource = useResource<Cost>(path + suffix);
  const revisions = useResource<S["RevisionList"]>(path + "/revisions" + suffix);
  const groups = useResource<S["GroupList"]>(event ? root + "/expense-groups" : null);
  const tasks = useResource<Page<S["TaskDTO"]>>(event?.modules.tasks ? root + "/tasks" : null);
  const participants = usePeople(event);
  const ops = useMutations(() => { resource.reload(); revisions.reload(); }, resource.error);
  const item = resource.data;
  const expense = item?.expense;
  const people = mergePeople(participants.people, fromExpense(expense));
  const self = event?.my_membership.id ?? "";
  const payers = event?.allowed_actions.includes("finances.record_for_other") ? people : people.filter(row => row.is_self);

  function mutate(action: string, share?: Share) {
    if (!item) return;
    let spec: Mutation = {title: label(action, t), path, etag: item.etag, body: () => ({})};
    const reason = <Field name="reason" label={t.reason} required maxLength={500}/>;
    if (action === "edit") {
      spec = {...spec, method: "PATCH", body: data => metadata(data, locale, item.state === "paid"),
        fields: <ItemFields item={item} groups={groups.data?.items ?? []} tasks={tasks.data?.items ?? []} locale={locale}/>,
        current: async () => {
          const {data, etag} = await api<Cost>(path);
          return {etag, summary: data.title + (data.note ? " · " + data.note : "")};
        },
      };
    } else if (action === "delete") {
      spec.method = "DELETE";
    } else if (action === "pay" || action === "revise") {
      const revise = action === "revise";
      spec = {...spec, path: path + (revise ? "/revisions" : "/pay"),
        fields: <>
          {revise && <Field name="title" label={t.title} value={item.title} required maxLength={160}/>}
          <ExpenseFields locale={locale} people={people} payers={payers} expense={revise ? expense ?? undefined : undefined} self={self}/>
          {revise && reason}
        </>,
        body: data => ({...expenseBody(data, locale), ...(revise ? {title: input(data, "title"), reason: input(data, "reason")} : {})}),
      };
    } else if (action === "void") {
      spec = {...spec, path: path + "/void", fields: reason, body: data => ({reason: input(data, "reason")})};
    } else if (action === "confirm_payer" && expense) {
      spec = {...spec, path: path + "/payer-confirm", etag: expense.etag,
        fields: <ExpenseCard expense={expense} locale={locale}/>,
        body: () => ({expense_revision_id: expense.id, amount_cents: expense.amount_cents}),
      };
    } else if (share && expense) {
      spec = {...spec, path: path + "/shares/" + share.id + "/respond", etag: share.etag,
        fields: <><p>{money(share.amount_cents, locale)}</p>{action === "dispute" && reason}</>,
        body: data => ({expense_revision_id: expense.id, amount_cents: share.amount_cents, decision: action,
          ...(action === "dispute" ? {reason: input(data, "reason")} : {})}),
      };
    }
    ops.set(spec);
  }

  const back = event ? "/" + locale + root + "/costs" : "/" + locale + "/account/finances/" + eventId;
  return <section aria-label={t.costs} className="finance-stack">
    <Link href={back} className="text-link">{event ? t.costs : t.statements}</Link>
    <Problem error={resource.error} loading={resource.loading} t={t}/>
    {item && <>
      <article className="panel"><h2>{item.title || t.history}</h2>
        <p>{label(item.state, t)}</p>
        {item.note && <p>{item.note}</p>}
        {event ? <ParentFiles event={event} locale={locale} kind="cost_item" parentId={costId}
          endpoint={path} etag={item.etag} rows={item.attachments}
          editable={item.allowed_actions.includes("edit")} reload={resource.reload}/>
          : <Files rows={item.attachments} locale={locale}/>}
        {item.estimated_amount_cents != null && <p>{t.estimate} · {money(item.estimated_amount_cents, locale)}</p>}
        {item.task_id && <p><Link href={back.replace(/\/costs$/, "") + "/preparation/tasks/" + item.task_id}>{t.task}</Link></p>}
        {expense && <ExpenseCard expense={expense} locale={locale} confirm={() => mutate("confirm_payer")} shareAction={(share, action) => mutate(action, share)}/>}
        {event && <div className="action-row">
          {item.allowed_actions.map(action => <RowButton key={action} name={label(action, t)} run={() => mutate(action)}/>)}
          <More cursor={participants.next} load={participants.more} t={t}/>
        </div>}
      </article>
      {ops.saved && <p role="status" className="notice success">{t.saved}</p>}
      {revisions.data && revisions.data.items.length > 0 && <section className="panel">
        <h3>{t.history}</h3>
        {revisions.data.items.slice().sort((a,b) => b.number - a.number).map(value => <details key={value.id}>
          <summary>#{value.number} · {value.title} · {money(value.amount_cents, locale)}</summary>
          <ExpenseCard expense={value} locale={locale}/>
        </details>)}
        <More cursor={revisions.data.next_cursor} load={revisions.more} t={t}/>
      </section>}
      {event && event.modules.discussions && <ParentComments event={event} locale={locale} parentId={costId} parentType="cost_item"/>}
    </>}
    {ops.mutation && <FinanceDialog mutation={ops.mutation} locale={locale} close={() => ops.set(null)} saved={ops.success} refresh={ops.refresh}/>}
  </section>;
}

function BalancePanel({ value, locale }: {value: Balance; locale: Locale}) {
  const t = financeCopy(locale);
  return <section className="panel">
    <h2>{t.balances}</h2>
    <p>{t.noPayment}</p>
    {value.incomplete && <p className="notice warning" role="status">{t.incomplete}</p>}
    <ul className="finance-list">{value.balances.map(row => <li key={row.member_id}>
      <strong>{personName(row.member, t)}</strong> · {row.balance_cents === 0 ? t.settled :
        (row.balance_cents > 0 ? t.creditors : t.debtors) + " " + money(Math.abs(row.balance_cents), locale)}
      {row.pending_share_cents > 0 && <p>{t.pending} · {money(row.pending_share_cents, locale)}</p>}
      {row.disputed_share_cents > 0 && <p>{t.disputed} · {money(row.disputed_share_cents, locale)}</p>}
    </li>)}</ul>
    {value.recommendations.length > 0 && <><h3>{t.recommendations}</h3><ul className="finance-list">
      {value.recommendations.map(row => <li key={row.sender_member_id + row.receiver_member_id}>
        {personName(row.sender, t)} → {personName(row.receiver, t)} · <strong>{money(row.amount_cents, locale)}</strong>
      </li>)}
    </ul></>}
  </section>;
}

function TransferRows({ rows, href, locale }: {rows: Transfer[]; href: (id: string) => string; locale: Locale}) {
  const t = financeCopy(locale);
  return <div className="list-panel">
    {rows.length === 0 && <p>{t.empty}</p>}
    {rows.map(row => <article className="list-row" key={row.id}><div>
      <h3><Link href={href(row.id)}>{personName(row.sender, t)} → {personName(row.receiver, t)}</Link></h3>
      <p>{label(row.state, t)} · {financeDate(row.occurred_on, locale)}</p>
      {row.has_pending_duplicate && <p className="notice warning">{t.duplicate}</p>}
    </div><strong>{money(row.amount_cents, locale)}</strong></article>)}
  </div>;
}

function transferCreate(path: string, people: Person[], locale: Locale, draft: boolean): Mutation {
  const t = financeCopy(locale);
  return {
    title: draft ? t.draft_transfer : t.record_transfer, path,
    fields: <>
      <p>{t.external}</p>
      {draft && <PersonField label={t.sender} name="sender_member_id" t={t} people={people.filter(person => !person.is_self)}/>}
      <PersonField label={t.receiver} name="receiver_member_id" t={t} people={draft ? people : people.filter(person => !person.is_self)}/>
      <Field name="amount" label={t.amount} required decimal/>
      <Field name="occurred_on" label={t.date} type="date" value={new Date().toLocaleDateString("sv-SE")} required/>
      <Field name="note" label={t.note} maxLength={500}/>
      {!draft && <label className="check"><input type="checkbox" name="overpayment"/>{t.overpayment}</label>}
    </>,
    body: data => ({
      receiver_member_id: input(data, "receiver_member_id"),
      ...(draft ? {sender_member_id: input(data, "sender_member_id")} : {}),
      amount_cents: cents(input(data, "amount"), locale),
      occurred_on: input(data, "occurred_on"), note: input(data, "note"),
      confirm_overpayment: data.has("overpayment"),
    }),
  };
}

function Transfers({ event, locale }: {event: Event; locale: Locale}) {
  const t = financeCopy(locale);
  const root = "/events/" + event.id;
  const transfers = useResource<S["TransferList"]>(root + "/transfers");
  const balances = useResource<Balance>(root + "/balances");
  const participants = usePeople(event);
  const ops = useMutations(() => { transfers.reload(); balances.reload(); }, transfers.error || balances.error);
  const people = mergePeople(
    participants.people,
    (balances.data?.balances ?? []).map(row => row.member),
    (balances.data?.recommendations ?? []).flatMap(row => [row.sender, row.receiver]),
    (transfers.data?.items ?? []).flatMap(row => [row.sender, row.receiver]),
  );
  return <div className="finance-stack">
    <Problem error={balances.error} loading={balances.loading} t={t}/>
    {balances.data && <BalancePanel value={balances.data} locale={locale}/>}
    <section className="panel"><h2>{t.transfers}</h2><p>{t.external}</p>
      <Problem error={transfers.error} loading={transfers.loading} t={t}/>
      {transfers.data && <>
        <div className="action-row">
          {transfers.data.allowed_actions.map(action => <RowButton key={action} name={label(action, t)}
            disabled={!people.some(person => !person.is_self)}
            run={() => ops.set(transferCreate(root + "/transfers", people, locale, action === "draft_transfer"))}/>)}
          <More cursor={participants.next} load={participants.more} t={t}/>
        </div>
        {ops.saved && <p role="status" className="notice success">{t.saved}</p>}
        <TransferRows rows={transfers.data.items} href={id => "/" + locale + root + "/transfers/" + id} locale={locale}/>
        <More cursor={transfers.data.next_cursor} load={transfers.more} t={t}/>
      </>}
      {ops.mutation && <FinanceDialog mutation={ops.mutation} locale={locale} close={() => ops.set(null)} saved={ops.success} refresh={ops.refresh}/>}
    </section>
  </div>;
}

function TransferDetail({ eventId, transferId, locale, personal = false }: {
  eventId: string; transferId: string; locale: Locale; personal?: boolean;
}) {
  const t = financeCopy(locale);
  const path = "/events/" + eventId + "/transfers/" + transferId;
  const transfer = useResource<Transfer>(path + (personal ? "?scope=own" : ""));
  const ops = useMutations(transfer.reload, transfer.error);
  const item = transfer.data;

  function mutate(action: string) {
    if (!item) return;
    const spec: Mutation = {title: label(action, t), path: path + "/" + action, etag: item.etag, body: () => ({})};
    if (action === "submit") {
      spec.fields = <label className="check"><input type="checkbox" name="overpayment"/>{t.overpayment}</label>;
      spec.body = data => ({confirm_overpayment: data.has("overpayment")});
    }
    if (action === "confirm" || action === "reject" || action.endsWith("correction")) {
      const requesting = action === "request_correction";
      const responding = action === "respond_correction";
      spec.path = path + (requesting ? "/correction" : responding ? "/correction/respond" : "/respond");
      spec.fields = <>
        {responding && <label className="field">{t.respond_correction}<select name="decision">
          <option value="confirm">{t.confirm}</option><option value="reject">{t.reject}</option>
        </select></label>}
        <Field name="reason" label={t.reason} required={requesting} maxLength={500}/>
      </>;
      spec.body = data => ({
        reason: input(data, "reason"),
        ...(!requesting ? {decision: responding ? input(data, "decision") : action} : {}),
      });
    }
    ops.set(spec);
  }

  const back = "/" + locale + (personal ? "/account/finances/" + eventId : "/events/" + eventId + "/balances");
  return <section className="finance-stack">
    <Link href={back} className="text-link">{personal ? t.statements : t.balances}</Link>
    <Problem error={transfer.error} loading={transfer.loading} t={t}/>
    {item && <article className="panel">
      <h2>{personName(item.sender, t)} → {personName(item.receiver, t)}</h2>
      <p>{money(item.amount_cents, locale)} · {financeDate(item.occurred_on, locale)} · {label(item.state, t)}</p>
      {item.note && <p>{item.note}</p>}
      {item.response_reason && <p>{item.response_reason}</p>}
      {item.has_pending_duplicate && <p className="notice warning">{t.duplicate}</p>}
      {item.corrections.length > 0 && <ul className="finance-list">
        {item.corrections.map(row => <li key={row.id}>{label(row.state, t)} · {row.reason}
          {row.response_reason && <p>{row.response_reason}</p>}
        </li>)}
      </ul>}
      <div className="action-row">{item.allowed_actions.map(action =>
        <RowButton key={action} name={label(action, t)} run={() => mutate(action)}/>)}</div>
      {ops.saved && <p role="status" className="notice success">{t.saved}</p>}
    </article>}
    {ops.mutation && <FinanceDialog mutation={ops.mutation} locale={locale} close={() => ops.set(null)} saved={ops.success} refresh={ops.refresh}/>}
  </section>;
}

function StatementList({ locale }: {locale: Locale}) {
  const t = financeCopy(locale);
  const statements = useResource<S["StatementList"]>("/me/finances");
  return <section className="panel"><h1>{t.statements}</h1>
    <Problem error={statements.error} loading={statements.loading} t={t}/>
    {statements.data?.items.length === 0 && <p>{t.empty}</p>}
    <ul className="finance-list">{statements.data?.items.map(row => <li key={row.id}>
      <Link href={"/" + locale + "/account/finances/" + row.id}>{row.title}</Link>
    </li>)}</ul>
    <More cursor={statements.data?.next_cursor} load={statements.more} t={t}/>
  </section>;
}

function Statement({ eventId, locale }: {eventId: string; locale: Locale}) {
  const t = financeCopy(locale);
  const resource = useResource<S["StatementDTO"]>("/me/finances/" + eventId);
  const [extra, setExtra] = useState<{costs: Cost[]; transfers: Transfer[]; costCursor?: string | null; transferCursor?: string | null}>({
    costs: [], transfers: [],
  });
  const [moreError, setMoreError] = useState<unknown>(null);
  const data = resource.data;
  const ops = useMutations(resource.reload, resource.error);
  const base = "/" + locale + "/account/finances/" + eventId;
  const costs = [...(data?.costs.items ?? []), ...extra.costs];
  const transfers = [...(data?.transfers.items ?? []), ...extra.transfers];
  const people = mergePeople(
    (data?.balances.recommendations ?? []).flatMap(row => [row.sender, row.receiver]),
    costs.flatMap(row => row.expense ? [row.expense.payer] : []),
    transfers.flatMap(row => [row.sender, row.receiver]),
  );
  const costCursor = extra.costCursor === undefined ? data?.costs.next_cursor : extra.costCursor;
  const transferCursor = extra.transferCursor === undefined ? data?.transfers.next_cursor : extra.transferCursor;
  async function more(collection: "costs" | "transfers", cursor: string) {
    setMoreError(null);
    try {
      const result = await api<S["StatementDTO"]>("/me/finances/" + eventId + "?collection=" + collection + "&cursor=" + encodeURIComponent(cursor));
      if (collection === "costs") setExtra(old => ({...old, costs: [...old.costs, ...result.data.costs.items], costCursor: result.data.costs.next_cursor}));
      else setExtra(old => ({...old, transfers: [...old.transfers, ...result.data.transfers.items], transferCursor: result.data.transfers.next_cursor}));
    } catch (error) { setMoreError(error); resource.reload(); }
  }
  return <section className="finance-stack"><Link href={"/" + locale + "/account/finances"} className="text-link">{t.statements}</Link>
    <Problem error={resource.error || moreError} loading={resource.loading} t={t}/>
    {data && <>
      <h1>{data.event.title}</h1>
      <BalancePanel value={data.balances} locale={locale}/>
      <section className="panel"><h2>{t.costs}</h2>
        <CostRows rows={costs} href={id => base + "/costs/" + id} locale={locale}/>
        {costCursor && <RowButton name={t.more} run={() => void more("costs", costCursor)}/>}
      </section>
      <section className="panel"><h2>{t.transfers}</h2>
        {data.transfers.allowed_actions.includes("record_transfer") && <RowButton name={t.record_transfer}
          run={() => ops.set(transferCreate("/events/" + eventId + "/transfers", people, locale, false))}/>}
        <TransferRows rows={transfers} href={id => base + "/transfers/" + id} locale={locale}/>
        {transferCursor && <RowButton name={t.more} run={() => void more("transfers", transferCursor)}/>}
        {ops.saved && <p role="status" className="notice success">{t.saved}</p>}
      </section>
    </>}
    {ops.mutation && <FinanceDialog mutation={ops.mutation} locale={locale} close={() => ops.set(null)} saved={ops.success} refresh={ops.refresh}/>}
  </section>;
}

export function PersonalFinances({ path, locale }: {path: string; locale: Locale}) {
  const [, , eventId, section, itemId] = path.split("/");
  if (!eventId) return <StatementList locale={locale}/>;
  if (section === "costs") return <CostDetail eventId={eventId} costId={itemId} locale={locale}/>;
  if (section === "transfers") return <TransferDetail eventId={eventId} transferId={itemId} locale={locale} personal/>;
  return <Statement eventId={eventId} locale={locale}/>;
}

export default function FinanceWorkspace({ event, section, locale }: {event: Event; section: string; locale: Locale}) {
  const [area, itemId] = section.split("/");
  if (area === "costs") return itemId
    ? <CostDetail eventId={event.id} costId={itemId} event={event} locale={locale}/>
    : <Costs event={event} locale={locale}/>;
  if (area === "transfers" && itemId) return <TransferDetail eventId={event.id} transferId={itemId} locale={locale}/>;
  return <Transfers event={event} locale={locale}/>;
}
