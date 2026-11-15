import base64
import sys

from django.core.management.base import BaseCommand, CommandError

from accounts.http import DomainError
from accounts.models import Account
from data_rights.staff import provision, revoke


class Command(BaseCommand):
    help = "Enroll, recover or revoke a verified staff account from an interactive operator terminal."

    def add_arguments(self, parser):
        parser.add_argument("nickname")
        actions = parser.add_mutually_exclusive_group()
        actions.add_argument("--recover", action="store_true")
        actions.add_argument("--revoke", action="store_true")

    def handle(self, *args, **options):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise CommandError("An interactive terminal is required.")
        user = Account.objects.filter(
            nickname=options["nickname"],
            is_staff=True,
            is_active=True,
            state="active",
            email_verified_at__isnull=False,
        ).first()
        if not user:
            raise CommandError("Verified staff account unavailable.")
        if options["revoke"]:
            if input("Type the account nickname to revoke staff access: ") != user.nickname:
                raise CommandError("Revocation cancelled.")
            revoke(user)
            self.stdout.write("Staff access revoked.")
            return
        if options["recover"] and input("Type the account nickname to replace MFA: ") != user.nickname:
            raise CommandError("Recovery cancelled.")
        try:
            secret, codes = provision(user, options["recover"])
        except DomainError as exc:
            raise CommandError(exc.code) from exc
        self.stdout.write("TOTP setup key: " + base64.b32encode(secret).decode("ascii"))
        self.stdout.write("Recovery codes (displayed once):")
        self.stdout.write("\n".join(codes))
