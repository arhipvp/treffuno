from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.http import DomainError

from . import deletion, exporting
from .models import DeletionRequest, ExportJob


def wake():
    try:
        maintain.delay()
    except Exception:
        # The persisted job will also be discovered by Beat.
        pass


def pick():
    now = timezone.now()
    with transaction.atomic():
        row = (
            ExportJob.objects.select_for_update(skip_locked=True)
            .filter(
                Q(state="pending", next_attempt_at__lte=now) | Q(state="running", lease_until__lt=now),
                requester__isnull=False,
            )
            .order_by("next_attempt_at", "pk")
            .first()
        )
        if row:
            row.state = "running"
            row.attempts += 1
            row.lease_until = now + timedelta(minutes=4)
            row.save(update_fields=["state", "attempts", "lease_until"])
        return row


@shared_task(queue="data_rights", soft_time_limit=150, time_limit=180)
def maintain():
    now = timezone.now()
    DeletionRequest.objects.filter(completed_at__lt=now - timedelta(days=35)).delete()
    ExportJob.objects.filter(
        state__in=("expired", "failed"), purge_at=None, created_at__lt=now - timedelta(days=30)
    ).delete()
    for row in DeletionRequest.objects.filter(completed_at=None, grace_until__lte=now).order_by("due_at")[
        :25
    ]:
        deletion.purge_account(row)
    for row in ExportJob.objects.filter(
        Q(purge_at__lte=now) | Q(state="failed", purge_at=None) | Q(requester__isnull=True)
    ).order_by("created_at")[:50]:
        exporting.path(row).unlink(missing_ok=True)
        exporting.path(row, partial=True).unlink(missing_ok=True)
        if row.requester_id is None:
            row.delete()
        else:
            ExportJob.objects.filter(pk=row.pk).update(
                state="expired" if row.state == "ready" else row.state,
                purge_at=None,
            )
    row = pick()
    if not row:
        return
    try:
        exporting.generate(row)
    except DomainError as exc:
        ExportJob.objects.filter(pk=row.pk, state="running").update(
            state="failed",
            failure=exc.code,
            lease_until=None,
            purge_at=now,
        )
    except OSError:
        ExportJob.objects.filter(pk=row.pk, state="running").update(
            state="failed" if row.attempts >= 3 else "pending",
            failure="EXPORT_STORAGE_ERROR",
            next_attempt_at=timezone.now() + timedelta(minutes=1),
            lease_until=None,
            purge_at=now,
        )
