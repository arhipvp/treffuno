import hashlib
import json
import uuid
from datetime import UTC, timedelta

from django.utils import timezone

from accounts.crypto import blind
from accounts.http import DomainError
from events import services as events

from . import policy
from .feed import enqueue
from .models import CalendarRecipient, CalendarRevision, Delivery, GuestSubscription


def instant(value):
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def details(event):
    return {
        "title": event.title,
        "starts": instant(event.starts_at) if event.starts_at else "",
        "ends": instant(event.ends_at) if event.ends_at else "",
        "timezone": event.timezone,
        "place": ", ".join(part for part in (event.venue, event.city) if part),
    }


def eligibility(event, member, account=None):
    if (
        not member
        or member.state != "accepted"
        or member.rsvp != "yes"
        or not event.starts_at
        or event.lifecycle not in {"planning", "completed", "archived"}
    ):
        return False
    return (
        bool(events.permissions(event, member).get("event.view")) and policy.account_ready(account)
        if account
        else member.account_id is None
    )


def revision(event):
    info = details(event)
    fingerprint = hashlib.sha256(
        json.dumps(
            [
                info,
                event.online_url,
                event.invitation_preview_exact_location,
                event.lifecycle in {"cancelled", "deleting"},
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    row, new = CalendarRevision.objects.get_or_create(event=event, defaults={"fingerprint": fingerprint})
    changed = row.fingerprint != fingerprint
    if changed:
        row.sequence += 1
        row.fingerprint = fingerprint
        row.save()
    return row, changed or new


def recipient_uid(event, member_id, account_id):
    scope = account_id or "guest"
    return uuid.UUID(hex=blind(f"calendar:uid:{event.pk}:{member_id}:{scope}")[:32])


def sequence_for(row, recipient, email_key):
    revision = row.sequence if row else 0
    if not recipient or recipient.published_revision is None:
        return revision
    changed = (
        not recipient.active
        or recipient.published_revision != revision
        or recipient.published_email_key != email_key
    )
    return max(revision, recipient.sequence + int(changed))


def queue_recipient(event, member, row, guest=None, changed=False):
    account = member.account
    key = account.email_key if account else guest.email_key if guest else ""
    if not event.calendar_enabled or not key:
        return
    allowed = (
        policy.enabled(account.pk, "calendar", "email", event.pk)
        if account
        else (guest.verified_at is not None and guest.revoked_at is None and guest.calendar)
    )
    if not allowed or policy.suppressed(key, "calendar", event.pk, event.owner_id):
        return
    if not eligibility(event, member, account):
        return
    recipient, _ = CalendarRecipient.objects.get_or_create(
        member_id=member.pk,
        account=account,
        guest=guest,
        defaults={"uid": recipient_uid(event, member.pk, member.account_id), "event_id": event.pk},
    )
    sequence = sequence_for(row, recipient, key)
    token = f"calendar:{recipient.pk}:publish:{row.sequence}:{sequence}:{key}"
    delivery = enqueue(
        token,
        "calendar_publish",
        account=account,
        guest=guest,
        event_id=event.pk,
        email_key=key,
        organizer_id=event.owner_id,
        calendar=recipient,
        revision=sequence,
        calendar_revision=row.sequence,
        next_attempt_at=timezone.now() + timedelta(minutes=5 if recipient.active and changed else 0),
    )
    Delivery.objects.filter(calendar=recipient, kind="calendar_publish", state="pending").exclude(
        pk=delivery.pk
    ).update(state="superseded")
    return delivery


def revoke_guest(member_id):
    GuestSubscription.objects.filter(member_id=member_id, revoked_at__isnull=True).update(
        revoked_at=timezone.now(), updated_at=timezone.now(), email_ciphertext="", email_key=""
    )


def refresh(event):
    row, changed = revision(event)
    refresh_recipients(event, row, changed)
    return row if changed else None


def refresh_recipients(event, row=None, changed=False):
    if row is None:
        row, _ = revision(event)
    previous = list(
        CalendarRecipient.objects.filter(event_id=event.pk, active=True).select_related("account", "guest")
    )
    guest_map = {
        item.member_id: item
        for item in GuestSubscription.objects.filter(
            event_id=event.pk,
            revoked_at__isnull=True,
        )
    }
    members = {item.pk: item for item in event.memberships.select_related("account")}
    for member in members.values():
        guest = guest_map.get(member.pk)
        if member.account_id and guest:
            revoke_guest(member.pk)
            guest = None
        queue_recipient(event, member, row, guest, changed)

    for recipient in previous:
        member = members.get(recipient.member_id)
        same_recipient = member and member.account_id == recipient.account_id
        if same_recipient and eligibility(event, member, recipient.account):
            continue
        Delivery.objects.filter(calendar=recipient, kind="calendar_publish", state="pending").update(
            state="suppressed"
        )
        if recipient.guest_id and (recipient.guest.revoked_at or (member and member.account_id)):
            continue
        existing = Delivery.objects.filter(
            calendar=recipient,
            kind="calendar_cancel",
            state__in=["pending", "sending"],
        ).exists()
        if not existing:
            enqueue(
                f"calendar:{recipient.pk}:cancel:{max(row.sequence, recipient.sequence + 1)}",
                "calendar_cancel",
                account=recipient.account,
                guest=recipient.guest,
                event_id=event.pk,
                organizer_id=event.owner_id,
                calendar=recipient,
                revision=max(row.sequence, recipient.sequence + 1),
                email_key=recipient.published_email_key,
            )


def assert_participation(event, member, account=None):
    if not eligibility(event, member, account):
        raise DomainError("CALENDAR_UNAVAILABLE", 409)


def safe_text(value):
    value = "".join(char for char in value if char in "\r\n\t" or (ord(char) >= 32 and ord(char) != 127))
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def fold(line):
    parts = []
    part = ""
    width = 0
    for char in line:
        size = len(char.encode("utf-8"))
        if width + size > 75:
            parts.append(part)
            part = " "
            width = 1
        part += char
        width += size
    return "\r\n".join([*parts, part])


def render(uid, sequence, info, *, cancelled=False, url="", stamp=None):
    stamp = stamp or timezone.now()
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Treffuno//Event Calendar//EN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}@treffuno.de",
        f"SEQUENCE:{sequence}",
        "DTSTAMP:" + instant(stamp),
        "ORGANIZER:mailto:notifications@treffuno.invalid",
        "DTSTART:" + info["starts"],
        "SUMMARY:" + safe_text(info["title"] if not cancelled else "Treffuno"),
        "STATUS:" + ("CANCELLED" if cancelled else "CONFIRMED"),
        "CLASS:PRIVATE",
    ]
    if info.get("ends"):
        lines.append("DTEND:" + info["ends"])
    if not cancelled and info.get("place"):
        lines.append("LOCATION:" + safe_text(info["place"]))
    if not cancelled and url:
        lines.append("URL:" + url)
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    return "\r\n".join(map(fold, lines)) + "\r\n"


def download(event, member, account=None, guest=False):
    from django.conf import settings

    assert_participation(event, member, account)
    row = CalendarRevision.objects.filter(event=event).first()
    sent = CalendarRecipient.objects.filter(event_id=event.pk, member_id=member.pk, account=account).first()
    key = account.email_key if account else sent.published_email_key if sent else ""
    sequence = sequence_for(row, sent, key)
    path = "" if guest else f"{settings.PUBLIC_ORIGIN}/{account.locale}/events/{event.pk}"
    info = details(event)
    if guest:
        info["place"] = event.city if not event.invitation_preview_exact_location else info["place"]
    return render(
        recipient_uid(event, member.pk, member.account_id),
        sequence,
        info,
        url=path,
        stamp=row.updated_at if row else event.updated_at,
    )
