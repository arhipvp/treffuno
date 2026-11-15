import smtplib
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import Account
from events.models import Event, Membership

from . import calendar, feed, mail, policy
from .models import CalendarRecipient, Delivery, GuestSubscription, MailToken, Notice, Preferences

RETRY_SECONDS = (60, 300, 1800, 7200, 28800)


def mail_available():
    return settings.EXTERNAL_MAIL_ENABLED or (
        settings.APP_ENV in {"test", "development"} and settings.EMAIL_HOST == "mailpit"
    )


def failure_state(row, error):
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        codes = [value[0] for value in error.recipients.values()]
        if any(code >= 500 for code in codes):
            recipient = row.guest or row.account
            policy.mail_feedback(recipient.email_key, "hard_bounce")
            return "failed"
        return "pending"
    if isinstance(error, (smtplib.SMTPConnectError, ConnectionRefusedError)):
        return "pending"
    if isinstance(error, smtplib.SMTPResponseException):
        return "pending" if 400 <= error.smtp_code < 500 else "failed"
    return "delivery_unknown"


def process(row_id):
    pending = Delivery.objects.filter(pk=row_id).values("event_id").first()
    if not pending:
        return
    with transaction.atomic():
        if pending["event_id"]:
            Event.objects.select_for_update().filter(pk=pending["event_id"]).first()
        row = Delivery.objects.select_for_update().filter(pk=row_id, state="sending").first()
        if not row:
            return
        if row.account_id:
            row.account = Account.objects.select_for_update().get(pk=row.account_id)
        identity = row.account or row.guest
        if identity and identity.email_key:
            policy.lock_email(identity.email_key)
        rendered = mail.render(row)
        state = "suppressed"
        if rendered:
            message, key, info = rendered
            try:
                sent = message.send(fail_silently=False)
            except (OSError, smtplib.SMTPException) as error:
                state = failure_state(row, error)
            else:
                state = "sent" if sent else "delivery_unknown"
            # An uncertain publication might still require a later cancellation.
            if state in {"sent", "delivery_unknown"} and row.calendar_id:
                recipient = CalendarRecipient.objects.select_for_update().get(pk=row.calendar_id)
                recipient.sequence = row.revision
                recipient.active = row.kind == "calendar_publish"
                if recipient.active:
                    recipient.published_revision = row.calendar_revision
                    recipient.last_publish = {"starts": info["starts"], "ends": info.get("ends", "")}
                    recipient.published_email_key = key
                else:
                    recipient.last_publish = {}
                recipient.save()
        row.state = state
        if state == "pending":
            if row.attempts > len(RETRY_SECONDS):
                row.state = "failed"
            else:
                row.next_attempt_at = timezone.now() + timedelta(seconds=RETRY_SECONDS[row.attempts - 1])
        row.lease_until = None
        row.save(update_fields=["state", "next_attempt_at", "lease_until"])


@shared_task(queue="notifications")
def deliver():
    if not mail_available():
        return
    now = timezone.now()
    Delivery.objects.filter(state="sending", lease_until__lt=now).update(
        state="delivery_unknown", lease_until=None
    )
    for _ in range(25):
        with transaction.atomic():
            row = (
                Delivery.objects.select_for_update(skip_locked=True)
                .filter(
                    state="pending",
                    next_attempt_at__lte=timezone.now(),
                )
                .order_by("next_attempt_at", "created_at")
                .first()
            )
            if not row:
                break
            row.state = "sending"
            row.attempts += 1
            row.lease_until = timezone.now() + timedelta(minutes=2)
            row.save(update_fields=["state", "attempts", "lease_until"])
        process(row.pk)


def reconcile_calendar_preferences():
    pending = Preferences.objects.filter(calendar_sync_pending=True).values_list("account_id", "revision")
    for account_id, revision in list(pending[:50]):
        members = Membership.objects.filter(
            account_id=account_id,
            state="accepted",
            rsvp="yes",
            event__starts_at__isnull=False,
            event__calendar_enabled=True,
            event__lifecycle__in=("planning", "completed", "archived"),
        ).values_list("event_id", "pk")
        for event_id, member_id in list(members):
            with transaction.atomic():
                event = Event.objects.select_for_update().filter(pk=event_id).first()
                if not event:
                    continue
                member = (
                    event.memberships.filter(pk=member_id, account_id=account_id)
                    .select_related("account")
                    .first()
                )
                if member and calendar.eligibility(event, member, member.account):
                    calendar.queue_recipient(event, member, calendar.revision(event)[0])
        Preferences.objects.filter(account_id=account_id, revision=revision).update(
            calendar_sync_pending=False
        )


@shared_task(queue="notifications")
def schedule():
    if not mail_available():
        return
    now = timezone.now()
    feed.due_tasks(now)
    reconcile_calendar_preferences()
    for row in Preferences.objects.filter(
        channels__digest__email=True, account__is_active=True
    ).select_related("account"):
        local = mail.local_day(row.account, now)
        if local.hour == 18 and policy.account_ready(row.account) and mail.digest_content(row.account, now):
            feed.enqueue(
                f"digest:{row.account_id}:{local.date()}",
                "digest",
                account=row.account,
                email_key=row.account.email_key,
            )


@shared_task(queue="notifications")
def cleanup():
    now = timezone.now()
    MailToken.objects.filter(expires_at__lte=now).delete()
    cutoff = now - timedelta(days=30)
    Delivery.objects.filter(created_at__lt=cutoff).delete()
    Notice.objects.filter(created_at__lt=cutoff).delete()
    CalendarRecipient.objects.exclude(event_id__in=Event.objects.values("pk")).filter(
        updated_at__lt=cutoff
    ).delete()
    GuestSubscription.objects.filter(
        verified_at__isnull=True, updated_at__lt=now - timedelta(days=1)
    ).delete()
    GuestSubscription.objects.exclude(event_id__in=Event.objects.values("pk")).filter(
        updated_at__lt=cutoff
    ).delete()
