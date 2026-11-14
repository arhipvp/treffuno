from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.http import DomainError
from discussions import services as chat
from events import services as events
from events.models import Invitation, InvitationToken, Membership
from finances import access as finance
from finances.models import ExpenseShare, TransferCorrection
from preparation import core as prep
from preparation.models import TaskAssignment

from .models import DEFAULT_EMAIL, GROUPS, Preferences, Suppression

CATEGORY = {
    "invitation": "invitations",
    "seat_offer": "invitations",
    "application_decision": "invitations",
    "task_assignment": "tasks",
    "task_due": "task_reminders",
    "task_overdue": "task_reminders",
    "message": "chat",
    "comment": "chat",
    "important_event_change": "important_changes",
    "owner_deletion": "important_changes",
    "export_ready": "important_changes",
    "expense_approval": "finance",
    "transfer_confirmation": "finance",
}
INVITATION_KINDS = ("invitation", "seat_offer")


def channels(preferences):
    stored = preferences.channels if preferences else {}
    return [
        {
            "type_group": group,
            "in_app": stored.get(group, {}).get("in_app", group not in {"calendar", "digest"}),
            "email": stored.get(group, {}).get("email", group in DEFAULT_EMAIL),
        }
        for group in GROUPS
    ]


def enabled(account_id, group, channel, event_id=None):
    preferences = Preferences.objects.filter(account_id=account_id).first()
    if event_id and preferences and preferences.muted.filter(pk=event_id).exists():
        return False
    return next(row[channel] for row in channels(preferences) if row["type_group"] == group)


def preference_filter(account_id, channel):
    preferences = Preferences.objects.filter(account_id=account_id).first()
    muted = set(preferences.muted.values_list("pk", flat=True)) if preferences else set()
    kinds = {row["type_group"] for row in channels(preferences) if row[channel]}
    return muted, kinds


def lock_email(email_key):
    # All event and global unsubscribe scopes for this address share a delivery lock.
    lock_key = int.from_bytes(bytes.fromhex(email_key[:16]), "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_key])


def suppressed(email_key, group, event_id=None, organizer_id=None, optional=True):
    rules = Q(scope="all")
    if optional:
        rules |= Q(scope="global_optional")
        if group == "invitations":
            rules |= Q(scope="global_invites")
        if event_id:
            rules |= Q(scope="event", target_id=event_id)
        if organizer_id:
            rules |= Q(scope="organizer", target_id=organizer_id)
    return Suppression.objects.filter(rules, email_key=email_key).exists()


def notice_path(notice, user):
    event, key, kind = notice.event, notice.subject_id, notice.kind
    if kind == "export_ready":
        from data_rights.models import ExportJob

        if ExportJob.objects.filter(
            pk=key, requester=user, state="ready", expires_at__gt=timezone.now()
        ).exists():
            return "account/privacy"
        return None
    if event is None or event.lifecycle == "deleting":
        return None
    home = f"events/{event.pk}"
    try:
        if kind in INVITATION_KINDS:
            invitation = (
                Invitation.objects.filter(
                    pk=key, event=event, member__account=user, state="active", expires_at__gt=timezone.now()
                )
                .select_related("member")
                .first()
            )
            if (
                not invitation
                or events.blocked(user.pk, invitation.invited_by_id)
                or events.blocked(user.pk, event.owner_id)
            ):
                return None
            if kind == "seat_offer" and invitation.member.state != "offered":
                return None
            return f"{home}/invitation/{invitation.pk}"
        if kind == "application_decision":
            member = Membership.objects.filter(pk=key, event=event, account=user).first()
            if not member or member.state not in {"accepted", "waitlisted", "offered", "declined"}:
                return None
            return home if events.permissions(event, member).get("event.view") else "events"
        if kind.startswith("task_"):
            prep.read(event, user, "tasks")
            assignment = (
                TaskAssignment.objects.filter(
                    pk=key,
                    member__account=user,
                    task__event=event,
                    task__deleted=False,
                    state__in=["accepted", "proposed"],
                    task__state__in=["open", "in_progress"],
                )
                .select_related("task")
                .first()
            )
            if not assignment or not event.modules.get("tasks"):
                return None
            if kind != "task_assignment":
                if (
                    assignment.state != "accepted"
                    or not assignment.task.due_at
                    or assignment.task.priority != "high"
                    or notice.subject_revision != assignment.task.due_at.isoformat()
                ):
                    return None
            return f"{home}/preparation/tasks/{assignment.task_id}"
        if kind in {"message", "comment"}:
            value = chat.text_record(event, user, kind, key)
            if value.deleted:
                return None
            if kind == "message":
                return f"{home}/chat/{value.channel_id}"
            if value.parent_type == "task":
                return f"{home}/preparation/tasks/{value.parent_id}"
            return f"{home}/costs/{value.parent_id}"
        if kind == "expense_approval":
            item = finance.read_cost(event, user, key)
            member = finance.membership(event, user)
            revision = item.active_expense_revision
            if not revision or str(revision.pk) != notice.subject_revision or revision.is_void:
                return None
            pending = (
                revision.payer_id == member.pk
                if revision.payer_state == "pending"
                else (
                    ExpenseShare.objects.filter(
                        expense_revision=revision, member=member, state="pending", amount_cents__gt=0
                    ).exists()
                )
            )
            return f"account/finances/{event.pk}/costs/{key}" if pending else None
        if kind == "transfer_confirmation":
            transfer = finance.read_transfer(event, user, key, personal_only=True)
            member = finance.membership(event, user)
            if (transfer.state == "pending" and transfer.receiver_id == member.pk) or (
                transfer.state == "confirmed"
                and TransferCorrection.objects.filter(
                    transfer=transfer, state="pending", pk=notice.subject_revision
                )
                .exclude(requested_by=member)
                .exists()
            ):
                return f"account/finances/{event.pk}/transfers/{key}"
            return None
        events.authorize(event, user)
        return home
    except DomainError:
        return None


def account_ready(account):
    return account.is_active and account.state == "active" and account.email_verified_at is not None


def guest_receipts():
    return InvitationToken.objects.filter(
        purpose="guest_receipt",
        expires_at__gt=timezone.now(),
        used_at__isnull=True,
        invitation__state="responded",
        invitation__member__account=None,
        invitation__member__state__in=["accepted", "waitlisted", "offered"],
    ).exclude(invitation__event__lifecycle="deleting")


def valid_confirmation(delivery, guest, event):
    return (
        guest is not None
        and not guest.verified_at
        and not guest.revoked_at
        and event is not None
        and event.lifecycle == "planning"
        and delivery.guest_receipt_id is not None
        and guest_receipts()
        .filter(pk=delivery.guest_receipt_id, invitation__event=event, invitation__member_id=guest.member_id)
        .exists()
    )


def apply_suppression(email_key, scope, target_id, reason):
    Suppression.objects.get_or_create(
        email_key=email_key, scope=scope, target_id=target_id, defaults={"reason": reason}
    )


def mail_feedback(email_key, reason):
    scopes = {"hard_bounce": "all", "complaint": "global_optional"}
    with transaction.atomic():
        lock_email(email_key)
        apply_suppression(email_key, scopes[reason], None, reason)
