from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import Event, EventOutbox, GuestBrowser, GuestReplay, InvitationToken
from .services import maintain_places


@shared_task
def maintain_events():
    handled = 0
    # SQL is the source of pending work; broker failure cannot lose the intention.
    ids = list(Event.objects.filter(lifecycle__in=["planning", "deleting"]).values_list("pk", flat=True))
    for event_id in ids:
        with transaction.atomic():
            event = Event.objects.select_for_update(skip_locked=True).filter(pk=event_id).first()
            if not event:
                continue
            if event.lifecycle == "deleting":
                event.delete()
            else:
                maintain_places(event)
                EventOutbox.objects.filter(event=event, processed_at__isnull=True).update(
                    processed_at=timezone.now()
                )
            handled += 1
    InvitationToken.objects.filter(expires_at__lt=timezone.now()).delete()
    GuestBrowser.objects.filter(expires_at__lt=timezone.now()).delete()
    GuestReplay.objects.filter(expires_at__lt=timezone.now()).delete()
    return {"handled": handled}
