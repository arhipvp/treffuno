import hmac
from datetime import timedelta

from django.contrib.sessions.models import Session
from django.utils import timezone

from accounts.http import DomainError
from accounts.models import Account, LoginSession
from events import services as d
from events.models import Event
from preparation import core as p

from .models import SyncState


def session_user(key):
    if not key:
        return None
    now = timezone.now()
    row = Session.objects.filter(session_key=key, expire_date__gt=now).first()
    if not row:
        return None
    data = row.get_decoded()
    try:
        user = Account.objects.filter(
            pk=data.get("_auth_user_id"), is_active=True, state="active", email_verified_at__isnull=False
        ).first()
    except (ValueError, TypeError):
        return None
    if not user or not hmac.compare_digest(data.get("_auth_user_hash", ""), user.get_session_auth_hash()):
        return None
    if not LoginSession.objects.filter(
        account=user,
        session_key=key,
        revoked_at__isnull=True,
        expires_at__gt=now,
        last_seen_at__gt=now - timedelta(days=14),
    ).exists():
        return None
    return user


def subscription(user, scope, identifier):
    from discussions.models import Channel
    from discussions.services import channel

    if scope == "self":
        if identifier != user.pk:
            raise DomainError("ACCESS_DENIED", 403)
        state = SyncState.objects.filter(scope="self", resource_id=user.pk).first()
        return {"event_id": None, "revision": state.revision if state else 0}
    if scope == "event":
        event = Event.objects.filter(pk=identifier).first()
        if not event:
            raise DomainError("ACCESS_DENIED", 403)
        d.authorize(event, user)
    elif scope == "channel":
        value = Channel.objects.select_related("event").filter(pk=identifier).first()
        if not value:
            raise DomainError("ACCESS_DENIED", 403)
        event = value.event
        channel(event, user, identifier)
    else:
        raise DomainError("SCOPE_UNSUPPORTED", 422)
    state = SyncState.objects.filter(scope="event", resource_id=event.pk).first()
    return {"event_id": str(event.pk), "revision": state.revision if state else 0}


def visible(user, resource_type, resource_id, event_id, channel_id=None):
    from discussions.models import Comment, Message
    from discussions.services import channel, parent

    event = Event.objects.filter(pk=event_id).first()
    if not event:
        return False
    try:
        d.authorize(event, user)
        if resource_type == "event":
            return True
        if resource_type == "channel":
            channel(event, user, resource_id)
            return channel_id is None or str(channel_id) == str(resource_id)
        if resource_type == "message":
            item = Message.objects.filter(pk=resource_id, channel__event=event).first()
            if not item:
                return False
            channel(event, user, item.channel_id)
            return channel_id is None or str(channel_id) == str(item.channel_id)
        if resource_type == "comment":
            item = Comment.objects.filter(pk=resource_id, event=event).first()
            if not item:
                return False
            parent(event, user, item.parent_type, item.parent_id)
            return channel_id is None
        if resource_type in {"cost_item", "expense_group", "transfer"}:
            from finances import access as f
            from finances.models import CostItem, Transfer

            member = f.membership(event, user)
            scope = f.require_workspace(event, member)
            if channel_id is not None:
                return False
            if resource_type == "cost_item":
                item = CostItem.objects.filter(event=event, pk=resource_id).first()
                return bool(item and (scope == "all" or f.related_to_current_cost(item, member)))
            if resource_type == "transfer":
                transfers = Transfer.objects.filter(event=event, pk=resource_id)
                return (transfers if scope == "all" else f.own_transfers(transfers, member)).exists()
            if scope == "all":
                return True
            return f.visible_groups(event, member, scope).filter(pk=resource_id).exists()
        modules = {"program_item": None, "task": "tasks", "poll": "polls", "bring_item": "bring"}
        if resource_type in modules:
            from preparation.models import BringItem, Poll, ProgramItem, Task

            model = {"program_item": ProgramItem, "task": Task, "poll": Poll, "bring_item": BringItem}[
                resource_type
            ]
            if not model.objects.filter(pk=resource_id, event=event).exists():
                return False
            p.read(event, user, modules[resource_type])
            return channel_id is None
    except DomainError:
        return False
    return False
