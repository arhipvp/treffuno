import uuid

from django.core import signing
from django.db.models import Q

from accounts.http import DomainError
from events import services as d
from events.models import EventAudit, Membership
from preparation import core as p
from preparation.models import Task
from realtime.events import record_event, record_self

from .models import Channel, Comment, DiscussionChange, DiscussionState, Message, ReadMarker


def initialize(event):
    DiscussionState.objects.get_or_create(event=event)
    Channel.objects.get_or_create(event=event, kind="general", defaults={"title": "General"})


def accepted(event):
    return dict(
        event.memberships.filter(state="accepted", account_id__isnull=False).values_list("pk", "account_id")
    )


def admission(event, before):
    state = DiscussionState.objects.filter(event=event).first()
    baseline = state.message_sequence if state else 0
    for identifier, account_id in accepted(event).items():
        if before.get(identifier) != account_id:
            Membership.objects.filter(pk=identifier).update(discussion_baseline=baseline)


def read(event, user):
    p.read(event, user, "discussions")


def write(event, user, permission="discussions.write"):
    p.write(event, user, "discussions", permission)


def parent(event, user, parent_type, identifier, lock=False):
    read(event, user)
    if parent_type == "cost_item":
        from finances.access import read_cost

        return read_cost(event, user, identifier, lock=lock, workspace_only=True)
    if parent_type != "task":
        raise DomainError("FEATURE_GATED", 422)
    p.read(event, user, "tasks")
    query = Task.objects.filter(event=event, pk=identifier, deleted=False)
    if lock:
        query = query.select_for_update()
    value = query.first()
    if not value:
        raise DomainError("NOT_FOUND", 404)
    return value


def channel(event, user, identifier, lock=False):
    read(event, user)
    query = Channel.objects.filter(event=event, pk=identifier)
    if lock:
        query = query.select_for_update()
    value = query.first()
    if not value:
        raise DomainError("NOT_FOUND", 404)
    return value


def text_record(event, user, kind, identifier, lock=False):
    model = Message if kind == "message" else Comment
    query = model.objects.filter(pk=identifier)
    query = query.filter(channel__event=event) if kind == "message" else query.filter(event=event)
    value = (
        query.select_related("channel__event", "author__account", "reply_to__author__account").first()
        if kind == "message"
        else query.select_related("event", "task", "cost_item", "author__account").first()
    )
    if not value:
        raise DomainError("NOT_FOUND", 404)
    if kind == "message":
        channel(event, user, value.channel_id, lock)
    else:
        parent(event, user, value.parent_type, value.parent_id, lock)
    if lock:
        value = model.objects.select_for_update().get(pk=identifier)
    return value


def own(item, user):
    return bool(item.author_id and item.author.account_id == user.pk)


def moderator(event, user):
    return bool(p.rights(event, user).get("discussions.moderate"))


def channel_editor(item, user):
    return moderator(item.event, user) or (
        item.kind == "topic" and own(item, user) and p.rights(item.event, user).get("discussions.write")
    )


def text_action(item, user, delete=False, check_state=True):
    event = item.event
    write(event, user, None)
    if isinstance(item, Comment):
        p.write(event, user, item.parent_module)
    if item.deleted and check_state:
        raise DomainError("RECORD_DELETED", 409)
    if delete and moderator(event, user):
        return
    if not own(item, user) or not p.rights(event, user).get("discussions.write"):
        raise DomainError("ACCESS_DENIED", 403)
    if isinstance(item, Message) and item.channel.state != "open":
        raise DomainError("CHANNEL_READ_ONLY", 409)


def change(event, user, action, obj, reason=""):
    DiscussionChange.objects.create(event=event, actor=user, action=action, reference=obj.pk, reason=reason)
    EventAudit.objects.create(event=event, actor=user, action=action, reference=obj.pk)
    record_event(event, action, obj.pk)
    if action in {"message.created", "comment.created"}:
        from notifications.feed import discussion

        discussion(event, user, obj, action.split(".")[0])
    elif action in {"message.deleted", "comment.deleted"}:
        from notifications.feed import discussion_deleted

        discussion_deleted(event, obj, action.split(".")[0])


def unread(item, user):
    member = p.member(item.event, user)
    marker = ReadMarker.objects.filter(channel=item, account=user).first()
    since = max(member.discussion_baseline, marker.sequence if marker else 0)
    return item.messages.filter(sequence__gt=since, deleted=False).exclude(author__account=user).count()


