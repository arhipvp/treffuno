from datetime import timedelta
from html import escape

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .crypto import decrypt, token_value
from .models import (
    Account,
    AccountAudit,
    AuthToken,
    EmailDelivery,
    LoginSession,
    NicknameReservation,
    RequestReplay,
)

COPY = {
    "de": {
        "verify": ("E-Mail-Adresse bestätigen", "Bitte bestätige deine E-Mail-Adresse.", "auth/verify"),
        "change": (
            "Neue E-Mail-Adresse bestätigen",
            "Bitte bestätige deine neue E-Mail-Adresse.",
            "auth/verify",
        ),
        "reset": ("Passwort zurücksetzen", "Du hast ein neues Passwort angefordert.", "auth/reset"),
        "footer": "Wenn du dies nicht angefordert hast, ignoriere diese Nachricht.",
    },
    "en": {
        "verify": ("Confirm your email address", "Please confirm your email address.", "auth/verify"),
        "change": ("Confirm your new email address", "Please confirm your new email address.", "auth/verify"),
        "reset": ("Reset your password", "You requested a password reset.", "auth/reset"),
        "footer": "If you did not request this, ignore this message.",
    },
}


@shared_task
def deliver_pending():
    if settings.APP_ENV not in {"development", "test"} and not settings.EXTERNAL_MAIL_ENABLED:
        return {"disabled": True}
    completed = 0
    for _ in range(50):
        now = timezone.now()
        with transaction.atomic():
            delivery = (
                EmailDelivery.objects.select_for_update(skip_locked=True, of=("self",))
                .filter(state__in=["pending", "sending"], next_attempt_at__lte=now)
                .filter(lease_until__isnull=True)
                .select_related("token__account")
                .order_by("created_at")
                .first()
            )
            if not delivery:
                break
            token = delivery.token
            if token.used_at or token.expires_at <= now:
                delivery.state = "expired"
                delivery.save(update_fields=["state"])
                continue
            delivery.state = "sending"
            delivery.attempts += 1
            delivery.lease_until = now + timedelta(minutes=2)
            delivery.save(update_fields=["state", "attempts", "lease_until"])
            did = delivery.id
        try:
            phrases = COPY[delivery.locale]
            subject, text, path = phrases[token.purpose]
            address = decrypt(token.email_ciphertext) if token.email_ciphertext else token.account.email
            url = f"{settings.PUBLIC_ORIGIN}/{delivery.locale}/{path}#token={token_value(token)}"
            body = f"{text}\n\n{url}\n\n{phrases['footer']}"
            message = EmailMultiAlternatives(
                f"Treffuno · {subject}",
                body,
                settings.DEFAULT_FROM_EMAIL,
                [address],
                headers={"Message-ID": f"<{did}@treffuno.invalid>"},
            )
            message.attach_alternative("<p>" + escape(body).replace("\n", "<br>") + "</p>", "text/html")
            with transaction.atomic():
                current = (
                    Account.objects.select_for_update().filter(pk=token.account_id, state="active").first()
                )
                if (
                    not current
                    or not AuthToken.objects.filter(
                        pk=token.pk,
                        used_at__isnull=True,
                        expires_at__gt=timezone.now(),
                    ).exists()
                ):
                    EmailDelivery.objects.filter(pk=did).update(state="expired", lease_until=None)
                    continue
                message.send(fail_silently=False)
        except Exception:
            wait = [60, 300, 1800, 7200, 28800][min(delivery.attempts - 1, 4)]
            EmailDelivery.objects.filter(pk=did).update(
                state="failed" if delivery.attempts >= 5 else "pending",
                lease_until=None,
                next_attempt_at=timezone.now() + timedelta(seconds=wait),
            )
        else:
            EmailDelivery.objects.filter(pk=did).update(
                state="sent", lease_until=None, sent_at=timezone.now()
            )
            completed += 1
    # A crashed worker's lease can be reclaimed; the token and Message-ID stay stable.
    EmailDelivery.objects.filter(state="sending", lease_until__lt=timezone.now()).update(
        state="pending", lease_until=None
    )
    return {"completed": completed}


@shared_task
def cleanup_auth():
    now = timezone.now()
    AuthToken.objects.filter(expires_at__lt=now).delete()
    EmailDelivery.objects.filter(created_at__lt=now - timedelta(days=30)).delete()
    RequestReplay.objects.filter(expires_at__lt=now).delete()
    NicknameReservation.objects.filter(expires_at__lt=now).delete()
    from django.contrib.sessions.models import Session

    expired = LoginSession.objects.filter(
        Q(expires_at__lt=now) | Q(last_seen_at__lt=now - timedelta(days=14))
    )
    keys = list(expired.values_list("session_key", flat=True))
    Session.objects.filter(session_key__in=keys).delete()
    expired.filter(revoked_at__isnull=True).update(revoked_at=now)
    LoginSession.objects.filter(expires_at__lt=now - timedelta(days=30)).delete()
    Session.objects.filter(expire_date__lt=now).delete()
    AccountAudit.objects.filter(created_at__lt=now - timedelta(days=90)).delete()
    return {"ok": True}
