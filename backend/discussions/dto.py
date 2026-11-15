from accounts.http import DomainError
from events import services as d

from . import services as s


def context(event, user):
    key = "_discussion_" + str(user.pk)
    if not hasattr(event, key):
        member = s.p.member(event, user)
        setattr(event, key, (member, d.permissions(event, member)))
    return getattr(event, key)


def author(item, user):
    event = item.event
    _, rights = context(event, user)
    own = s.own(item, user)
    former = (
        not item.author
        or item.author.state != "accepted"
        or not item.author.account_id
        or item.author.account.state != "active"
    )
    visible = own or (rights.get("members.view") and not former)
    return {
        "author_member_id": item.author_id if visible else None,
        "author_name": item.author.account.display_name
        if visible and item.author and item.author.account
        else "",
        "author_is_self": own,
        "author_former": former,
    }


def mutable(event, user):
    _, rights = context(event, user)
    return bool(
        event.lifecycle in {"draft", "planning", "completed"}
        and event.modules.get("discussions")
        and rights.get("event.view")
    )


def channel(item, user):
    _, rights = context(item.event, user)
    actions = []
    if mutable(item.event, user):
        if item.state == "open" and rights.get("discussions.write"):
            actions.append("send")
        if rights.get("discussions.moderate") or (
            item.kind == "topic" and s.own(item, user) and rights.get("discussions.write")
        ):
            actions.append("edit")
    return {
        "id": item.pk,
        "revision": item.revision,
        "etag": d.tag(item),
        "kind": item.kind,
        "title": item.title,
        "state": item.state,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "allowed_actions": actions,
        "unread_count": s.unread(item, user),
        **author(item, user),
    }


def text(item, user):
    from materials.access import refs

    from .models import Message

    is_message = isinstance(item, Message)
    event = item.event
    _, rights = context(event, user)
    actions = []
    mutable_parent = mutable(event, user) and (is_message or event.modules.get(item.parent_module))
    writable = (
        mutable_parent
        and rights.get("discussions.write")
        and (not is_message or item.channel.state == "open")
    )
    if not item.deleted:
        if writable and s.own(item, user):
            actions += ["edit", "delete"]
        elif mutable_parent and rights.get("discussions.moderate"):
            actions.append("delete")
    value = {
        "id": item.pk,
        "revision": item.revision,
        "etag": d.tag(item),
        "body": "" if item.deleted else item.body,
        "attachments": [] if item.deleted else refs("message" if is_message else "comment", item.pk, user),
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "edited_at": item.edited_at,
        "deleted": item.deleted,
        "allowed_actions": actions,
        **author(item, user),
    }
    if is_message:
        reply = item.reply_to
        value.update(
            channel_id=item.channel_id,
            position=item.sequence,
            reply_to_id=item.reply_to_id,
            reply_preview={
                "id": reply.pk,
                "body": "" if reply.deleted else reply.body[:240],
                "deleted": reply.deleted,
                **author(reply, user),
            }
            if reply
            else None,
        )
    else:
        value.update(parent_type=item.parent_type, parent_id=item.parent_id)
    return value


# Unknown actions are deliberately excluded. These families contain metadata only.
EVENT_ACTIONS = {
    "event.created",
    "event.updated",
    "event.settings_updated",
    "event.roles_updated",
    "event.delete_requested",
    "openPlanning",
    "completeEvent",
    "archiveEvent",
    "reopenEvent",
    "cancelEvent",
    "event.rescheduled",
    "setVisibility",
    "createOwnershipOffer",
    "revokeOwnershipOffer",
    "acceptOwnership",
}
PRIVATE_ACTIONS = {
    "createInvitation",
    "revokeInvitation",
    "rotateInvitation",
    "createShareLink",
    "rotateShareLink",
}
MEMBER_ACTIONS = {
    "updateMemberRole",
    "removeMember",
    "respondRsvp",
    "leaveEvent",
    "approveApplication",
    "rejectApplication",
    "offerWaitlist",
    "acceptSeatOffer",
    "reorderWaitlist",
    "resumeWaitlist",
    "guest.responded",
    "guest.claimed",
    "share.joined",
    "seat.offered",
    "seat.expired",
}


