import re
import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from accounts.models import Account, AuthToken, RequestReplay
from accounts.services import end_session, revoke_sessions
from discussions.models import Comment, Message
from events import services as events
from events.models import Event, Invitation, Membership, OwnershipOffer, WaitlistEntry
from finances.models import ExpenseRevision, ExpenseShare, Transfer, TransferCorrection
from materials.models import AlbumPhoto, Attachment
from materials.services import discard
from notifications.models import Delivery
from preparation.lifecycle import lock_preparation, participation_lost

from .exporting import path
from .models import DeletionRequest, ExportJob

PENDING = "deletion_pending"
OWNERSHIP_ROUTE = re.compile(r"/api/v1/events/[a-f0-9-]{36}/ownership")


def limited_route(request):
    url, method = request.path, request.method
    return (
        (url in {"/api/v1/me", "/api/v1/auth/csrf"} and method == "GET")
        or (url == "/api/v1/auth/logout" and method == "POST")
        or (url == "/api/v1/auth/login" and method == "POST")
        or (url == "/api/v1/me/deletion" and method in {"GET", "POST"})
        or ((url == "/api/v1/exports" or url.startswith("/api/v1/exports/")) and method in {"GET", "POST"})
        or (OWNERSHIP_ROUTE.fullmatch(url) and method in {"GET", "POST", "DELETE"})
    )


def available(user):
    return DeletionRequest.objects.filter(account_id=user.pk, grace_until__gt=timezone.now()).exists()


def status(user):
    row = DeletionRequest.objects.filter(account_id=user.pk).first()
    owned = []
    if row and row.grace_until > timezone.now():
        for event in Event.objects.filter(owner=user).exclude(lifecycle="deleting").order_by("pk"):
            candidates = (
                event.memberships.filter(
                    state="accepted",
                    account__state="active",
                    account__email_verified_at__isnull=False,
                )
                .exclude(account=user)
                .select_related("account")
                .order_by("pk")
            )
            offer = OwnershipOffer.objects.filter(
                event=event, state="active", expires_at__gt=timezone.now()
            ).first()
            owned.append(
                {
                    "id": event.pk,
                    "title": event.title,
                    "etag": events.tag(event),
                    "candidates": [{"id": item.pk, "name": item.account.display_name} for item in candidates],
                    "offer_id": offer.pk if offer else None,
                    "offer_expires_at": offer.expires_at if offer else None,
                }
            )
    return {
        "state": ("processing" if row.grace_until <= timezone.now() else "requested") if row else "active",
        "requested_at": row.requested_at if row else None,
        "grace_until": row.grace_until if row else None,
        "due_at": row.due_at if row else None,
        "owned_events": owned,
    }


def request_deletion(user, request):
    from measurement.services import revoke

    from .notices import deletion_requested

    now = timezone.now()
    row, created = DeletionRequest.objects.get_or_create(
        account_id=user.pk,
        defaults={
            "requested_at": now,
            "grace_until": now + timedelta(days=7),
            "due_at": now + timedelta(days=30),
        },
    )
    if created:
        revoke(user)
        user.state = PENDING
        user.discoverable = False
        user.is_staff = False
        user.revision += 1
        user.save(update_fields=["state", "discoverable", "is_staff", "revision"])
        revoke_sessions(user)
        AuthToken.objects.filter(account=user).delete()
        RequestReplay.objects.filter(account=user).delete()
        deletion_requested(user, row)
        end_session(request)
    return row


def redact_finances(event, member):
    revisions = ExpenseRevision.objects.filter(item__event=event)
    revisions.filter(payer=member, payer_state="pending").update(
        payer_state="withdrawn", revision=F("revision") + 1
    )
    revisions.filter(created_by_id=member.account_id).update(reason="", revision=F("revision") + 1)
    ExpenseShare.objects.filter(expense_revision__in=revisions, member=member).update(reason="")
    ExpenseShare.objects.filter(
        expense_revision__in=revisions,
        member=member,
        state__in=("pending", "disputed"),
    ).update(state="withdrawn", decision_basis="", revision=F("revision") + 1)
    entries = Transfer.objects.filter(event=event)
    related = entries.filter(Q(sender=member) | Q(receiver=member))
    related.filter(state__in=("draft", "pending")).update(state="cancelled", revision=F("revision") + 1)
    entries.filter(sender=member).update(note="")
    entries.filter(receiver=member).update(response_reason="")
    TransferCorrection.objects.filter(transfer__in=related, state="pending").update(
        state="rejected", revision=F("revision") + 1
    )
    TransferCorrection.objects.filter(transfer__in=related, requested_by=member).update(reason="")
    TransferCorrection.objects.filter(transfer__in=related, responded_by=member).update(response_reason="")


