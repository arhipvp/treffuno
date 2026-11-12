import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Account
from accounts.services import queue_mail
from discussions.services import initialize
from events.models import Event, Membership
from realtime.events import record_event
from realtime.models import RealtimeOutbox
from realtime.tasks import publish_pending


class Command(BaseCommand):
    help = "Check durable realtime delivery/recovery and auth mail isolation in treffuno-test."

    def add_arguments(self, parser):
        parser.add_argument("--prepare-restart", action="store_true")
        parser.add_argument("--check-restart", action="store_true")

    def wait_for(self, predicate, message):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.2)
        raise CommandError(message)

    def handle(self, *args, **options):
        if settings.APP_ENV != "test":
            raise CommandError("Only treffuno-test is supported")
        if options["check_restart"]:
            event = Event.objects.filter(title__startswith="S04 restart probe ").latest("created_at")
            self.wait_for(
                lambda: not RealtimeOutbox.objects.filter(event_id=event.pk, published_at=None).exists(),
                "Realtime worker failed to recover",
            )
            owner = event.owner
            event.delete()
            owner.delete()
            self.stdout.write("Realtime worker restart and SQL recovery OK")
            return
        suffix = uuid.uuid4().hex
        with transaction.atomic():
            user = Account(
                nickname="rt_" + suffix[:18],
                display_name="Synthetic realtime probe",
                email_verified_at=timezone.now(),
            )
            user.set_email("rt-" + suffix + "@example.invalid")
            user.set_unusable_password()
            user.save()
            event = Event.objects.create(
                owner=user,
                title=("S04 restart probe " if options["prepare_restart"] else "S04 realtime probe ")
                + suffix,
                lifecycle="planning",
            )
            Membership.objects.create(event=event, account=user, state="accepted", rsvp="yes")
            initialize(event)
            record_event(event, "event.updated")
            mail = queue_mail(user, "reset", 30)
        # This delivery must work even while the realtime worker is stopped.
        from accounts.models import EmailDelivery

        self.wait_for(
            lambda: EmailDelivery.objects.filter(token=mail, state="sent").exists(),
            "Realtime traffic blocked auth mail",
        )
        if options["prepare_restart"]:
            if not RealtimeOutbox.objects.filter(event_id=event.pk, published_at=None).exists():
                raise CommandError("Realtime work consumed by the wrong queue")
            self.stdout.write("Realtime pending SQL and independent auth mail OK")
            return
        self.wait_for(
            lambda: not RealtimeOutbox.objects.filter(event_id=event.pk, published_at=None).exists(),
            "Realtime publish did not complete",
        )
        row = RealtimeOutbox.objects.filter(event_id=event.pk).first()
        key = row.event_key
        attempts = row.attempts
        RealtimeOutbox.objects.filter(pk=row.pk).update(
            published_at=None,
            lease_until=timezone.now() - timedelta(seconds=1),
            next_attempt_at=timezone.now(),
        )
        publish_pending.delay()
        self.wait_for(
            lambda: RealtimeOutbox.objects.filter(
                pk=row.pk, published_at__isnull=False, attempts__gt=attempts
            ).exists(),
            "Abandoned lease was not recovered",
        )
        row.refresh_from_db()
        assert row.event_key == key
        identifier = event.pk
        with transaction.atomic():
            record_event(event, "event.delete_requested")
            event.delete()
        self.wait_for(
            lambda: not RealtimeOutbox.objects.filter(event_id=identifier, published_at=None).exists(),
            "Deletion invalidation was lost",
        )
        user.delete()
        self.stdout.write("Realtime durable outbox, lease, repeat, deletion and mail isolation OK")
