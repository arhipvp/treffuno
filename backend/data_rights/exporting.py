import csv
import hashlib
import shutil
import zipfile
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.http import DomainError
from accounts.models import AccountAudit
from discussions import services as chat
from discussions.models import Comment, Message
from events import services as events
from events.models import Event, EventAudit, Membership, PersonalContact
from finances import access as finance
from finances.dto import Projection
from finances.models import CostItem, Transfer
from materials import access as media
from materials.models import AlbumPhoto, Attachment
from materials.storage import blob
from notifications.policy import channels
from preparation import core as prep
from preparation import dto
from preparation.models import BringItem, Poll, ProgramItem, Task

from .models import ExportJob

MAX_RECORDS = 20_000
MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
TYPES = {"json": "application/json", "csv": "text/csv", "zip": "application/zip"}


def path(job, partial=False):
    return Path(settings.EXPORT_ROOT, job.pk.hex + (".part" if partial else ""))


def choose(row, names):
    return {name: row[name] for name in names.split() if name in row}


def values(query, *fields):
    return list(query.order_by("pk").values(*fields)[: MAX_RECORDS + 1])


def prepare_event(user, event, scope):
    if not event:
        raise DomainError("NOT_FOUND", 404)
    events.authorize(event, user)
    member = events.authorize(event, user, "event.export")
    if scope == "photos":
        media.album(event, user)
    return member


def ledger(event, member, scope, personal=False):
    projection = Projection(event, member, scope, personal)
    costs = CostItem.objects.filter(event=event, deleted=False).select_related(
        "active_expense_revision", "task"
    )
    transfers = Transfer.objects.filter(event=event)
    if scope != "all":
        costs = finance.own_costs(costs, member, include_authored=not personal)
        transfers = finance.own_transfers(transfers, member)
    if personal:
        costs = costs.exclude(state="planned")
    rows = []
    for item in costs.order_by("pk")[: MAX_RECORDS + 1]:
        row = projection.cost(item)
        safe = choose(row, "id revision title state estimated_amount_cents")
        if row["expense"]:
            rev = row["expense"]
            safe["expense"] = choose(
                rev, "id revision title amount_cents occurred_on method payer_state is_void"
            )
            safe["expense"]["payer"] = rev["payer"]
            safe["expense"]["shares"] = [
                choose(share, "id revision member amount_cents state")
                for share in rev["shares"]
                if scope == "all" or share["member"]["is_self"]
            ]
        rows.append(safe)
    return {
        "costs": rows,
        "transfers": [
            choose(projection.transfer(item), "id revision sender receiver amount_cents occurred_on state")
            for item in transfers.order_by("pk")[: MAX_RECORDS + 1]
        ],
    }


def account_data(user):
    from measurement.services import preference
    from notifications.models import Preferences

    memberships = list(
        Membership.objects.filter(account=user)
        .exclude(event__lifecycle="deleting")
        .select_related("event", "account")
        .order_by("pk")[: MAX_RECORDS + 1]
    )
    own = [row.pk for row in memberships]
    preferences = Preferences.objects.filter(account=user).first()
    return {
        "profile": {
            "id": user.pk,
            "email": user.email,
            "nickname": user.nickname,
            "display_name": user.display_name,
            "locale": user.locale,
            "timezone": user.timezone,
            "discoverable": user.discoverable,
            "created_at": user.created_at,
            "adult_confirmed_at": user.adult_confirmed_at,
        },
        "preferences": channels(preferences),
        "analytics_consent": preference(user),
        "muted_events": sorted(
            str(identifier) for identifier in preferences.muted.values_list("pk", flat=True)
        )
        if preferences
        else [],
        "contacts": values(PersonalContact.objects.filter(owner=user), "label", "note"),
        "account_actions": values(AccountAudit.objects.filter(account=user), "action", "created_at"),
        "event_actions": values(
            EventAudit.objects.filter(actor=user, event_id__in=[row.event_id for row in memberships]),
            "event_id",
            "action",
            "created_at",
        ),
        "participation": [
            {"event_id": row.event_id, "member_id": row.pk, "state": row.state, "rsvp": row.rsvp}
            for row in memberships
        ],
        "messages": values(
            Message.objects.filter(author_id__in=own, deleted=False), "id", "revision", "body", "created_at"
        ),
        "comments": values(
            Comment.objects.filter(author_id__in=own, deleted=False), "id", "revision", "body", "created_at"
        ),
        "finances": [
            {"event_id": row.event_id, **ledger(row.event, row, "own", personal=True)}
            for row in memberships
            if finance.prior_financial_fact(row)
        ],
    }


