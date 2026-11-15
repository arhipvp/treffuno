import json
import sys
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from data_rights.deletion import restore_erasure
from data_rights.models import DeletionRequest

DATES = ("requested_at", "grace_until", "due_at", "completed_at")


class Command(BaseCommand):
    help = "Export the private account erasure ledger, or apply it before opening restored data."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("export", "replay"))

    def handle(self, *args, **options):
        if options["action"] == "export":
            if sys.stdout.isatty():
                raise CommandError("Redirect the ledger to a protected file.")
            for row in DeletionRequest.objects.order_by("pk").values("account_id", *DATES).iterator():
                self.stdout.write(
                    json.dumps(
                        {
                            "account_id": str(row["account_id"]),
                            **{key: row[key].isoformat() if row[key] else None for key in DATES},
                        }
                    )
                )
            return
        with transaction.atomic():
            for line in sys.stdin:
                try:
                    row = json.loads(line)
                    if set(row) != {"account_id", *DATES}:
                        raise ValueError
                    dates = {key: parse_datetime(row[key]) if row[key] else None for key in DATES}
                    if not all(dates[key] for key in DATES if key != "completed_at"):
                        raise ValueError
                    if any(value and value.utcoffset() is None for value in dates.values()):
                        raise ValueError
                    restore_erasure([{"account_id": UUID(row["account_id"]), **dates}])
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    raise CommandError("Invalid erasure ledger format.") from exc
