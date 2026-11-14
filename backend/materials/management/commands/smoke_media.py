import hashlib
import uuid
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from materials.models import Attachment
from materials.storage import blob
from materials.validation import InvalidFile, ScannerUnavailable, scan


class Command(BaseCommand):
    help = "Check the real scanner, or check the persisted synthetic browser fixture."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--persistence", action="store_true")
        mode.add_argument("--prepare-restart", action="store_true")
        mode.add_argument("--check-restart", action="store_true")

    def handle(self, **options):
        from django.conf import settings

        if settings.APP_ENV != "test":
            raise CommandError("This command uses synthetic test fixtures")
        if options["persistence"]:
            self.check_persistence()
            return
        if options["prepare_restart"]:
            self.prepare_restart()
            return
        if options["check_restart"]:
            self.check_restart()
            return
        with TemporaryDirectory() as directory:
            path = Path(directory, "sample.txt")
            path.write_bytes(b"Synthetic harmless file")
            deadline = monotonic() + 120
            while True:
                try:
                    scan(path)
                    break
                except ScannerUnavailable:
                    if monotonic() >= deadline:
                        raise CommandError("ClamAV signature database is unavailable or stale") from None
                    sleep(5)
            # Standard EICAR antivirus test string, encoded to keep source text portable.
            path.write_bytes(
                bytes.fromhex(
                    "58354f2150254041505b345c505a58353428505e2937434329377d24"
                    "45494341522d5354414e444152442d414e544956495255532d544553542d46494c452124482b482a"
                )
            )
            try:
                scan(path)
            except InvalidFile as error:
                if str(error) != "MALWARE_DETECTED":
                    raise CommandError("ClamAV returned an unexpected rejection") from error
            else:
                raise CommandError("ClamAV did not flag the EICAR test sample")
        self.stdout.write("ClamAV accepted harmless content and rejected EICAR with current signatures.")

    def prepare_restart(self):
        sample = b"S06 media worker recovery fixture"
        item = Attachment(
            uploader_id=uuid.uuid4(),
            context_type="account_avatar",
            context_id=uuid.uuid4(),
            binding_kind="account_avatar",
            state="quarantined",
            display_name="s06-worker-restart.txt",
            mime="text/plain",
            byte_size=len(sample),
            allocated_bytes=len(sample),
            sha256=hashlib.sha256(sample).hexdigest(),
            expires_at=timezone.now() + timedelta(hours=1),
            retry_at=timezone.now(),
            lease_until=timezone.now() + timedelta(seconds=3),
        )
        blob(item, "quarantine").write_bytes(sample)
        item.save()
        self.stdout.write("Saved synthetic SQL scan work with a lease and no broker wake.")

    def check_restart(self):
        item = Attachment.objects.filter(display_name="s06-worker-restart.txt").latest("created_at")
        deadline = monotonic() + 60
        while monotonic() < deadline:
            item.refresh_from_db()
            if item.state == "ready" and item.source_bytes == 0:
                if hashlib.sha256(blob(item, "ready").read_bytes()).hexdigest() != item.sha256:
                    raise CommandError("Restored worker published different bytes")
                self.stdout.write("Media worker recovered the SQL task and removed its quarantine copy.")
                return
            if item.state == "rejected":
                raise CommandError(f"Recovered media job was rejected: {item.failure}")
            sleep(1)
        raise CommandError(f"Media worker did not recover the synthetic job after restart: {item.state}")

    def check_persistence(self):
        from materials.models import AlbumPhoto

        photo = (
            AlbumPhoto.objects.filter(
                event__title__startswith="S06 ", deleted=False, attachment__state="ready"
            )
            .select_related("attachment")
            .first()
        )
        if not photo or not all(blob(photo.attachment, kind).is_file() for kind in ("ready", "derivatives")):
            raise CommandError("The synthetic album photo or one of its variants is missing")
        note = Attachment.objects.filter(
            event_id=photo.event_id, display_name="meeting-notes.txt", state="ready", bound_at__isnull=False
        ).first()
        if not note or blob(note, "ready").read_bytes() != b"Synthetic meeting notes":
            raise CommandError("The synthetic message attachment is missing or changed")
        self.stdout.write("Album and message attachments persisted in PostgreSQL and private volumes.")