CONTENT_ACTIONS = {
    "task.created",
    "task.updated",
    "task.deleted",
    "task.reopened",
    "task.assigned",
    "task.assignment_responded",
    "task.assignment_released",
    "task.member_left",
    "program.created",
    "program.updated",
    "program.deleted",
    "program.reordered",
    "poll.created",
    "poll.updated",
    "poll.deleted",
    "poll.opened",
    "poll.closed",
    "poll.decided",
    "poll.applied",
    "poll.voted",
    "poll.member_left",
    "bring.created",
    "bring.updated",
    "bring.deleted",
    "bring.claimed",
    "bring.released",
    "bring.fulfillment_corrected",
    "bring.member_left",
    "channel.created",
    "channel.updated",
    "message.created",
    "message.edited",
    "message.deleted",
    "comment.created",
    "comment.edited",
    "comment.deleted",
}

FINANCE_ACTIONS = {
    "expense_group.created",
    "expense_group.updated",
    "expense_group.deleted",
    "cost_item.created",
    "cost_item.updated",
    "cost_item.deleted",
    "cost_item.paid",
    "cost_item.revised",
    "cost_item.voided",
    "cost_item.payer_confirmed",
    "cost_item.share_responded",
    "transfer.created",
    "transfer.submitTransfer",
    "transfer.respondTransfer",
    "transfer.cancelTransfer",
    "transfer.requestTransferCorrection",
    "transfer.respondTransferCorrection",
}


def history(row, event, user):
    member, rights = context(event, user)
    if row.action not in CONTENT_ACTIONS | EVENT_ACTIONS | PRIVATE_ACTIONS | MEMBER_ACTIONS | FINANCE_ACTIONS:
        return None
    kind = row.action.split(".", 1)[0]
    link = None
    try:
        if kind in {"task", "program", "poll", "bring"}:
            module = {"task": "tasks", "program": None, "poll": "polls", "bring": "bring"}[kind]
            s.p.read(event, user, module)
            section = {"task": "tasks", "program": "program", "poll": "polls", "bring": "bring"}[kind]
            link = f"events/{event.pk}/preparation/{section}"
        elif kind in {"channel", "message", "comment"}:
            s.read(event, user)
            if kind == "comment":
                record = s.text_record(event, user, kind, row.reference)
                segment = "preparation/tasks" if record.task_id else "costs"
                link = f"events/{event.pk}/{segment}/{record.parent_id}"
            elif kind == "message":
                record = s.text_record(event, user, kind, row.reference)
                link = f"events/{event.pk}/chat/{record.channel_id}"
            else:
                s.channel(event, user, row.reference)
                link = f"events/{event.pk}/chat/{row.reference}"
        elif row.action in FINANCE_ACTIONS:
            from finances import access as finance

            scope = finance.require_workspace(event, member)
            if kind == "cost_item":
                finance.read_cost(event, user, row.reference, workspace_only=True)
                link = f"events/{event.pk}/costs/{row.reference}"
            elif kind == "transfer":
                finance.read_transfer(event, user, row.reference)
                link = f"events/{event.pk}/transfers/{row.reference}"
            elif scope == "all":
                link = f"events/{event.pk}/costs"
        elif row.action in EVENT_ACTIONS:
            link = f"events/{event.pk}"
        elif row.action in PRIVATE_ACTIONS and rights.get("members.invite"):
            link = f"events/{event.pk}/invitations"
        elif row.action in MEMBER_ACTIONS:
            if rights.get("members.view"):
                link = f"events/{event.pk}/people"
            elif row.reference == member.pk:
                link = f"events/{event.pk}"
        else:
            return None
    except DomainError:
        return None
    if not link:
        return None
    visible = row.actor_id == user.pk or bool(rights.get("members.view"))
    return {
        "id": row.pk,
        "action": row.action,
        "created_at": row.created_at,
        "actor_id": row.actor_id if visible else None,
        "actor_name": row.actor.display_name if visible and row.actor else "",
        "actor_is_self": row.actor_id == user.pk,
        "path": link,
    }
