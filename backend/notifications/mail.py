from collections import Counter
from datetime import timedelta
from email.mime.text import MIMEText
from html import escape
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from accounts.crypto import decrypt, token_digest, token_value
from events.models import Event, Membership

from . import calendar, policy
from .models import CalendarRevision, MailToken, Notice

COPY = {
    "de": {
        "verify": (
            "Abonnement bestätigen",
            "Bestätige die Benachrichtigungen, die du für diese Veranstaltung angefordert hast.",
        ),
        "notice": ("Neue Benachrichtigung", "In Treffuno gibt es eine neue Benachrichtigung für dich."),
        "digest": ("Deine Zusammenfassung", "Für dich gibt es neue Benachrichtigungen."),
        "calendar_publish": (
            "Kalendertermin",
            "Füge den Termin hinzu oder aktualisiere deinen vorhandenen Eintrag manuell.",
        ),
        "calendar_cancel": (
            "Termin aufgehoben",
            "Dieser Kalendereintrag gilt nicht mehr für dich. Bitte entferne ihn manuell.",
        ),
        "guest_change": (
            "Veranstaltung geändert",
            "Zeit, Ort oder Status deiner Veranstaltung haben sich geändert.",
        ),
        "unsubscribe": "Benachrichtigungen abbestellen",
    },
    "en": {
        "verify": ("Confirm subscription", "Confirm the notifications you requested for this event."),
        "notice": ("New notification", "You have a new notification in Treffuno."),
        "digest": ("Your daily summary", "You have new notifications."),
        "calendar_publish": (
            "Calendar event",
            "Add this event or update your existing entry manually.",
        ),
        "calendar_cancel": (
            "Calendar entry cancelled",
            "This calendar entry no longer applies to you. Please remove it manually.",
        ),
        "guest_change": ("Event changed", "The time, place, or status of your event has changed."),
        "unsubscribe": "Unsubscribe from notifications",
    },
}

NOTICE_SUBJECTS = {
    "de": {
        "invitation": "Einladung zu einer Veranstaltung",
        "seat_offer": "Ein Platz ist verfügbar",
        "application_decision": "Entscheidung zu deiner Anfrage",
        "task_assignment": "Neue Aufgabe",
        "task_due": "Frist nähert sich",
        "task_overdue": "Aufgabe überfällig",
        "message": "Neue Nachricht",
        "comment": "Neuer Kommentar",
        "important_event_change": "Veranstaltung geändert",
        "expense_approval": "Ausgabe prüfen",
        "transfer_confirmation": "Überweisung prüfen",
    },
    "en": {
        "invitation": "Event invitation",
        "seat_offer": "A place is available",
        "application_decision": "Decision on your request",
        "task_assignment": "New task",
        "task_due": "Task deadline approaching",
        "task_overdue": "Task overdue",
        "message": "New message",
        "comment": "New comment",
        "important_event_change": "Event changed",
        "expense_approval": "Review an expense",
        "transfer_confirmation": "Review a transfer",
    },
}


def issue(delivery, purpose, email_key, hours):
    token = delivery.tokens.filter(
        purpose=purpose, email_key=email_key, expires_at__gt=timezone.now()
    ).first()
    if not token:
        token = MailToken(
            delivery=delivery,
            guest=delivery.guest,
            email_key=email_key,
            purpose=purpose,
            expires_at=timezone.now() + timedelta(hours=hours),
        )
        token.digest = token_digest(token_value(token))
        token.save()
    return token_value(token)


def eligible_notices(account, query, channel):
    muted, kinds = policy.preference_filter(account.pk, channel)
    for notice in query.exclude(event_id__in=muted).select_related("event").iterator(chunk_size=100):
        if policy.CATEGORY.get(notice.kind) in kinds:
            path = policy.notice_path(notice, account)
            if path:
                yield notice, path


def recipient(row):
    account = row.account
    guest = row.guest
    if account and policy.account_ready(account):
        return account.email, account.email_key, account.locale
    if (
        guest
        and guest.email_key
        and guest.revoked_at is None
        and (row.kind == "verify" or guest.verified_at is not None)
    ):
        return decrypt(guest.email_ciphertext), guest.email_key, guest.locale
    return None