@transaction.atomic
def clean_event(event_id, account_id):
    event = Event.objects.select_for_update().filter(pk=event_id).first()
    if not event:
        return
    if event.owner_id == account_id:
        if event.lifecycle != "deleting":
            event.lifecycle = "deleting"
            event.deletion_requested_at = timezone.now()
            events.revoke_links(event)
            events.save(event)
            events.audit(event, None, "event.delete_requested")
        return
    member_id = event.memberships.filter(account_id=account_id).values_list("pk", flat=True).first()
    if member_id:
        lock_preparation(event, [member_id])
        member = Membership.objects.select_for_update().get(pk=member_id)
        if member.state == "accepted":
            participation_lost(event, member)
        for kind, model in (("message", Message), ("comment", Comment)):
            rows = model.objects.filter(author=member)
            discard(Attachment.objects.filter(binding_kind=kind, parent_id__in=rows.values("pk")))
            rows.update(body="", deleted=True, author=None, revision=F("revision") + 1)
        redact_finances(event, member)
        WaitlistEntry.objects.filter(member=member).delete()
        Invitation.objects.filter(member=member).delete()
        OwnershipOffer.objects.filter(candidate=member).delete()
        member.account = None
        member.state = "removed"
        member.role = "participant"
        member.guest_label = member.reason = member.response_source = ""
        member.rsvp = "none"
        member.accompanying_adults = member.accompanying_children = 0
        member.responded_at = None
        events.save(member)
    photos = AlbumPhoto.objects.filter(event=event, attachment__uploader_id=account_id)
    photos.update(deleted=True, caption="", captured_at=None, uploader=None, revision=F("revision") + 1)
    discard(Attachment.objects.filter(event_id=event_id, uploader_id=account_id))
    Invitation.objects.filter(event=event, invited_by_id=account_id).delete()
    OwnershipOffer.objects.filter(event=event, offered_by_id=account_id).delete()
    if event.lifecycle == "planning":
        events.maintain_places(event)
    events.save(event)
    events.audit(event, None, "removeMember", member_id)


def purge_account(row):
    from realtime.models import SyncState

    account_id = row.account_id
    relevant = (
        set(
            Event.objects.filter(Q(owner_id=account_id) | Q(memberships__account_id=account_id)).values_list(
                "pk", flat=True
            )
        )
        | set(Invitation.objects.filter(invited_by_id=account_id).values_list("event_id", flat=True))
        | set(OwnershipOffer.objects.filter(offered_by_id=account_id).values_list("event_id", flat=True))
        | set(
            Attachment.objects.filter(uploader_id=account_id)
            .exclude(state__in=["deleting", "deleted"])
            .exclude(event_id=None)
            .values_list("event_id", flat=True)
        )
    )
    for event_id in sorted(relevant):
        clean_event(event_id, account_id)
    if Event.objects.filter(owner_id=account_id).exists():
        return False
    with transaction.atomic():
        account = Account.objects.select_for_update().filter(pk=account_id).first()
        jobs = ExportJob.objects.select_for_update().filter(requester_id=account_id)
        for job in jobs:
            path(job).unlink(missing_ok=True)
            path(job, partial=True).unlink(missing_ok=True)
        jobs.delete()
        files = Attachment.objects.filter(uploader_id=account_id)
        discard(files)
        if account:
            revoke_sessions(account)
            account.delete()
        SyncState.objects.filter(scope="self", resource_id=account_id).delete()
        if not files.exclude(state="deleted").exists():
            files.update(uploader_id=uuid.UUID(int=0))
            DeletionRequest.objects.filter(pk=account_id).update(completed_at=timezone.now())
            return True
    return False


def restore_erasure(entries):
    from measurement.services import revoke

    # Apply the newer ledger before exposing a restored database to the gateway.
    for entry in entries:
        row, _ = DeletionRequest.objects.get_or_create(
            account_id=entry["account_id"],
            defaults={key: entry[key] for key in ("requested_at", "grace_until", "due_at")},
        )
        with transaction.atomic():
            account = Account.objects.select_for_update().filter(pk=row.pk).first()
            if account:
                revoke(account)
            if account and account.state != PENDING:
                account.state = PENDING
                account.discoverable = account.is_staff = False
                account.save(update_fields=["state", "discoverable", "is_staff"])
                revoke_sessions(account)
                AuthToken.objects.filter(account=account).delete()
                Delivery.objects.filter(account=account).delete()
            if entry.get("completed_at"):
                DeletionRequest.objects.filter(pk=row.pk).update(
                    grace_until=timezone.now(), completed_at=None
                )