def event_data(user, event, member):
    from events.services import event_data as event_view

    payload = {
        "event": choose(
            event_view(event, user),
            "id revision title description timezone starts_at ends_at city venue online_url lifecycle",
        ),
        "program": values(
            ProgramItem.objects.filter(event=event, deleted=False),
            "id",
            "revision",
            "title",
            "description",
            "starts_at",
            "ends_at",
        ),
    }
    rights = events.permissions(event, member)
    if rights.get("members.view"):
        payload["participation"] = [
            {
                "id": row.pk,
                "state": row.state,
                "rsvp": row.rsvp,
                "name": row.account.display_name if row.account_id and row.account.state == "active" else "",
            }
            for row in event.memberships.select_related("account").order_by("pk")[: MAX_RECORDS + 1]
        ]
    for module, model, project, fields in (
        ("tasks", Task, dto.task, "id revision title description state due_at priority"),
        ("polls", Poll, dto.poll, "id revision title question state options decision"),
        ("bring", BringItem, dto.bring, "id revision title unit needed_quantity remaining_quantity"),
    ):
        if prep.can_read(event, user, module):
            payload[module] = [
                choose(project(item, user), fields)
                for item in model.objects.filter(event=event, deleted=False).order_by("pk")[: MAX_RECORDS + 1]
            ]
    if prep.can_read(event, user, "discussions"):
        payload["messages"] = values(
            Message.objects.filter(channel__event=event, deleted=False),
            "id",
            "revision",
            "channel_id",
            "body",
            "created_at",
        )
        comments = []
        for comment in Comment.objects.filter(event=event, deleted=False).order_by("pk")[: MAX_RECORDS + 1]:
            try:
                chat.parent(event, user, comment.parent_type, comment.parent_id)
            except DomainError:
                continue
            comments.append(
                {
                    "id": comment.pk,
                    "revision": comment.revision,
                    "parent_id": comment.parent_id,
                    "parent_type": comment.parent_type,
                    "body": comment.body,
                }
            )
        payload["comments"] = comments
    scope = finance.workspace(event, member)
    if scope != "none":
        payload["finances"] = ledger(event, member, scope)
    return payload


def photo_data(user, event):
    files = []
    rows = (
        AlbumPhoto.objects.filter(event=event, deleted=False, attachment__state="ready")
        .select_related("attachment")
        .order_by("sort_key", "pk")
    )
    for photo in rows:
        try:
            media.can_read(photo.attachment, user)
        except DomainError:
            continue
        files.append(
            {
                "id": photo.pk,
                "revision": photo.revision,
                "file": photo.attachment.pk,
                "file_revision": photo.attachment.revision,
                "bytes": photo.attachment.byte_size,
                "caption": photo.caption,
                "date": photo.captured_at,
                "name": f"photos/{len(files) + 1:03d}-{photo.pk.hex}.webp",
            }
        )
    return {"photos": files}


def project(job, user):
    if job.scope == "account":
        return account_data(user)
    event = Event.objects.filter(pk=job.event_id).first()
    member = prepare_event(user, event, job.scope)
    return photo_data(user, event) if job.scope == "photos" else event_data(user, event, member)


def bounded(value):
    if isinstance(value, list):
        if len(value) > MAX_RECORDS:
            raise DomainError("EXPORT_TOO_LARGE", 422)
        for child in value:
            bounded(child)
    elif isinstance(value, dict):
        for child in value.values():
            bounded(child)


def encode(payload):
    bounded(payload)
    content = events.encode(payload).encode("utf-8")
    if len(content) > MAX_DOCUMENT_BYTES:
        raise DomainError("EXPORT_TOO_LARGE", 422)
    return content


def current(job, user):
    return hashlib.sha256(encode(project(job, user))).hexdigest()


def csv_cell(value):
    if isinstance(value, str) and (
        value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))
    ):
        return "'" + value
    return value


def write(job, payload, content, target):
    if job.format == "json":
        target.write_bytes(content)
        return
    if job.format == "csv":
        with target.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("section", "record_id", "field", "value"))
            for key, value in payload.items():
                for row in value if isinstance(value, list) else [value]:
                    for field, item in row.items():
                        if isinstance(item, (list, dict)):
                            item = events.encode(item)
                        writer.writerow((key, row.get("id", ""), field, csv_cell(item)))
        return
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", content)
        for item in payload["photos"]:
            attachment = Attachment(pk=item["file"])
            archive.write(blob(attachment, "ready"), item["name"])


def dto_job(row):
    state = row.state
    if state == "ready" and row.expires_at <= timezone.now():
        state = "expired"
    return {
        key: getattr(row, key)
        for key in ("id", "event_id", "scope", "format", "failure", "created_at", "expires_at")
    } | {
        "state": state,
    }


def download(job, user):
    if job.state != "ready" or job.expires_at <= timezone.now() or not path(job).is_file():
        raise DomainError("EXPORT_UNAVAILABLE", 410)
    if job.fingerprint != current(job, user):
        raise DomainError("EXPORT_STALE", 410)


def generate(row):
    target = path(row, partial=True)
    try:
        payload = project(row, row.requester)
        content = encode(payload)
        fingerprint = hashlib.sha256(content).hexdigest()
        target.parent.mkdir(exist_ok=True, parents=True)
        space = shutil.disk_usage(target.parent)
        required = sum(photo["bytes"] for photo in payload.get("photos", [])) + len(content)
        if space.free - required < space.total // 5:
            raise DomainError("STORAGE_UNAVAILABLE", 507)
        write(row, payload, content, target)
        if target.stat().st_size > settings.MEDIA_EVENT_LIMIT + MAX_DOCUMENT_BYTES:
            raise DomainError("EXPORT_TOO_LARGE", 422)
        with transaction.atomic():
            if row.event_id:
                Event.objects.select_for_update().filter(pk=row.event_id).first()
            job = ExportJob.objects.select_for_update().filter(pk=row.pk, state="running").first()
            if not job or not job.requester_id:
                return
            if job.fingerprint or current(job, job.requester) != fingerprint:
                raise DomainError("EXPORT_STALE", 410)
            target.chmod(0o644)
            target.replace(path(job))
            now = timezone.now()
            job.state = "ready"
            job.failure = ""
            job.fingerprint = fingerprint
            job.ready_at = now
            job.expires_at = now + timedelta(hours=24)
            job.purge_at = now + timedelta(hours=48)
            job.lease_until = None
            job.save()
            from .notices import export_ready

            export_ready(job)
    finally:
        target.unlink(missing_ok=True)
