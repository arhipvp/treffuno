from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (
    Event,
    EventOutbox,
    GuestBrowser,
    GuestReplay,
    InvitationToken,
    OwnershipOffer,
    WaitlistEntry,
)
from .services import maintain_places


@shared_task
def maintain_events():
    from preparation.models import Poll

    handled = 0
    # SQL is the source of pending work; broker failure cannot lose the intention.
    # Avoid locking idle rows: SELECT FOR UPDATE itself creates WAL on PostgreSQL.
    # Repeatedly sweeping an old event catalogue must not starve auth mail.
    now = timezone.now()
    ids = list(
        Event.objects.filter(
            Q(lifecycle="deleting")
            | Q(pk__in=EventOutbox.objects.filter(processed_at__isnull=True).values("event_id"))
            | Q(pk__in=OwnershipOffer.objects.filter(state="active", expires_at__lte=now).values("event_id"))
            | Q(
                pk__in=WaitlistEntry.objects.filter(
                    member__state="offered", offer_expires_at__lte=now
                ).values("member__event_id")
            )
            | Q(
                pk__in=Poll.objects.filter(state="open", deleted=False, closes_at__lte=now).values("event_id")
            )
        ).values_list("pk", flat=True)
    )
    for event_id in ids:
        with transaction.atomic():
            event = Event.objects.select_for_update(skip_locked=True).filter(pk=event_id).first()
            if not event:
                continue
            if event.lifecycle == "deleting":
                from materials.models import Attachment
                from materials.services import discard

                discard(Attachment.objects.filter(event_id=event.pk))
                event.delete()
            else:
                from preparation.lifecycle import expire_polls

                expire_polls(event)
                maintain_places(event)
                EventOutbox.objects.filter(event=event, processed_at__isnull=True).update(
                    processed_at=timezone.now()
                )
            handled += 1
    InvitationToken.objects.filter(expires_at__lt=timezone.now()).delete()
    GuestBrowser.objects.filter(expires_at__lt=timezone.now()).delete()
    GuestReplay.objects.filter(expires_at__lt=timezone.now()).delete()
    return {"handled": handled}
