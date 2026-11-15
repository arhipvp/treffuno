"use client";

import { ExportActions } from "./DataRights";
import {useEffect, useId, useRef, useState, type FormEvent} from "react";
import {api, ApiError} from "@/lib/api";
import type {components} from "@/lib/api-schema";
import type {Locale} from "@/lib/i18n";
import {materialsCopy} from "@/lib/materials-copy";
import {useResource} from "@/lib/use-resource";

type S = components["schemas"];
type Event = S["EventDTO"];
type Attachment = S["AttachmentDTO"];
type Reference = S["FileReference"];
type Reserve = S["UploadReserveRequest"];
type Context = Pick<Reserve, "context_type" | "context_id" | "binding_kind">;

function download(id: string, thumbnail = false, eventId?: string, save = false) {
  const query = new URLSearchParams();
  if (thumbnail) query.set("variant", "thumbnail");
  if (eventId) query.set("event_id", eventId);
  if (save) query.set("download", "1");
  return "/api/v1/attachments/" + id + "/download" + (query.size ? "?" + query : "");
}

function errorMessage(error: unknown, locale: Locale) {
  const t = materialsCopy(locale);
  if (error instanceof ApiError) {
    if (error.status === 409) return t.conflict;
    if ([401, 403, 404].includes(error.status)) return t.unavailable;
    if (error.status === 507 || error.code === "MEDIA_QUOTA_EXCEEDED") return t.quota;
    if (error.code === "MALWARE_DETECTED") return t.malware;
    if (error.code === "ACTIVE_DOCUMENT") return t.active;
    if (["UPLOAD_TOO_LARGE", "IMAGE_TOO_LARGE", "DOCUMENT_TOO_LARGE"].includes(error.code)) return t.tooLarge;
    if (error.code === "UNSUPPORTED_MEDIA_TYPE") return t.format;
  }
  return t.failed;
}

async function content(file: File, item: Attachment, digest: string, key: string, progress: (value: number) => void, signal: AbortSignal) {
  const csrf = await api<{csrf_token:string}>("/auth/csrf");
  signal.throwIfAborted();
  return new Promise<Attachment>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", "/api/v1/attachments/" + item.id + "/content");
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Content-SHA256", digest);
    xhr.setRequestHeader("X-CSRFToken", csrf.data.csrf_token);
    xhr.setRequestHeader("Idempotency-Key", key);
    xhr.setRequestHeader("If-Match", item.etag);
    xhr.timeout = 60000;
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) progress(Math.round(100 * event.loaded / event.total));
    };
    xhr.onload = () => {
      try {
        const response = JSON.parse(xhr.responseText);
        if (xhr.status < 200 || xhr.status >= 300) reject(new ApiError(response.code, xhr.status));
        else resolve(response);
      } catch {
        reject(new ApiError("UPLOAD_FAILED", xhr.status));
      }
    };
    xhr.onerror = xhr.ontimeout = xhr.onabort = () => reject(new Error("Upload interrupted"));
    const abort = () => xhr.abort();
    signal.addEventListener("abort", abort, {once: true});
    xhr.onloadend = () => signal.removeEventListener("abort", abort);
    xhr.send(file);
  });
}

async function retryNetwork<T>(operation: () => Promise<T>, signal: AbortSignal) {
  try {
    return await operation();
  } catch (error) {
    signal.throwIfAborted();
    if (error instanceof ApiError && error.status !== 0) throw error;
    return operation();
  }
}

