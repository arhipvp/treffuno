from datetime import timedelta
from pathlib import Path, PurePath
from tempfile import TemporaryDirectory

from billiard.exceptions import SoftTimeLimitExceeded
from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.http import DomainError
from events import services as events

from . import services, storage
from .models import Attachment
from .validation import FORMATS, InvalidFile, ScannerUnavailable, validate


def next_item():
    now = timezone.now()
    with transaction.atomic():
        item = (
            Attachment.objects.select_for_update(skip_locked=True)
            .filter(Q(lease_until=None) | Q(lease_until__lt=now))
            .filter(
                Q(state__in=["quarantined", "deleting"], retry_at__lte=now)
                | Q(state="ready", source_bytes__gt=0)
                | Q(
                    expires_at__lte=now,
                    bound_at=None,
                    state__in=[
                        "reserved",
                        "uploaded",
                        "quarantined",
                        "ready",
                        "rejected",
                    ],
                )
            )
            .order_by("created_at", "pk")
            .first()
        )
        if item:
            item.lease_until = now + timedelta(seconds=45)
            if item.expires_at and item.expires_at <= now:
                item.state = "deleting"
                item.retry_at = now
            if item.state == "quarantined":
                item.failures += 1
            item.save(update_fields=["lease_until", "state", "retry_at", "failures"])
        return item


def finish(item, state, failure="", retained=0):
    item.state = state
    item.failure = failure
    item.allocated_bytes = retained
    item.lease_until = None
    item.retry_at = None
    if state in {"deleted", "rejected"}:
        item.source_bytes = 0
    events.save(item)
    from realtime.events import record_self

    record_self(item.uploader_id)


@shared_task(queue="media", soft_time_limit=27, time_limit=30)
def process_media():
    item = next_item()
    if not item:
        return False
    try:
        if item.state == "deleting":
            with transaction.atomic():
                current = Attachment.objects.select_for_update().get(pk=item.pk)
                storage.purge(current)
                current.display_name = ""
                current.sha256 = ""
                finish(current, "deleted")
                services.wake()
            return True
        if item.state == "ready":
            with transaction.atomic():
                current = Attachment.objects.select_for_update().get(pk=item.pk)
                if current.state == "ready" and current.lease_until == item.lease_until:
                    storage.blob(current, "quarantine").unlink(missing_ok=True)
                    current.allocated_bytes -= current.source_bytes
                    current.source_bytes = 0
                    current.lease_until = None
                    current.save(update_fields=["allocated_bytes", "source_bytes", "lease_until"])
                services.wake()
            return True

        with TemporaryDirectory() as directory:
            if item.failures > 3:
                raise InvalidFile("PROCESSING_FAILED")
            source = storage.blob(item, "quarantine")
            output = Path(directory, "ready")
            thumb = Path(directory, "thumbnail")
            fmt = FORMATS[PurePath(item.display_name).suffix.lower()[1:]][1]
            validate(source, fmt, output, thumb)
            with transaction.atomic():
                current = Attachment.objects.select_for_update().get(pk=item.pk)
                if current.state != "quarantined" or current.lease_until != item.lease_until:
                    return False
                if current.is_image:
                    size = output.stat().st_size + thumb.stat().st_size
                    storage.check_capacity(current, current.allocated_bytes + size)
                    storage.publish(output, storage.blob(current, "ready"))
                    storage.publish(thumb, storage.blob(current, "derivatives"))
                    current.mime = "image/webp"
                    current.byte_size = output.stat().st_size
                    current.display_name = PurePath(current.display_name).stem + ".webp"
                else:
                    size = current.byte_size
                    storage.check_capacity(current, 2 * size)
                    storage.publish(source, storage.blob(current, "ready"))
                current.source_bytes = current.allocated_bytes
                finish(current, "ready", retained=size + current.source_bytes)
    except ScannerUnavailable:
        Attachment.objects.filter(pk=item.pk, state="quarantined", lease_until=item.lease_until).update(
            retry_at=timezone.now() + timedelta(seconds=20),
            lease_until=None,
            failures=0,
        )
    except (InvalidFile, SoftTimeLimitExceeded, DomainError, OSError) as error:
        with transaction.atomic():
            current = Attachment.objects.select_for_update().get(pk=item.pk)
            if current.state == "quarantined" and current.lease_until == item.lease_until:
                storage.purge(current)
                failure = (
                    str(error)
                    if isinstance(error, InvalidFile)
                    else getattr(error, "code", "PROCESSING_FAILED")
                )
                finish(current, "rejected", failure)
    services.wake()
    return True
