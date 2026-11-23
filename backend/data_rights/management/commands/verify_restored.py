import hashlib
import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import Account
from data_rights.deletion import purge_account
from data_rights.integrity import financial_integrity
from data_rights.models import DeletionRequest
from events.models import Event
from events.tasks import maintain_events
from finances.services import snapshot
from materials.models import Attachment
from materials.storage import blob
from materials.tasks import process_media


class Command(BaseCommand):
    help = "Verify a restored database and media tree with external delivery disabled."

    def handle(self, *args, **options):
        if (
            settings.DATABASES["default"]["NAME"] != "treffuno_restore"
            or settings.EXTERNAL_MAIL_ENABLED
            or settings.ANALYTICS_ENABLED
        ):
            raise CommandError("Requires an isolated Treffuno restore database without external delivery.")
        for _ in range(5):
            for row in DeletionRequest.objects.filter(completed_at=None, grace_until__lte=timezone.now()):
                purge_account(row)
            maintain_events()
            for _ in range(1000):
                if not process_media():
                    break
        if DeletionRequest.objects.filter(completed_at=None, grace_until__lte=timezone.now()).exists():
            raise CommandError("Restored account erasure remains incomplete.")
        for event in Event.objects.all():
            balances, _ = snapshot(event)
            if sum(balances.values()) != 0:
                raise CommandError("Restored financial balance is not conserved.")
        files = []
        for attachment in Attachment.objects.filter(state="ready").order_by("pk"):
            path = blob(attachment, "ready")
            if not path.is_file():
                raise CommandError("A ready restored attachment is missing.")
            if attachment.is_image and not blob(attachment, "derivatives").is_file():
                raise CommandError("A restored image derivative is missing.")
            with path.open("rb") as stream:
                files.append(hashlib.file_digest(stream, "sha256").hexdigest())
        result = {
            "accounts": Account.objects.count(),
            "events": Event.objects.count(),
            "ready_files": len(files),
            "media_hash": hashlib.sha256("".join(files).encode()).hexdigest(),
            "balances_conserved": True,
            "due_erasures_complete": True,
            **financial_integrity(),
        }
        self.stdout.write(json.dumps(result))
