import re
import secrets
import shutil
import time
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count
from django.utils import timezone
from django_otp.oath import TOTP

from accounts.crypto import blind, decrypt, encrypt
from accounts.http import DomainError
from accounts.models import Account, AccountAudit
from accounts.services import audit, check_fail_limit, limit, require_user
from accounts.services import connection as valkey
from notifications.models import Delivery

from .models import DeletionRequest, ExportJob, RecoveryCode, StaffAuthenticator

MFA_TTL = 600


def identity(request):
    user = require_user(request, verified=True)
    if not user.is_staff or user.state != "active" or not getattr(request, "login_session", None):
        raise DomainError("NOT_FOUND", 404)
    return user


def require_staff(request):
    user = identity(request)
    stamp = request.session.get("staff_mfa")
    if (
        not stamp
        or stamp["account"] != str(user.pk)
        or stamp["session"] != request.session.session_key
        or stamp["until"] <= time.time()
        or not StaffAuthenticator.objects.filter(account=user, generation=stamp["generation"]).exists()
    ):
        raise DomainError("MFA_REQUIRED", 403)
    return user


def accept(device, kind, code):
    if kind == "recovery":
        digest = blind(f"staff-recovery:{device.generation}:{code.strip().lower()}")
        matching = RecoveryCode.objects.filter(device=device, digest=digest, used_at=None)
        return bool(matching.update(used_at=timezone.now()))
    if not re.fullmatch(r"[0-9]{6}", code):
        return False
    otp = TOTP(bytes.fromhex(decrypt(device.secret)), step=30, digits=6)
    if not otp.verify(int(code), tolerance=1, min_t=device.last_step + 1):
        return False
    device.last_step = otp.t()
    device.save(update_fields=["last_step"])
    return True


def verify(request, kind, code):
    user = identity(request)
    request.session.pop("staff_mfa", None)
    with transaction.atomic():
        locked = Account.objects.select_for_update().filter(pk=user.pk, is_staff=True, state="active").first()
        if not locked:
            return None
        check_fail_limit(str(locked.pk), scope="staff-mfa")
        device = StaffAuthenticator.objects.select_for_update().filter(account=locked).first()
        if not device or not accept(device, kind, code):
            limit("staff-mfa", str(locked.pk), 5, 900)
            return None
        audit(locked, "staff.mfa.verified")
        until = timezone.now() + timedelta(seconds=MFA_TTL)
        request.session["staff_mfa"] = {
            "until": until.timestamp(),
            "generation": str(device.generation),
            "account": str(user.pk),
            "session": request.session.session_key,
        }
        return until


@transaction.atomic
def provision(user, replace):
    from uuid import uuid4

    user = Account.objects.select_for_update().get(pk=user.pk, is_staff=True, state="active")
    if StaffAuthenticator.objects.filter(account=user).exists() and not replace:
        raise DomainError("MFA_ALREADY_ENROLLED", 409)
    secret = secrets.token_bytes(20)
    generation = uuid4()
    device, _ = StaffAuthenticator.objects.update_or_create(
        account=user,
        defaults={
            "secret": encrypt(secret.hex()),
            "generation": generation,
            "last_step": -1,
        },
    )
    codes = [secrets.token_hex(12) for _ in range(10)]
    RecoveryCode.objects.filter(device=device).delete()
    RecoveryCode.objects.bulk_create(
        [RecoveryCode(device=device, digest=blind(f"staff-recovery:{generation}:{code}")) for code in codes]
    )
    audit(user, "staff.mfa.provisioned")
    return secret, codes


@transaction.atomic
def revoke(user):
    user = Account.objects.select_for_update().get(pk=user.pk)
    user.is_staff = False
    user.save(update_fields=["is_staff"])
    StaffAuthenticator.objects.filter(account=user).delete()
    audit(user, "staff.right.revoked")


def totals(model, states):
    rows = model.objects.filter(state__in=states).values("state").annotate(total=Count("pk"))
    return {**dict.fromkeys(states, 0), **{row["state"]: row["total"] for row in rows}}


def status(request):
    user = require_staff(request)
    AccountAudit.objects.create(account=user, action="staff.status.viewed")
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    try:
        queue = "ok" if valkey().ping() else "error"
    except Exception:
        queue = "error"
    try:
        usage = shutil.disk_usage(settings.EXPORT_ROOT)
        storage = "ok" if usage.free >= usage.total // 5 else "limited"
    except OSError:
        storage = "error"
    mail = "local" if settings.EMAIL_HOST == "mailpit" else "disabled"
    return {
        "database": "ok",
        "queue": queue,
        "storage": storage,
        "mail": "smtp" if settings.EXTERNAL_MAIL_ENABLED else mail,
        "exports": totals(ExportJob, ("pending", "running", "ready", "failed", "expired")),
        "deletions": {
            "pending": DeletionRequest.objects.filter(completed_at=None).count(),
            "overdue": DeletionRequest.objects.filter(completed_at=None, due_at__lte=timezone.now()).count(),
            "completed": DeletionRequest.objects.filter(completed_at__isnull=False).count(),
        },
        "deliveries": totals(Delivery, ("pending", "sending", "failed", "delivery_unknown")),
        "gates": {
            "external_mail": settings.EXTERNAL_MAIL_ENABLED,
            "third_party_email": settings.THIRD_PARTY_EMAIL_STORAGE_ENABLED,
            "analytics": settings.ANALYTICS_ENABLED,
            "public_events": settings.PUBLIC_EVENTS_ENABLED,
        },
    }
