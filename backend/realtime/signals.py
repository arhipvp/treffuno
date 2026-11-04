from django.db.models.signals import post_delete
from django.dispatch import receiver

from accounts.models import Account
from events.models import Event

from .models import SyncState


@receiver(post_delete, sender=Event)
def remove_event_clock(sender, instance, **kwargs):
    SyncState.objects.filter(scope="event", resource_id=instance.pk).delete()


@receiver(post_delete, sender=Account)
def remove_account_clock(sender, instance, **kwargs):
    SyncState.objects.filter(scope="self", resource_id=instance.pk).delete()
