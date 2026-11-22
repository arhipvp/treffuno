import json
import sys

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from notifications.models import Suppression

FIELDS = ("email_key", "scope", "target_id", "reason")


class Command(BaseCommand):
    help = "Stream address suppression records for protected backup and isolated restoration."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("export", "replay"))

    def handle(self, *args, **options):
        if options["action"] == "export":
            if sys.stdout.isatty():
                raise CommandError("Redirect the private ledger to a protected file.")
            for row in Suppression.objects.order_by("pk").values(*FIELDS).iterator():
                self.stdout.write(json.dumps(row, default=str))
            return
        with transaction.atomic():
            for line in sys.stdin:
                try:
                    row = json.loads(line)
                    if set(row) != set(FIELDS) or len(row["email_key"]) != 64:
                        raise ValueError
                    Suppression.objects.get_or_create(**row)
                except (ValueError, KeyError, TypeError) as exc:
                    raise CommandError("Invalid suppression ledger.") from exc