def marker(item, user):
    value = ReadMarker.objects.filter(channel=item, account=user).first()
    baseline = p.member(item.event, user).discussion_baseline
    return {
        "last_message_id": value.last_message_id if value and value.sequence >= baseline else None,
        "revision": value.revision if value else 0,
        "unread_count": unread(item, user),
    }


def mark_read(item, user, identifier):
    message = Message.objects.filter(channel=item, pk=identifier).first()
    if not message:
        raise DomainError("NOT_FOUND", 404)
    value = ReadMarker.objects.select_for_update().filter(channel=item, account=user).first()
    baseline = p.member(item.event, user).discussion_baseline
    if message.sequence > max(baseline, value.sequence if value else 0):
        if not value:
            ReadMarker.objects.create(
                channel=item, account=user, sequence=message.sequence, last_message=message
            )
        else:
            value.sequence, value.last_message = message.sequence, message
            d.save(value)
        record_self(user.pk)
    return marker(item, user)


def cursor(value, scope):
    return signing.dumps({"scope": scope, "position": value}, salt="discussion-cursor")


def position(raw, scope):
    try:
        value = signing.loads(raw, salt="discussion-cursor", max_age=3600)
        if value["scope"] != scope:
            raise ValueError
        return value["position"]
    except (signing.BadSignature, KeyError, TypeError, ValueError) as exc:
        raise DomainError("CURSOR_INVALID", 422) from exc


def page(request, query, scope, render, messages=False):
    try:
        size = int(request.query_params.get("page_size", 30))
        if not 1 <= size <= 100:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise DomainError("VALIDATION_ERROR", 422) from exc
    raw = request.query_params.get("cursor")
    anchor = request.query_params.get("anchor_id") if messages else None
    if raw and anchor:
        raise DomainError("CURSOR_INVALID", 422)
    newer = False
    if raw:
        value = position(raw, scope)
        try:
            if messages:
                newer = value.get("newer", False)
                query = (
                    query.filter(sequence__gt=value["sequence"])
                    if newer
                    else query.filter(sequence__lt=value["sequence"])
                )
            else:
                query = query.filter(
                    Q(created_at__lt=value["at"]) | Q(created_at=value["at"], pk__lt=value["id"])
                )
        except (TypeError, KeyError, ValueError) as exc:
            raise DomainError("CURSOR_INVALID", 422) from exc
    elif anchor:
        try:
            anchor = uuid.UUID(anchor)
        except (TypeError, ValueError, AttributeError) as exc:
            raise DomainError("CURSOR_INVALID", 422) from exc
        record = query.filter(pk=anchor).first()
        if not record:
            raise DomainError("NOT_FOUND", 404)
        prior = list(query.filter(sequence__lte=record.sequence).order_by("-sequence")[: max(1, size // 2)])
        later = list(query.filter(sequence__gt=record.sequence).order_by("sequence")[: size - len(prior)])
        rows = list(reversed(prior)) + later
        return message_window(rows, scope, render, query, True)
    order = ("sequence",) if newer else ("-sequence",) if messages else ("-created_at", "-id")
    rows = list(query.order_by(*order)[: size + 1])
    more = len(rows) > size
    rows = rows[:size]
    if messages:
        rows.sort(key=lambda row: row.sequence)
        return message_window(rows, scope, render, query, bool(raw or anchor))
    next_value = {"at": rows[-1].created_at.isoformat(), "id": str(rows[-1].pk)} if rows else None
    return {
        "items": [render(row) for row in rows],
        "next_cursor": cursor(next_value, scope) if more else None,
    }


def message_window(rows, scope, render, query, window):
    # Probe the original channel, not an already cursor-filtered queryset.
    all_rows = Message.objects.filter(channel=rows[0].channel) if rows else query.none()
    older = rows and all_rows.filter(sequence__lt=rows[0].sequence).exists()
    newer = rows and window and all_rows.filter(sequence__gt=rows[-1].sequence).exists()
    return {
        "items": [render(row) for row in rows],
        "next_cursor": cursor({"sequence": rows[0].sequence}, scope) if older else None,
        "newer_cursor": cursor({"sequence": rows[-1].sequence, "newer": True}, scope) if newer else None,
    }