export function Upload({eventId, context, locale, onReady, onBusy, disabled, imageOnly}: {
  eventId?: string; context: Context; locale: Locale; onReady: (id: string) => void;
  onBusy?: (busy: boolean) => void; disabled?: boolean; imageOnly?: boolean;
}) {
  const t = materialsCopy(locale);
  const id = useId();
  const [phase, setPhase] = useState<"idle" | "upload" | "scan" | "ready">("idle");
  const [percent, setPercent] = useState(0);
  const [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function send(file: File) {
    controller.current?.abort();
    const job = new AbortController();
    controller.current = job;
    setError("");
    setPhase("upload");
    setPercent(0);
    onBusy?.(true);
    try {
      if (file.size < 1 || file.size > 20 * 1024 ** 2) throw new Error("File size");
      const hash = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
      const digest = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, "0")).join("");
      job.signal.throwIfAborted();
      const reserveKey = crypto.randomUUID();
      const reserved = await retryNetwork(() => api<Attachment>(eventId ? "/events/" + eventId + "/attachments" : "/me/avatar/uploads", {
        method:"POST", key:reserveKey, body:{...context, display_name:file.name,
          mime:file.type || "application/octet-stream", byte_size:file.size},
      }), job.signal);
      const uploadKey = crypto.randomUUID();
      const uploaded = await retryNetwork(() => content(file, reserved.data, digest, uploadKey, setPercent, job.signal), job.signal);
      job.signal.throwIfAborted();
      const finalizeKey = crypto.randomUUID();
      await retryNetwork(() => api("/attachments/" + uploaded.id + "/finalize", {
        method:"POST", key:finalizeKey, etag:uploaded.etag, body:{sha256:digest},
      }), job.signal);
      job.signal.throwIfAborted();
      setPhase("scan");
      while (!job.signal.aborted) {
        const current = await api<Attachment>("/attachments/" + uploaded.id);
        if (job.signal.aborted) break;
        if (current.data.state === "ready") {
          onReady(uploaded.id);
          setPhase("ready");
          return;
        }
        if (current.data.state === "rejected") throw new ApiError(current.data.failure, 422);
        await new Promise(resolve => setTimeout(resolve, 1200));
      }
    } catch (failure) {
      if (!job.signal.aborted) {
        setPhase("idle");
        setError(errorMessage(failure, locale));
      }
    } finally {
      if (!job.signal.aborted) onBusy?.(false);
    }
  }

  const busy = phase === "upload" || phase === "scan";
  return <div className="media-upload">
    <label htmlFor={id}>{error ? t.retry : t.choose}</label>
    <input id={id} type="file" accept={imageOnly ? ".jpeg,.jpg,.png,.webp,.heic,.heif" : ".jpeg,.jpg,.png,.webp,.heic,.heif,.pdf,.docx,.xlsx,.txt"}
      disabled={busy || disabled} onChange={event => {
        const file = event.currentTarget.files?.[0];
        event.currentTarget.value = "";
        if (file) void send(file);
      }}/>
    {phase === "upload" && <progress aria-label={t.progress} value={percent} max={100}/>}
    {phase === "scan" && <p role="status">{t.scan}</p>}
    {phase === "ready" && <p role="status">{t.ready}</p>}
    {error && <p className="notice error" role="alert">{error}</p>}
  </div>;
}

export function Picture({id, eventId, label, className, fallback}: {
  id?: string | null; eventId?: string; label: string; className?: string; fallback?: string;
}) {
  const [failed, fail] = useState<string | null>(null);
  if (!id || failed === id) return fallback ? <span className={className}>{fallback}</span> : null;
  /* This same-origin URL must bypass the Next image optimizer and its cache. */
  // eslint-disable-next-line @next/next/no-img-element
  return <img className={className} src={download(id, true, eventId)} alt={label} onError={() => fail(id)}/>;
}

export function Files({rows, locale, reload}: {
  rows: Reference[]; locale: Locale; reload?: () => void;
}) {
  const t = materialsCopy(locale);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  if (!rows.length) return null;
  async function remove(item: Reference) {
    const reason = item.delete_requires_reason ? window.prompt(t.reason) : "";
    if (pending || reason === null || (item.delete_requires_reason && !reason.trim()) || !window.confirm(t.confirmRemove)) return;
    setPending(true);
    setError("");
    try {
      await api("/attachments/" + item.id, {method:"DELETE", body:{reason}, etag:item.etag, key:crypto.randomUUID()});
    } catch (failure) {
      setError(errorMessage(failure, locale));
    } finally {
      setPending(false);
      reload?.();
    }
  }
  return <><ul className="media-files" aria-label={t.files}>{rows.map(item => <li key={item.id}>
    {item.is_image && <Picture id={item.id} label={item.display_name} className="media-preview"/>}
    <a className="text-link" href={download(item.id, false, undefined, true)} download={item.display_name}>{item.display_name}</a>
    {reload && item.can_delete && <button className="button secondary" type="button"
      disabled={pending} onClick={() => void remove(item)}>{t.remove}</button>}
  </li>)}</ul>{error && <p role="alert">{error}</p>}</>;
}

