import os
import unicodedata
from datetime import timedelta
from pathlib import PurePath

from django.db import transaction
from django.utils import timezone

from accounts.http import DomainError
from events import services as events
from events.models import EventAudit
from realtime.events import record_self

from . import access, storage
from .models import Attachment
from .validation import FORMATS

CONTEXTS = {
    "channel": {"message"},
    "task": {"task", "comment"},
    "cost_item": {"cost_item", "comment"},
    "album": {"album"},
    "event_cover": {"event_cover"},
    "account_avatar": {"account_avatar"},
}
IMAGES = {"JPEG", "PNG", "WEBP", "HEIF"}


def wake():
    from .tasks import process_media

    def schedule():
        try:
            process_media.delay()
        except Exception:
            pass

    transaction.on_commit(schedule)


def changed(item):
    record_self(item.uploader_id)
    if item.event_id and item.bound_at:
        from events.models import Event
        from realtime.events import record_event

        event = Event.objects.filter(pk=item.event_id).exclude(lifecycle="deleting").first()
        if event:
            record_event(event, "event.media_updated")


def normalize_name(name):
    name = unicodedata.normalize("NFC", name).replace("\\", "/").split("/")[-1].strip()
    name = "".join(char for char in name if not unicodedata.category(char).startswith("C"))
    if not name or len(name) > 200 or name.startswith("."):
        raise DomainError("UNSUPPORTED_MEDIA_TYPE", 422)
    return name


def reserve(event, user, values):
    kind = values["context_type"]
    identifier = values["context_id"]
    binding = values["binding_kind"]
    if binding not in CONTEXTS[kind]:
        raise DomainError("INVALID_UPLOAD_CONTEXT", 422)
    if event:
        if kind == "account_avatar":
            raise DomainError("INVALID_UPLOAD_CONTEXT", 422)
        access.write_context(event, user, kind, identifier, binding)
    elif kind != "account_avatar" or identifier != user.pk:
        raise DomainError("INVALID_UPLOAD_CONTEXT", 422)
    name = normalize_name(values["display_name"])
    extension = PurePath(name).suffix.lower().lstrip(".")
    mime, fmt = FORMATS.get(extension, ("", ""))
    declared = values["mime"].lower()
    if not fmt or declared not in {mime, "application/octet-stream"}:
        raise DomainError("UNSUPPORTED_MEDIA_TYPE", 422)
    image = fmt in IMAGES
    image_only = kind in {"event_cover", "account_avatar", "album"}
    if image_only and not image:
        raise DomainError("UNSUPPORTED_MEDIA_TYPE", 422)
    ceiling = 5 if kind in {"account_avatar", "event_cover"} else 10 if image else 20
    size = values["byte_size"]
    if size > ceiling * storage.MIB:
        raise DomainError("UPLOAD_TOO_LARGE", 422)
    item = Attachment(
        event_id=event.pk if event else None,
        uploader_id=user.pk,
        context_type=kind,
        context_id=identifier,
        binding_kind=binding,
        display_name=name,
        mime=mime,
        is_image=image,
        byte_size=size,
        allocated_bytes=size,
        expires_at=timezone.now() + timedelta(minutes=15),
    )
    storage.check_capacity(item, size)
    item.save()
    return item


def verify_upload(item, event, user):
    if item.uploader_id != user.pk or item.state in {"deleted", "deleting"}:
        access.unavailable()
    if item.expires_at and item.expires_at <= timezone.now():
        access.unavailable()
    if event:
        access.write_context(event, user, item.context_type, item.context_id, item.binding_kind)
    access.can_read(item, user)


def accept_content(item, request, length, digest):
    if item.state != "reserved" or item.expires_at <= timezone.now():
        raise DomainError("UPLOAD_STATE_CONFLICT", 409)
    if length != item.byte_size:
        raise DomainError("UPLOAD_LENGTH_MISMATCH", 422)
    storage.check_disk()
    target = storage.blob(item, "quarantine")
    temporary = target.with_suffix(".part")
    try:
        with temporary.open("wb") as file:
            actual = storage.write_chunks(request, file, length)
            if actual != digest:
                raise DomainError("UPLOAD_DIGEST_MISMATCH", 422)
            file.flush()
            os.fsync(file.fileno())
        temporary.chmod(0o600)
        temporary.replace(target)
    except OSError as error:
        raise DomainError("STORAGE_UNAVAILABLE", 507) from error
    finally:
        temporary.unlink(missing_ok=True)
    item.sha256 = digest
    item.state = "uploaded"
    item.expires_at = timezone.now() + timedelta(hours=24)
    events.save(item)


def finalize(item, digest):
    if item.state != "uploaded":
        raise DomainError("UPLOAD_STATE_CONFLICT", 409)
    if item.sha256 != digest:
        raise DomainError("UPLOAD_DIGEST_MISMATCH", 422)
    item.state = "quarantined"
    item.retry_at = timezone.now()
    events.save(item)
    wake()


def bind(event, user, context_type, context_id, kind, parent_id, identifiers, limit):
    if not identifiers:
        return
    if len(set(identifiers)) != len(identifiers):
        raise DomainError("INVALID_ATTACHMENT", 422)
    if event:
        access.write_context(event, user, context_type, context_id, kind)
    attached = Attachment.objects.filter(binding_kind=kind, parent_id=parent_id, state="ready").count()
    if attached + len(identifiers) > limit:
        raise DomainError("ATTACHMENT_LIMIT", 422)
    items = list(
        Attachment.objects.select_for_update()
        .filter(
            pk__in=identifiers,
            uploader_id=user.pk,
            event_id=event.pk if event else None,
            context_type=context_type,
            context_id=context_id,
            binding_kind=kind,
            state="ready",
            bound_at=None,
            expires_at__gt=timezone.now(),
        )
        .order_by("id")
    )
    if len(items) != len(identifiers):
        raise DomainError("INVALID_ATTACHMENT", 422)
    now = timezone.now()
    for item in items:
        item.parent_id = parent_id
        item.bound_at = now
        item.expires_at = None
        events.save(item)


def discard(query):
    items = list(query.select_for_update().exclude(state__in=["deleting", "deleted"]).order_by("id"))
    for item in items:
        item.state = "deleting"
        item.lease_until = None
        item.retry_at = timezone.now()
        events.save(item)
    if items:
        wake()


def delete_parent(kind, parent):
    discard(Attachment.objects.filter(binding_kind=kind, parent_id=parent.pk))


def delete_context(kind, parent):
    discard(Attachment.objects.filter(context_type=kind, context_id=parent.pk))


def delete_task(task):
    delete_context("task", task)


def delete_cost(cost):
    delete_context("cost_item", cost)


def replace_single(event, user, kind, parent_id, identifier):
    if event:
        access.write_context(event, user, kind, parent_id, kind)
    current = Attachment.objects.filter(binding_kind=kind, parent_id=parent_id, state="ready")
    if identifier and current.filter(pk=identifier).exists():
        return
    discard(current)
    if identifier:
        bind(event, user, kind, parent_id, kind, parent_id, [identifier], 1)


def audit(event, user, action, reference):
    if event:
        EventAudit.objects.create(event=event, actor=user, action=action, reference=reference)
