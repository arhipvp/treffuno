import uuid

from django.utils import timezone

from accounts.http import DomainError
from discussions import services as discussions
from events import services as events
from events.models import Event
from finances import access as finance
from preparation import core as preparation
from preparation.models import Task

from .models import AlbumPhoto, Attachment


def unavailable():
    raise DomainError("NOT_FOUND", 404)


def event_for(identifier):
    try:
        identifier = uuid.UUID(str(identifier))
    except (TypeError, ValueError):
        unavailable()
    event = Event.objects.filter(pk=identifier).exclude(lifecycle="deleting").first()
    if not event:
        unavailable()
    return event


def album(event, user):
    events.authorize(event, user)
    member = events.authorize(event, user, "album.view")
    if not event.modules.get("album") and not preparation.organizer(event, user):
        unavailable()
    return member


def context(event, user, kind, identifier):
    if kind in {"album", "event_cover"} and identifier != event.pk:
        unavailable()
    if kind == "album":
        return album(event, user)
    member = events.authorize(event, user)
    if kind == "channel":
        discussions.channel(event, user, identifier)
    elif kind == "task":
        preparation.read(event, user, "tasks")
        if not Task.objects.filter(event=event, pk=identifier, deleted=False).exists():
            unavailable()
    elif kind == "cost_item":
        finance.read_cost(event, user, identifier, workspace_only=True)
    return member


def write_context(event, user, kind, identifier, binding):
    member = context(event, user, kind, identifier)
    if kind != "cost_item":
        events.editable(event)
    rights = events.permissions(event, member)
    if not rights.get("media.upload"):
        raise DomainError("ACCESS_DENIED", 403)
    if kind == "album" and not event.modules.get("album"):
        raise DomainError("MODULE_DISABLED", 409)
    if kind == "event_cover" and not rights.get("event.info.write"):
        raise DomainError("ACCESS_DENIED", 403)
    if binding in {"message", "comment"}:
        discussions.write(event, user)
    if kind == "channel" and discussions.channel(event, user, identifier).state != "open":
        raise DomainError("CHANNEL_READ_ONLY", 409)
    if kind == "task":
        preparation.write(event, user, "tasks")
        if binding == "task":
            task = Task.objects.get(event=event, pk=identifier, deleted=False)
            if task.author_id != member.pk and not rights.get("tasks.edit.any"):
                raise DomainError("ACCESS_DENIED", 403)
    if kind == "cost_item":
        cost = finance.read_cost(event, user, identifier, workspace_only=True)
        actual = binding == "cost_item" and cost.state == "paid"
        finance.writable(event, member, actual=actual)
        if binding == "cost_item" and (
            cost.state == "voided" or not finance.can_edit(cost, member, actual=actual)
        ):
            raise DomainError("ACCESS_DENIED", 403)


def can_read(item, user, avatar_event=None):
    if item.state in {"deleted", "deleting"}:
        unavailable()
    if not item.bound_at and item.expires_at and item.expires_at <= timezone.now():
        unavailable()
    read_context(item, user, avatar_event)


def read_context(item, user, avatar_event=None):
    if not item.event_id:
        if item.uploader_id == user.pk:
            return
        if not item.bound_at or item.state != "ready" or not avatar_event:
            unavailable()
        event = event_for(avatar_event)
        events.authorize(event, user)
        events.authorize(event, user, "members.view")
        if not event.memberships.filter(
            account_id=item.uploader_id, account__is_active=True, account__state="active", state="accepted"
        ).exists():
            unavailable()
        return

    event = event_for(item.event_id)
    if not item.bound_at:
        if item.uploader_id != user.pk:
            unavailable()
        context(event, user, item.context_type, item.context_id)
        return

    kind = item.binding_kind
    if kind in {"message", "comment"}:
        if discussions.text_record(event, user, kind, item.parent_id).deleted:
            unavailable()
    elif kind == "cost_item":
        cost = finance.read_cost(event, user, item.parent_id)
        member = finance.membership(event, user)
        current = cost.active_expense_revision
        scope = finance.workspace(event, member)
        if scope != "all" and not (
            (scope == "own" and cost.author_id == member.pk)
            or (current and (current.payer_id == member.pk or current.shares.filter(member=member).exists()))
        ):
            unavailable()
    else:
        context(event, user, kind, item.parent_id)
        if kind == "album" and not AlbumPhoto.objects.filter(attachment=item, deleted=False).exists():
            unavailable()


def refs(kind, parent_id, user):
    items = Attachment.objects.filter(binding_kind=kind, parent_id=parent_id, state="ready")
    result = []
    for item in items.order_by("bound_at", "pk"):
        try:
            can_read(item, user)
        except DomainError:
            continue
        result.append(summary(item, user))
    return result


def summary(item, user=None, moderator=None):
    own = user is not None and item.uploader_id == user.pk
    if moderator is None and user is not None and item.event_id and not own:
        event = event_for(item.event_id)
        member = event.memberships.filter(account=user, state="accepted").first()
        moderator = bool(member and events.permissions(event, member).get("media.delete.any"))
    return {
        "id": item.pk,
        "etag": events.tag(item),
        "display_name": item.display_name,
        "mime": item.mime,
        "byte_size": item.byte_size,
        "is_image": item.is_image,
        "can_delete": bool(own or moderator),
        "delete_requires_reason": bool(moderator and not own),
    }