export function ParentFiles({event, kind, parentId, endpoint, etag, rows, editable, locale, reload}: {
  event: Event; kind: "task" | "cost_item"; parentId: string; endpoint: string; etag: string;
  rows: Reference[]; editable: boolean; locale: Locale; reload: () => void;
}) {
  const t = materialsCopy(locale);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [ready, setReady] = useState<string | null>(null);
  async function bind(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready || pending) return;
    setPending(true);
    try {
      await api(endpoint, {method:"PATCH", key:crypto.randomUUID(), etag, body:{attachment_ids:[ready]}});
      setReady(null);
      setError("");
    } catch (failure) {
      setError(errorMessage(failure, locale));
    } finally {
      setPending(false);
      reload();
    }
  }
  return <>
    <Files rows={rows} locale={locale} reload={reload}/>
    {editable && event.allowed_actions.includes("media.upload") && <form onSubmit={event => void bind(event)}>
      <Upload eventId={event.id} locale={locale} onReady={setReady} disabled={pending || !!ready}
        context={{context_type:kind, context_id:parentId, binding_kind:kind}}/>
      {ready && <button className="button secondary" type="submit" disabled={pending}>{t.save}</button>}
    </form>}
    {error && <p role="alert" className="notice error">{error}</p>}
  </>;
}

