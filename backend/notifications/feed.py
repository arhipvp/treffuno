import re
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from events.models import Invitation, Membership
from preparation.models import TaskAssignment
from realtime.events import record_self, record_self_many

from . import policy
from .models import Delivery, GuestSubscription, Notice

MENTION = re.compile(r"(?<![\w.@+-])@([a-z0-9_]{3,30})(?![\w])")


def enqueue(key, kind, **values):
    from .tasks import deliver

    values.setdefault("next_attempt_at", timezone.now())
    row, created = Delivery.objects.get_or_create(key=key, defaults={"kind": kind, **values})
    if not created and row.state in {"suppressed", "superseded"} and kind == "calendar_publish":
        row.state = "pending"
        row.next_attempt_at = values["next_attempt_at"]
        row.save(update_fields=["state", "next_attempt_at"])
        created = True
    if created:

        def wake():
            try:
                deliver.delay()
            except Exception:
                pass  # Beat also discovers the durable delivery.

        if row.next_attempt_at <= timezone.now():
            transaction.on_commit(wake)
    return row


def notify(event, recipient, kind, subject, revision, organizer_id=None):
    if not recipient or not policy.account_ready(recipient):
        return
    group = policy.CATEGORY[kind]
    if not any(policy.enabled(recipient.pk, group, channel, event.pk) for channel in ("in_app", "email")):
        return
    notice, created = Notice.objects.get_or_create(
        recipient=recipient,
        event=event,
        kind=kind,
        subject_id=subject,
        subject_revision=str(revision),
    )
    if not created or not policy.notice_path(notice, recipient):
        return
    if policy.enabled(recipient.pk, group, "in_app", event.pk):
        record_self(recipient.pk)
    if policy.enabled(recipient.pk, group, "email", event.pk) and not policy.suppressed(
        recipient.email_key, group, event.pk, organizer_id or event.owner_id
    ):
        enqueue(
            f"notice:{notice.pk}",
            "notice",
            account=recipient,
            event_id=event.pk,
            notice=notice,
            email_key=recipient.email_key,
            organizer_id=organizer_id or event.owner_id,
            next_attempt_at=timezone.now()
            + timedelta(
                minutes=5
                if kind == "important_event_change" and event.lifecycle not in {"cancelled", "deleting"}
                else 0
            ),
        )


def event_change(event, actor, action, reference):
    from . import calendar

    if action in {
        "event.updated",
        "event.rescheduled",
        "poll.applied",
        "cancelEvent",
        "reopenEvent",
        "event.settings_updated",
        "event.delete_requested",
        "openPlanning",
    }:
        changed = calendar.refresh(event)
        if changed and action not in {"openPlanning", "event.settings_updated"}:
            members = (
                event.memberships.filter(state="accepted", account_id__isnull=False)
                .select_related("account")
                .order_by("account_id")
            )
            for member in members:
                if member.account_id != getattr(actor, "pk", None):
                    notify(event, member.account, "important_event_change", event.pk, changed.sequence)
            for guest in GuestSubscription.objects.filter(
                event_id=event.pk,
                verified_at__isnull=False,
                revoked_at__isnull=True,
                important_changes=True,
                member_id__in=event.memberships.filter(state="accepted", account=None).values("pk"),
            ):
                enqueue(
                    f"guest-change:{guest.pk}:{changed.sequence}",
                    "guest_change",
                    guest=guest,
                    email_key=guest.email_key,
                    event_id=event.pk,
                    organizer_id=event.owner_id,
                    revision=changed.sequence,
                    next_attempt_at=timezone.now()
                    + timedelta(minutes=0 if event.lifecycle == "cancelled" else 5),
                )
    elif action in {
        "respondRsvp",
        "acceptSeatOffer",
        "share.joined",
        "guest.responded",
        "guest.claimed",
        "leaveEvent",
        "removeMember",
        "approveApplication",
        "rejectApplication",
        "event.roles_updated",
    }:
        calendar.refresh_recipients(event)

    if action == "createInvitation":
        invite = (
            Invitation.objects.filter(pk=reference, event=event).select_related("member__account").first()
        )
        if invite:
            notify(
                event, invite.member.account, "invitation", invite.pk, invite.revision, invite.invited_by_id
            )
    elif action in {"seat.offered", "approveApplication", "rejectApplication"}:
        member = Membership.objects.filter(pk=reference, event=event).select_related("account").first()
        if not member or not member.account_id:
            return
        if action == "seat.offered":
            invite = (
                member.invitations.filter(purpose="seat_offer", state="active")
                .order_by("-created_at")
                .first()
            )
            if invite:
                notify(event, member.account, "seat_offer", invite.pk, invite.revision)
        else:
            notify(event, member.account, "application_decision", member.pk, member.revision)
    elif action == "task.assigned":
        row = (
            TaskAssignment.objects.filter(task_id=reference, state__in=["proposed", "accepted"])
            .select_related("member__account")
            .first()
        )
        if row and row.member.account_id != getattr(actor, "pk", None):
            notify(event, row.member.account, "task_assignment", row.pk, row.revision)


def discussion(event, actor, value, kind):
    names = set(MENTION.findall(value.body))
    replied = value.reply_to.author_id if kind == "message" and value.reply_to_id else None
    if kind == "comment":
        parent = value.task if value.task_id else value.cost_item
        replied = parent.author_id if parent else None
    if not names and not replied:
        return
    recipients = (
        event.memberships.filter(state="accepted")
        .filter(Q(account__nickname__in=names) | Q(pk=replied))
        .exclude(account_id=actor.pk)
        .select_related("account")
        .order_by("account_id")
    )
    for member in recipients:
        notify(event, member.account, kind, value.pk, value.revision)


def discussion_deleted(event, target, kind):
    recipients = Notice.objects.filter(event=event, subject_id=target.pk, kind=kind).values_list(
        "recipient_id", flat=True
    )
    record_self_many(recipients)


def financial(event, resource, target):
    if resource == "cost_item":
        revision = target.active_expense_revision
        if not revision or revision.is_void:
            return
        if revision.payer_state == "pending":
            recipients = [revision.payer.account]
        else:
            recipients = [
                share.member.account
                for share in revision.shares.filter(state="pending", amount_cents__gt=0)
                .select_related("member__account")
                .order_by("member__account_id")
            ]
        for recipient in recipients:
            notify(event, recipient, "expense_approval", target.pk, revision.pk)
    elif resource == "transfer":
        if target.state == "pending":
            notify(event, target.receiver.account, "transfer_confirmation", target.pk, target.pk)
        elif target.state == "confirmed":
            correction = target.corrections.filter(state="pending").first()
            if correction:
                other = target.receiver if correction.requested_by_id == target.sender_id else target.sender
                notify(event, other.account, "transfer_confirmation", target.pk, correction.pk)


def due_tasks(now):
    rows = TaskAssignment.objects.filter(
        state="accepted",
        task__due_at__gt=now - timedelta(days=1),
        task__due_at__lte=now + timedelta(days=1),
        task__priority="high",
        task__deleted=False,
        task__state__in=["open", "in_progress"],
        task__event__lifecycle="planning",
        task__event__modules__tasks=True,
        member__state="accepted",
        created_at__lt=now,
    ).select_related("task__event", "member__account")
    for row in rows.iterator(chunk_size=100):
        if row.task.due_at <= row.created_at:
            continue
        kind = "task_due" if row.task.due_at > now else "task_overdue"
        with transaction.atomic():
            notify(row.task.event, row.member.account, kind, row.pk, row.task.due_at.isoformat())
