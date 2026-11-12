from datetime import timedelta

from asgiref.sync import async_to_sync
from celery import shared_task
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import Account

from .events import clock
from .models import RealtimeOutbox


def event_group(identifier):
    return "event." + str(identifier).replace("-", "")


def self_group(identifier):
    return "account." + str(identifier).replace("-", "")


@shared_task(queue="realtime")
def publish_pending():
    published = 0
    layer = get_channel_layer()
    for _ in range(100):
        now = timezone.now()
        with transaction.atomic():
            row = (
                RealtimeOutbox.objects.select_for_update(skip_locked=True)
                .filter(published_at__isnull=True, next_attempt_at__lte=now)
                .filter(Q(lease_until=None) | Q(lease_until__lt=now))
                .order_by("id")
                .first()
            )
            if not row:
                break
            row.attempts += 1
            row.lease_until = now + timedelta(seconds=30)
            row.save(update_fields=["attempts", "lease_until"])
        try:
            payload = {
                "type": "resource_changed",
                "event_id": str(row.event_id) if row.event_id else None,
                "resource_type": row.resource_type,
                "resource_id": str(row.resource_id),
                "revision": row.revision,
                "event_key": str(row.event_key),
            }
            if row.event_id:
                async_to_sync(layer.group_send)(
                    event_group(row.event_id), {"type": "invalidate", "payload": payload}
                )
            for recipient in row.recipient_ids:
                if not Account.objects.filter(pk=recipient, is_active=True).exists():
                    continue
                if row.event_id:
                    with transaction.atomic():
                        revision = clock("self", recipient)
                    personal = {
                        **payload,
                        "event_id": None,
                        "resource_type": "self",
                        "resource_id": recipient,
                        "revision": revision,
                    }
                else:
                    personal = payload
                async_to_sync(layer.group_send)(
                    self_group(recipient), {"type": "invalidate", "payload": personal}
                )
        except Exception:
            RealtimeOutbox.objects.filter(pk=row.pk, published_at__isnull=True).update(
                lease_until=None,
                next_attempt_at=timezone.now() + timedelta(seconds=min(60, 2 ** min(row.attempts, 5))),
            )
            break
        else:
            RealtimeOutbox.objects.filter(pk=row.pk).update(published_at=timezone.now(), lease_until=None)
            published += 1
    RealtimeOutbox.objects.filter(published_at__lt=timezone.now() - timedelta(hours=24)).delete()
    return {"published": published}
