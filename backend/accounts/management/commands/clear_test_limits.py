from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.services import connection


class Command(BaseCommand):
    help = "Reset only the isolated synthetic test rate namespace before an independent browser scenario."

    def handle(self, *args, **options):
        if settings.APP_ENV != "test":
            raise CommandError("Only treffuno-test is supported")
        store = connection()
        keys = list(store.scan_iter("rate:treffuno:test:*"))
        if keys:
            store.delete(*keys)
        self.stdout.write("Synthetic test rate limits cleared")