def render(row):
    target = recipient(row)
    if not target:
        return None
    address, key, locale = target
    if not address.lower().endswith("@example.invalid") or (row.email_key and row.email_key != key):
        return None
    account, guest = row.account, row.guest
    event = Event.objects.filter(pk=row.event_id).first() if row.event_id else None
    organizer = row.organizer_id or (event.owner_id if event else None)
    origin = f"{settings.PUBLIC_ORIGIN}/{locale}"
    phrases = COPY[locale]
    subject, text = phrases[row.kind]
    url, attachment, calendar_info = "", None, None
    category = "calendar" if row.kind.startswith("calendar_") else "important_changes"
    if row.kind == "verify":
        if (
            guest.verified_at
            or not event
            or event.lifecycle != "planning"
            or not Membership.objects.filter(
                pk=guest.member_id,
                event=event,
                account=None,
                state__in=["accepted", "waitlisted", "offered"],
            ).exists()
            or not row.tokens.filter(
                purpose="guest_verify", email_key=key, used_at__isnull=True, expires_at__gt=timezone.now()
            ).exists()
        ):
            return None
        url = origin + "/notifications/verify#token=" + issue(row, "guest_verify", key, 24)
    elif row.kind == "notice":
        if not row.notice:
            return None
        category = policy.CATEGORY[row.notice.kind]
        path = policy.notice_path(row.notice, account)
        if not path:
            return None
        if row.notice.kind == "important_event_change":
            current = CalendarRevision.objects.filter(event=event).first()
            if not current or str(current.sequence) != row.notice.subject_revision:
                return None
        subject = NOTICE_SUBJECTS[locale][row.notice.kind]
        url = origin + "/" + path
    elif row.kind == "digest":
        category = "digest"
        counts = digest_content(account, timezone.now())
        if not counts:
            return None
        text += "\n\n" + "\n".join(
            f"{NOTICE_SUBJECTS[locale][kind]} · {amount}" for kind, amount in sorted(counts.items())
        )
        url = origin + "/notifications"
    elif row.kind == "guest_change":
        if (
            not guest.important_changes
            or not event
            or not Membership.objects.filter(
                pk=guest.member_id, event=event, account=None, state="accepted"
            ).exists()
        ):
            return None
        current = CalendarRevision.objects.filter(event=event).first()
        if not current or current.sequence != row.revision:
            return None
    else:
        state = row.calendar
        member = Membership.objects.filter(pk=state.member_id, event=event).first() if event else None
        if row.kind == "calendar_publish":
            current = CalendarRevision.objects.filter(event=event).first()
            if (
                not current
                or row.calendar_revision != current.sequence
                or not calendar.eligibility(event, member, account)
                or not event.calendar_enabled
            ):
                return None
            if (account and member.account_id != account.pk) or (guest and not guest.calendar):
                return None
            if state.active and state.sequence >= row.revision and state.published_email_key == key:
                return None
            if state.active and row.revision < state.sequence:
                return None
            calendar_info = calendar.details(event)
            local = event.starts_at.astimezone(ZoneInfo(event.timezone))
            date = local.strftime("%d.%m.%Y, %H:%M" if locale == "de" else "%d %b %Y, %H:%M")
            text += "\n\n" + date + " (" + event.timezone + ")"
            if state.active:
                subject += " aktualisiert" if locale == "de" else " updated"
            if guest and not event.invitation_preview_exact_location:
                calendar_info["place"] = event.city
            if account:
                url = f"{origin}/events/{event.pk}"
        else:
            if not state.active or state.published_email_key != key or row.revision <= state.sequence:
                return None
            if (
                member
                and member.account_id == state.account_id
                and calendar.eligibility(event, member, account)
            ):
                return None
            calendar_info = state.last_publish
        attachment = calendar.render(
            state.uid,
            row.revision,
            calendar_info,
            cancelled=row.kind == "calendar_cancel",
            url=url,
        )

    if account and row.kind != "verify" and not policy.enabled(account.pk, category, "email", row.event_id):
        return None
    if policy.suppressed(key, category, row.event_id, organizer, optional=row.kind != "verify"):
        return None
    if url:
        text += "\n\n" + url
    if row.kind == "verify":
        text += "\n\n" + (
            "Falls du das Abonnement nicht angefordert hast, ignoriere diese Nachricht."
            if locale == "de"
            else "If you did not request this subscription, ignore this message."
        )
    if row.kind != "verify":
        text += (
            "\n\n"
            + phrases["unsubscribe"]
            + "\n"
            + origin
            + "/notifications/unsubscribe#token="
            + issue(row, "unsubscribe", key, 24 * 30)
        )
    message = EmailMultiAlternatives(
        "Treffuno · " + subject,
        text,
        settings.DEFAULT_FROM_EMAIL,
        [address],
        headers={"Message-ID": f"<{row.pk}@treffuno.invalid>"},
    )
    message.attach_alternative("<p>" + escape(text).replace("\n", "<br>") + "</p>", "text/html")
    if attachment:
        part = MIMEText(attachment, "calendar", "utf-8")
        part.set_param("method", "PUBLISH")
        part.add_header("Content-Disposition", "attachment", filename="treffuno.ics")
        message.attach(part)
    return message, key, calendar_info


def digest_content(account, now):
    query = Notice.objects.filter(recipient=account, created_at__gt=now - timedelta(days=1)).order_by(
        "-created_at"
    )
    return Counter(
        notice.kind
        for notice, _ in eligible_notices(account, query, "in_app")
        if not policy.suppressed(
            account.email_key, policy.CATEGORY[notice.kind], notice.event_id, notice.event.owner_id
        )
    )


def local_day(account, now):
    return now.astimezone(ZoneInfo(account.timezone))
