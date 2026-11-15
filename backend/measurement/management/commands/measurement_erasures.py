import json
import re
import sys

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from measurement.models import Erasure
from measurement.services import restore_revocations


class Command(BaseCommand):
    help = "Stream the private measurement erasure ledger for protected backup or isolated restore."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("export", "replay"))

    def handle(self, *args, **options):
        if options["action"] == "export":
            if sys.stdout.isatty():
                raise CommandError("Redirect the ledger to a protected file.")
            for subject in Erasure.objects.order_by("pk").values_list("subject_id", flat=True).iterator():
                self.stdout.write(json.dumps({"subject_id": subject}))
            return
        with transaction.atomic():
            for line in sys.stdin:
                try:
                    row = json.loads(line)
                    subject = row["subject_id"]
                    if set(row) != {"subject_id"} or not re.fullmatch(r"[a-f0-9]{64}", subject):
                        raise ValueError
                except (ValueError, KeyError, TypeError) as exc:
                    raise CommandError("Invalid erasure ledger format.") from exc
                restore_revocations([subject])
