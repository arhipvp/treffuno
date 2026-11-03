import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import Account
from events.models import Event, EventOutbox, Membership, WaitlistEntry
from events.tasks import maintain_events


class Command(BaseCommand):
    help = "Verify real Celery expiry and deletion in the isolated synthetic test database."

    def handle(self, *args, **options):
        if settings.APP_ENV != "test":
            raise CommandError("Only treffuno-test is supported")
        suffix = uuid.uuid4().hex
        user = Account(
            nickname="probe_" + suffix[:15], display_name="Synthetic probe", email_verified_at=timezone.now()
        )
        user.set_email("probe-" + suffix + "@example.invalid")
        user.set_unusable_password()
        user.save()
        event = Event.objects.create(
            owner=user, title="S02 synthetic background probe", lifecycle="planning", capacity=1
        )
        Membership.objects.create(event=event, account=user, state="accepted", rsvp="yes")
        guest = Membership.objects.create(event=event, state="offered", rsvp="yes")
        WaitlistEntry.objects.create(member=guest, offer_expires_at=timezone.now() - timedelta(minutes=1))
        maintain_events.delay()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            guest.refresh_from_db()
            if guest.state == "waitlisted" and guest.waitlist.paused:
                break
            time.sleep(0.2)
        else:
            raise CommandError("Worker did not expire the reservation")
        event.lifecycle = "deleting"
        event.deletion_requested_at = timezone.now()
        event.save()
        EventOutbox.objects.create(event=event, kind="event.delete_requested")
        maintain_events.delay()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not Event.objects.filter(pk=event.pk).exists():
                break
            time.sleep(0.2)
        else:
            raise CommandError("Worker did not purge the deleted event")
        user.delete()
        self.stdout.write("Celery reservation expiry and event purge OK")
