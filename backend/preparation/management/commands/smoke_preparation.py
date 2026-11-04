import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Account
from events.models import Event, EventOutbox, Membership
from events.tasks import maintain_events
from preparation.models import BringItem, Poll, PollOption, ProgramItem, Task


class Command(BaseCommand):
    help = "Check queued poll expiry, repeat safety and preparation cascade in treffuno-test."

    def wait_for(self, predicate, message):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.2)
        raise CommandError(message)

    def handle(self, *args, **options):
        if settings.APP_ENV != "test":
            raise CommandError("Only treffuno-test is supported")
        suffix = uuid.uuid4().hex
        user = Account(
            nickname="prep_" + suffix[:15],
            display_name="Synthetic preparation probe",
            email_verified_at=timezone.now(),
        )
        user.set_email("prep-" + suffix + "@example.invalid")
        user.set_unusable_password()
        user.save()
        with transaction.atomic():
            event = Event.objects.create(owner=user, title="S03 queue probe", lifecycle="planning")
            Membership.objects.create(event=event, account=user, state="accepted", rsvp="yes")
            poll = Poll.objects.create(
                event=event,
                question="Probe?",
                kind="custom",
                mode="single",
                state="open",
                closes_at=timezone.now() - timedelta(seconds=1),
            )
            PollOption.objects.create(poll=poll, label="A", sort_key=0)
            PollOption.objects.create(poll=poll, label="B", sort_key=1)
            ProgramItem.objects.create(event=event, title="Program marker")
            Task.objects.create(event=event, title="Task marker")
            BringItem.objects.create(
                event=event, title="Bring marker", unit="count", required_quantity="1.000"
            )
        for attempt in range(2):
            marker = EventOutbox.objects.create(event=event, kind="preparation.smoke_retry")
            # Tasks intentionally ignore broker results. Observe committed SQL effects,
            # including a fresh marker so the second iteration proves a new cycle ran.
            maintain_events.delay()
            self.wait_for(
                lambda marker_id=marker.pk: EventOutbox.objects.filter(
                    pk=marker_id, processed_at__isnull=False
                ).exists(),
                "Worker did not process the preparation probe",
            )
            poll.refresh_from_db()
            if poll.state != "closed" or poll.decided_at is not None:
                raise CommandError("Poll did not close without choosing a winner")
            if attempt == 0:
                snapshot = poll.result_snapshot
            elif snapshot != poll.result_snapshot:
                raise CommandError("Repeated job changed the closed snapshot")
        event.lifecycle = "deleting"
        event.save()
        maintain_events.delay()
        self.wait_for(lambda: not Event.objects.filter(pk=event.pk).exists(), "Preparation purge did not run")
        if Event.objects.filter(pk=event.pk).exists() or Poll.objects.filter(pk=poll.pk).exists():
            raise CommandError("Preparation purge did not cascade")
        user.delete()
        self.stdout.write("Celery preparation deadline, immutable snapshot, retry and cascade OK")