export function IdentityMedia({accountId, eventId, currentId, locale, editable, etag, onSaved}: {
  accountId?: string; eventId?: string; currentId?: string | null; locale: Locale; editable: boolean;
  etag: string; onSaved: () => void;
}) {
  const t = materialsCopy(locale);
  const [id, setId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const identifier = eventId ?? accountId!;
  const kind = eventId ? "event_cover" : "account_avatar";
  async function save(value: string | null) {
    if (pending) return;
    setPending(true);
    try {
      await api(eventId ? "/events/" + eventId : "/me", {method:"PATCH", key:crypto.randomUUID(), etag,
        body:{[eventId ? "cover_attachment_id" : "avatar_id"]:value}});
      setId(null);
      setError("");
    } catch (failure) {
      setError(errorMessage(failure, locale));
    } finally {
      onSaved();
      setPending(false);
    }
  }
  return <section className="media-identity">
    <h2>{eventId ? t.cover : t.avatar}</h2>
    <Picture id={currentId} label={eventId ? t.cover : t.avatar} className={eventId ? "media-cover" : "media-avatar"}/>
    {editable && <div className="media-actions">
      <Upload eventId={eventId} context={{context_type:kind, context_id:identifier, binding_kind:kind}}
        locale={locale} onReady={setId} imageOnly disabled={pending || !!id}/>
      {id && <button type="button" className="button secondary" disabled={pending} onClick={() => void save(id)}>{t.save}</button>}
      {currentId && <button type="button" className="button secondary" disabled={pending}
        onClick={() => {if (window.confirm(t.remove)) void save(null);}}>{t.remove}</button>}
    </div>}
    {error && <p role="alert">{error}</p>}
  </section>;
}

type Photo = S["PhotoDTO"];

export default function Album({event, locale}: {event: Event; locale: Locale}) {
  const t = materialsCopy(locale);
  const endpoint = "/events/" + event.id + "/photos";
  const resource = useResource<S["PhotoList"]>(endpoint);
  const [pending, setPending] = useState(false);
  const [ready, setReady] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [order, setOrder] = useState<{ids: string[]; etag: string} | null>(null);
  const [view, setView] = useState<string | null>(null);
  const [edit, setEdit] = useState<Photo | null>(null);
  const data = resource.data;
  const photo = data?.items.find(row => row.id === view);
  const rows = order && data ? order.ids.map(id => data.items.find(row => row.id === id)).filter(row => !!row) : data?.items ?? [];
  async function write(path: string, body: unknown, method = "POST", etag?: string) {
    if (pending) return false;
    setPending(true);
    setError("");
    try {
      await api(path, {method, body, etag, key:crypto.randomUUID()});
      return true;
    } catch (failure) {
      setError(errorMessage(failure, locale));
      return false;
    } finally {
      setPending(false);
      resource.reload();
    }
  }
  async function save(form: FormEvent<HTMLFormElement>) {
    form.preventDefault();
    if (!ready && !edit) return;
    const target = form.currentTarget;
    const fields = new FormData(target);
    const date = String(fields.get("date") || "");
    const values = {caption:String(fields.get("caption") ?? ""), captured_at:date ? date + "T12:00:00Z" : null};
    if (await (edit ? write(endpoint + "/" + edit.id, values, "PATCH", edit.etag)
      : write(endpoint, {...values, attachment_id:ready}))) {
      target.reset();
      setEdit(null);
      setReady(null);
    }
  }

  function move(index: number, direction: number) {
    if (!data) return;
    const ids = rows.map(row => row.id);
    const destination = index + direction;
    [ids[index], ids[destination]] = [ids[destination], ids[index]];
    setOrder({ids, etag:order?.etag ?? data.collection_etag});
  }

  return <section className="media-album">
    <h2>{t.album}</h2>
    {data&&event.allowed_actions.includes("event.export")&&<ExportActions scope="photos" eventId={event.id} locale={locale}/>}
    {resource.error ? <p role="alert">{errorMessage(resource.error, locale)}</p> : null}
    {error && <p role="alert">{error}</p>}
    {data && <>
      {(data.allowed_actions.includes("create") || edit) && <form className="panel" onSubmit={form => void save(form)}>
        {!edit && <Upload eventId={event.id} context={{context_type:"album", context_id:event.id, binding_kind:"album"}}
          locale={locale} onReady={setReady} imageOnly disabled={!!ready || pending}/>}
        <label className="field">{t.caption}<input name="caption" maxLength={500} key={edit?.id ?? "new"} defaultValue={edit?.caption}/></label>
        <label className="field">{t.date}<input type="date" name="date" key={edit?.id ?? "new"} defaultValue={edit?.captured_at?.slice(0,10)}/></label>
        <button type="submit" className="button primary" disabled={pending || (!edit && !ready)}>{edit ? t.save : t.add}</button>
      </form>}
      {rows.length === 0 && <p>{t.empty}</p>}
      <div className="media-grid">{rows.map((row, index) => <article key={row.id} className="panel">
        <button className="media-photo" type="button" onClick={() => setView(row.id)} aria-label={row.caption || row.attachment.display_name}>
          <Picture id={row.attachment.id} label={row.caption || row.attachment.display_name}/>
        </button>
        {row.caption && <p>{row.caption}</p>}
        <div className="action-row">
          <a className="text-link" href={download(row.attachment.id, false, undefined, true)} download={row.attachment.display_name}>{t.download}</a>
          {row.allowed_actions.includes("edit") && <button className="button secondary" type="button" onClick={() => setEdit(row)}>{t.caption}</button>}
          {row.allowed_actions.includes("delete") && <button className="button secondary" type="button" onClick={() => {
            const reason = row.attachment.delete_requires_reason ? window.prompt(t.reason) : "";
            if (reason !== null && (!row.attachment.delete_requires_reason || reason.trim()) && window.confirm(t.confirmRemove)) {
              void write(endpoint + "/" + row.id, {reason}, "DELETE", row.etag);
            }
          }}>{t.remove}</button>}
          {data.allowed_actions.includes("reorder") && <>
            <button className="button secondary" type="button" disabled={index === 0} onClick={() => move(index, -1)}>{t.up}</button>
            <button className="button secondary" type="button" disabled={index === rows.length - 1} onClick={() => move(index, 1)}>{t.down}</button>
          </>}
        </div>
      </article>)}</div>
      {order && <button className="button primary" type="button" disabled={pending}
        onClick={async () => {if (await write(endpoint + "/reorder", {ids:order.ids}, "PUT", order.etag)) setOrder(null);}}>{t.order}</button>}
      {photo && <PhotoViewer photo={photo} locale={locale} close={() => setView(null)}/>}
    </>}
  </section>;
}

function PhotoViewer({photo, locale, close}: {photo: Photo; locale: Locale; close: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    const previous = document.activeElement;
    node?.showModal();
    return () => {node?.close(); if(previous instanceof HTMLElement && previous.isConnected) previous.focus();};
  }, []);
  return <dialog className="confirm-dialog media-viewer" ref={dialog} onCancel={close}
    aria-label={photo.caption || photo.attachment.display_name}>
    {/* Authorized image is fetched directly so private bytes never enter an optimizer cache. */}
    {/* eslint-disable-next-line @next/next/no-img-element */}
    <img src={download(photo.attachment.id)} alt={photo.caption || photo.attachment.display_name}/>
    <button type="button" className="button secondary" onClick={close}>{materialsCopy(locale).close}</button>
  </dialog>;
}
