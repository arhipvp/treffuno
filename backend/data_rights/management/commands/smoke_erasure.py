from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import Account
from data_rights.deletion import purge_account, restore_erasure
from data_rights.models import DeletionRequest

MARKER = UUID("cd8a9635-f4af-462a-b9b9-81b837596900")


class Command(BaseCommand):
    help = (
        "Check that a newer synthetic erasure entry prevents resurrection from an isolated restored snapshot."
    )

    def add_arguments(self, parser):
        parser.add_argument("step", choices=("prepare", "restore", "clean"))

    def handle(self, *args, **options):
        name = settings.DATABASES["default"]["NAME"]
        step = options["step"]
        if settings.APP_ENV != "test" or (
            (step == "restore" and not name.startswith("restore_s06_"))
            or (step != "restore" and name != "treffuno")
        ):
            raise CommandError("Run only against the matching synthetic verification database.")
        if step == "prepare":
            Account.objects.filter(pk=MARKER).delete()
            Account.objects.create_user(
                "restore-marker@example.invalid",
                id=MARKER,
                nickname="erasure_restore_marker",
                display_name="Erasure restore marker",
                email_verified_at=timezone.now(),
            )
        elif step == "clean":
            Account.objects.filter(pk=MARKER).delete()
        else:
            if not Account.objects.filter(pk=MARKER, state="active").exists():
                raise CommandError("The snapshot is missing the synthetic account.")
            now = timezone.now()
            erase = {
                "account_id": MARKER,
                "requested_at": now - timedelta(days=7),
                "grace_until": now,
                "due_at": now + timedelta(days=23),
                "completed_at": now,
            }
            restore_erasure([erase])
            if not purge_account(DeletionRequest.objects.get(pk=MARKER)):
                raise CommandError("Restored data cleanup is incomplete.")
            if Account.objects.filter(pk=MARKER).exists():
                raise CommandError("Restoration resurrected the account.")
            self.stdout.write("Restored synthetic account erased before opening the gateway.")
