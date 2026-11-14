import smtplib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from django.core import mail as django_mail
from django.utils import timezone
from test_discussion_races import actor, parallel
from test_discussions import base, general
from test_events import another as another
from test_events import call, invite, join
from test_events import event as event
from test_finances import ok, paid, respond, transfer, update

from accounts.crypto import blind, token_value
from events.models import Invitation, InvitationToken
from notifications import policy, tasks
from notifications.models import CalendarRecipient, Delivery, GuestSubscription, MailToken, Notice

pytestmark = pytest.mark.django_db


def patch_prefs(client, payload):
    url = "/me/notification-preferences"
    current = client.get("/api/v1" + url)
    return call(client, url, payload, method="patch", HTTP_IF_MATCH=current["ETag"])


def get_feed(client):
    response = client.get("/api/v1/me/notifications")
    assert response.status_code == 200, response.content
    return response.json()


def send_all():
    tasks.deliver()
    return django_mail.outbox


def test_inbox_preferences_replay_and_feed_privacy(logged, event, another):
    account, client = another()
    _, stranger = another()
    invitation = invite(logged, event, account)
    feed = get_feed(client)
    row = feed["items"][0]
    assert feed["unread_count"] == 1 and row["type"] == "invitation"
    assert str(invitation["invitation"]["id"]) in row["path"]
    assert get_feed(stranger)["items"] == []
    path = "/me/notifications/read"
    payload = {"ids": [row["id"]]}
    key = str(uuid.uuid4())
    assert call(stranger, path, payload).json()["unread_count"] == 0
    assert get_feed(client)["unread_count"] == 1
    first = call(client, path, payload, key=key)
    replay = call(client, path, payload, key=key)
    assert first.status_code == 200 and first["X-Operation-Id"] == replay["X-Operation-Id"]
    assert get_feed(client)["unread_count"] == 0
    assert patch_prefs(client, {"event": {"event_id": str(event.pk), "muted": True}}).status_code == 200
    assert get_feed(client)["items"] == []
    assert patch_prefs(client, {"event": {"event_id": str(event.pk), "muted": False}}).status_code == 200
    assert len(get_feed(client)["items"]) == 1
    assert patch_prefs(stranger, {"event": {"event_id": str(event.pk), "muted": True}}).status_code == 404


def test_mention_is_exact_and_revocation_hides_notice(logged, event, another):
    account, client = another()
    member = join(logged, event, account, client)
    channel = general(event)
    path = base(event) + f"/channels/{channel.pk}/messages"
    assert (
        call(
            logged, path, {"body": f"Nobody @{account.nickname}extra and user@{account.nickname}.test"}
        ).status_code
        == 201
    )
    assert get_feed(client)["items"] == []
    assert call(logged, path, {"body": f"Hello @{account.nickname}!"}).status_code == 201
    assert get_feed(client)["items"][0]["type"] == "message"
    assert call(client, base(event) + "/leave", obj=member).status_code == 200
    assert get_feed(client)["items"] == []


def test_calendar_date_update_cancellation_and_suppression(logged, event, another):
    account, client = another()
    join(logged, event, account, client)
    calendar_url = base(event) + "/calendar"
    assert client.get("/api/v1" + calendar_url + ".ics").status_code == 409
    assert (
        patch_prefs(
            client, {"preferences": [{"type_group": "calendar", "in_app": False, "email": True}]}
        ).status_code
        == 200
    )
    date = {"starts_local": "2027-10-31T02:30", "starts_fold": 1, "timezone": "Europe/Berlin"}
    assert call(logged, base(event), date, method="patch", obj=event).status_code == 200
    current = client.get("/api/v1" + calendar_url + ".ics")
    assert current.status_code == 200
    assert "DTSTART:20271031T013000Z" in current.content.decode()
    assert "ATTENDEE" not in current.content.decode()
    assert call(client, calendar_url).status_code == 202
    assert Delivery.objects.filter(kind="calendar_publish").count() == 1
    send_all()
    first = CalendarRecipient.objects.get(account=account, event_id=event.pk)
    assert first.active
    saved = [
        message
        for message in django_mail.outbox
        if any(
            getattr(part, "get_content_type", lambda: "")() == "text/calendar" for part in message.attachments
        )
    ]
    assert len(saved) == 1
    ics = next(
        part.get_payload(decode=True).decode()
        for part in saved[0].message().walk()
        if part.get_content_type() == "text/calendar"
    )
    assert str(first.uid) in ics and "METHOD:PUBLISH" in ics
    for day in (1, 2):
        edit = {"starts_local": f"2027-11-0{day}T11:00"}
        assert call(logged, base(event), edit, method="patch", obj=event).status_code == 200
    assert Delivery.objects.filter(kind="calendar_publish", state="pending").count() == 1
    queued = Delivery.objects.get(kind="calendar_publish", state="pending")
    assert queued.next_attempt_at - timezone.now() > timedelta(minutes=4)
    Delivery.objects.filter(pk=queued.pk).update(next_attempt_at=timezone.now())
    send_all()
    update = next(
        part.get_payload(decode=True).decode()
        for message in reversed(django_mail.outbox)
        for part in message.message().walk()
        if part.get_content_type() == "text/calendar"
    )
    assert str(first.uid) in update
    assert "DTSTART:20271102T100000Z" in update and f"SEQUENCE:{queued.revision}" in update
    assert queued.revision > first.sequence
    assert (
        call(
            logged,
            base(event),
            {"venue": "New venue"},
            method="patch",
            obj=event,
        ).status_code
        == 200
    )
    assert Delivery.objects.filter(kind="calendar_publish", state="pending").count() == 1
    assert call(logged, base(event) + "/cancel", {"reason": "Synthetic"}, obj=event).status_code == 200
    assert Delivery.objects.filter(kind="calendar_publish", state="pending").count() == 0
    send_all()
    first.refresh_from_db()
    assert not first.active and first.sequence > 0
    last = next(
        part.get_payload(decode=True).decode()
        for message in reversed(django_mail.outbox)
        for part in message.message().walk()
        if part.get_content_type() == "text/calendar"
    )
    assert (
        str(first.uid) in last
        and "STATUS:CANCELLED" in last
        and f"SEQUENCE:{first.sequence}" in last
        and "LOCATION:" not in last
        and "URL:" not in last
    )


@pytest.mark.parametrize("already_member", [False, True])
def test_guest_confirmation_is_purpose_bound_and_claim_disables_delivery(
    logged, event, another, already_member
):
    invited = invite(logged, event)
    invitation_id = invited["invitation"]["id"]
    link = invited["link"]["token"]
    guest, client = another()
    if already_member:
        join(logged, event, guest, client)
    client.logout()
    path = "/guest-invitations/" + invitation_id
    result = call(client, path + "/respond", {"response": "yes"}, HTTP_X_INVITATION_TOKEN=link)
    assert result.status_code == 200, result.content
    rcpt = result.json()["guest_receipt"]
    payload = {
        "email": "pilot-guest@example.invalid",
        "calendar": True,
        "important_changes": True,
        "requested_by_recipient": True,
    }
    first = call(client, path + "/subscription", payload, HTTP_X_GUEST_RECEIPT=rcpt)
    assert first.status_code == 202, first.content
    assert call(client, "/guest-notifications/verify", {"token": rcpt}).status_code == 410
    verify = MailToken.objects.get(purpose="guest_verify")
    assert Delivery.objects.filter(kind="calendar_publish").count() == 0
    send_all()
    assert any("Abonnement bestätigen" in message.subject for message in django_mail.outbox)
    data = {"token": token_value(verify)}
    assert call(client, "/guest-notifications/verify", data).status_code == 200
    assert call(client, "/guest-notifications/verify", data).status_code == 410
    assert (
        call(logged, base(event), {"starts_local": "2027-11-02T11:00"}, method="patch", obj=event).status_code
        == 200
    )
    assert client.get("/api/v1" + path + "/calendar.ics", HTTP_X_GUEST_RECEIPT=rcpt).status_code == 200
    assert Delivery.objects.filter(kind="calendar_publish", guest__isnull=False, state="pending").exists()
    from test_events import PASSWORD

    assert call(client, "/auth/login", {"email": guest.email, "password": PASSWORD}).status_code == 200
    claimed = call(client, path + "/claim", {"claim_grant": result.json()["claim_grant"]})
    assert claimed.status_code == 200, claimed.content
    row = GuestSubscription.objects.get()
    assert row.revoked_at and not row.email_ciphertext
    assert client.get("/api/v1" + path + "/calendar.ics", HTTP_X_GUEST_RECEIPT=rcpt).status_code == 410
    send_all()
    assert not any(message.attachments for message in django_mail.outbox)


@pytest.mark.parametrize("change", ["revoked", "expired", "replaced"])
def test_guest_confirmation_checks_originating_receipt(logged, event, another, change):
    invited = invite(logged, event)
    invitation = Invitation.objects.get(pk=invited["invitation"]["id"])
    addr = "/guest-invitations/" + str(invitation.pk)
    _, client = another()
    client.logout()
    response = call(
        client, addr + "/respond", {"response": "yes"}, HTTP_X_INVITATION_TOKEN=invited["link"]["token"]
    )
    receipt = response.json()["guest_receipt"]
    body = {
        "email": "pilot-guest@example.invalid",
        "calendar": True,
        "important_changes": True,
        "requested_by_recipient": True,
    }
    assert call(client, addr + "/subscription", body, HTTP_X_GUEST_RECEIPT=receipt).status_code == 202
    previous = MailToken.objects.get(purpose="guest_verify")
    if change == "revoked":
        assert (
            call(
                logged,
                base(event) + f"/invitations/{invitation.pk}",
                {"reason": "Revoked"},
                method="delete",
                obj=invitation,
            ).status_code
            == 200
        )
    elif change == "expired":
        InvitationToken.objects.filter(pk=previous.delivery.guest_receipt_id).update(
            expires_at=timezone.now()
        )
    else:
        assert call(client, addr + "/subscription", body, HTTP_X_GUEST_RECEIPT=receipt).status_code == 202

    assert call(client, "/guest-notifications/verify", {"token": token_value(previous)}).status_code == 410
    send_all()
    previous.delivery.refresh_from_db()
    assert previous.delivery.state == "suppressed"
    assert len(django_mail.outbox) == (1 if change == "replaced" else 0)
    if change == "replaced":
        current = MailToken.objects.get(purpose="guest_verify", used_at__isnull=True)
        assert call(client, "/guest-notifications/verify", {"token": token_value(current)}).status_code == 200


def test_unsubscribe_after_enqueue_and_bounce(logged, event, another):
    account, client = another()
    invite(logged, event, account)
    send_all()
    token = MailToken.objects.get(purpose="unsubscribe")
    delivery = Delivery.objects.create(
        key="test-queued",
        kind="notice",
        account=account,
        event_id=event.pk,
        notice=Notice.objects.get(recipient=account),
        organizer_id=event.owner_id,
    )
    response = call(client, "/notifications/unsubscribe", {"token": token_value(token), "scope": "event"})
    assert response.status_code == 200
    send_all()
    delivery.refresh_from_db()
    assert delivery.state == "suppressed"
    assert len(django_mail.outbox) == 1
    error = smtplib.SMTPRecipientsRefused({account.email: (550, b"test")})
    assert tasks.failure_state(delivery, error) == "failed"
    assert policy.suppressed(account.email_key, "calendar", optional=False)
    policy.mail_feedback(blind("complaint@example.invalid"), "complaint")
    assert policy.suppressed(blind("complaint@example.invalid"), "calendar")
    assert not policy.suppressed(blind("complaint@example.invalid"), "calendar", optional=False)


@pytest.mark.django_db(transaction=True)
def test_parallel_reads_only_mark_each_notice_once(logged, event, another):
    account, client = another()
    invite(logged, event, account)
    cookies = client.cookies.copy()
    row = Notice.objects.get(recipient=account)
    path = "/me/notifications/read"
    payload = {"ids": [str(row.pk)]}
    results = parallel([lambda: call(actor(cookies), path, payload).status_code for _ in range(12)])
    assert results == [200] * 12
    row.refresh_from_db()
    assert row.read_at
    assert get_feed(client)["unread_count"] == 0
    assert call(client, path, payload).status_code == 200
    previous = row.read_at
    row.refresh_from_db()
    assert row.read_at == previous


def test_digest_schedules_once_at_eighteen_local_with_visible_notice(logged, event, another, monkeypatch):
    account, client = another()
    account.timezone = "Europe/Berlin"
    account.save(update_fields=["timezone"])
    invite(logged, event, account)
    assert (
        patch_prefs(
            client, {"preferences": [{"type_group": "digest", "in_app": False, "email": True}]}
        ).status_code
        == 200
    )
    now = datetime(2027, 7, 1, 16, 0, tzinfo=UTC)
    from events.models import Invitation

    Notice.objects.update(created_at=now - timedelta(hours=1))
    Invitation.objects.filter(event=event).update(expires_at=now + timedelta(hours=1))
    monkeypatch.setattr(timezone, "now", lambda: now - timedelta(minutes=1))
    tasks.schedule()
    assert not Delivery.objects.filter(kind="digest").exists()
    monkeypatch.setattr(timezone, "now", lambda: now)
    tasks.schedule()
    tasks.schedule()
    assert Delivery.objects.filter(kind="digest").count() == 1
    from notifications import mail

    assert mail.digest_content(account, now) == {"invitation": 1}


def test_revocation_after_calendar_delivery_has_no_private_fields(logged, event, another):
    account, client = another()
    member = join(logged, event, account, client)
    assert (
        patch_prefs(
            client, {"preferences": [{"type_group": "calendar", "in_app": False, "email": True}]}
        ).status_code
        == 200
    )
    assert (
        call(
            logged,
            base(event),
            {"starts_local": "2027-11-02T10:00", "venue": "Private venue"},
            method="patch",
            obj=event,
        ).status_code
        == 200
    )
    send_all()
    original = CalendarRecipient.objects.get(event_id=event.pk, account=account)
    assert original.active
    assert call(client, base(event) + "/leave", obj=member).status_code == 200
    assert client.get("/api/v1" + base(event) + "/calendar.ics").status_code in (403, 404)
    send_all()
    current = CalendarRecipient.objects.get(pk=original.pk)
    assert not current.active and current.sequence > original.sequence
    parts = [
        part.get_payload(decode=True).decode()
        for message in django_mail.outbox
        for part in message.message().walk()
        if part.get_content_type() == "text/calendar"
    ]
    assert len(parts) == 2 and "STATUS:CANCELLED" in parts[1]
    assert str(original.uid) in parts[1] and "Private venue" not in parts[1]
    assert "URL:" not in parts[1] and account.email not in parts[1]


def test_smtp_unknown_is_not_retried(logged, event, another, monkeypatch):
    from django.core.mail import EmailMultiAlternatives

    account, _ = another()
    invite(logged, event, account)
    calls = []

    def send(message, **kwargs):
        calls.append(message.extra_headers["Message-ID"])
        raise smtplib.SMTPServerDisconnected()

    monkeypatch.setattr(EmailMultiAlternatives, "send", send)
    tasks.deliver()
    tasks.deliver()
    assert len(calls) == 1
    assert Delivery.objects.get(account=account).state == "delivery_unknown"


def test_important_task_reminders_only_once_per_deadline(logged, event, another, monkeypatch):
    from test_preparation import make, path

    from preparation.models import Task

    account, client = another()
    member = join(logged, event, account, client)
    item = make(logged, event, "tasks", title="Pack materials", priority="high", assignment_mode="direct")
    assert (
        call(
            logged, path(event, "tasks", item, "/assignment"), {"member_id": str(member.pk)}, obj=item
        ).status_code
        == 200
    )
    assert any(row["type"] == "task_assignment" for row in get_feed(client)["items"])
    deadline = timezone.now().replace(microsecond=0) + timedelta(days=2)
    Task.objects.filter(pk=item.pk).update(due_at=deadline)
    monkeypatch.setattr(timezone, "now", lambda: deadline - timedelta(days=1, minutes=1))
    tasks.schedule()
    assert not Notice.objects.filter(kind="task_due").exists()
    assert (
        patch_prefs(
            client, {"preferences": [{"type_group": "task_reminders", "in_app": True, "email": True}]}
        ).status_code
        == 200
    )
    monkeypatch.setattr(timezone, "now", lambda: deadline - timedelta(days=1))
    tasks.schedule()
    tasks.schedule()
    assert Notice.objects.filter(kind="task_due").count() == 1
    monkeypatch.setattr(timezone, "now", lambda: deadline + timedelta(minutes=1))
    tasks.schedule()
    tasks.schedule()
    assert Notice.objects.filter(kind="task_overdue").count() == 1
    assert Delivery.objects.filter(notice__kind__in=("task_due", "task_overdue")).count() == 2
    assert not Delivery.objects.filter(notice__kind="task_assignment").exists()


@pytest.mark.django_db(transaction=True)
def test_date_cancel_and_calendar_request_share_event_order(logged, event, another):
    from events import services as event_service
    from events.models import Event

    account, client = another()
    join(logged, event, account, client)
    assert (
        patch_prefs(
            client, {"preferences": [{"type_group": "calendar", "in_app": False, "email": True}]}
        ).status_code
        == 200
    )
    assert (
        call(logged, base(event), {"starts_local": "2027-11-02T10:00"}, method="patch", obj=event).status_code
        == 200
    )
    send_all()
    event.refresh_from_db()
    owner, member = logged.cookies.copy(), client.cookies.copy()
    headers = {"HTTP_IF_MATCH": event_service.tag(event)}
    results = parallel(
        [
            lambda: (
                call(
                    actor(owner), base(event), {"starts_local": "2027-11-03T10:00"}, method="patch", **headers
                ).status_code
            ),
            lambda: (
                call(actor(owner), base(event) + "/cancel", {"reason": "Synthetic"}, **headers).status_code
            ),
            lambda: call(actor(member), base(event) + "/calendar").status_code,
        ]
    )
    assert results[0] in (200, 409) and results[1] in (200, 409)
    assert sorted(results[:2]) == [200, 409]
    assert results[2] in (202, 409)
    saved = Event.objects.get(pk=event.pk)
    if saved.lifecycle != "cancelled":
        assert call(logged, base(event) + "/cancel", {"reason": "Synthetic"}, obj=saved).status_code == 200
    assert not Delivery.objects.filter(kind="calendar_publish", state="pending").exists()
    send_all()
    assert Delivery.objects.filter(kind="calendar_cancel", state="sent").count() == 1
    assert not CalendarRecipient.objects.get(account=account, event_id=event.pk).active


def test_calendar_opt_in_after_date_reconciles_existing_event(logged, event, another):
    account, client = another()
    join(logged, event, account, client)
    assert (
        call(logged, base(event), {"starts_local": "2027-11-02T10:00"}, method="patch", obj=event).status_code
        == 200
    )
    assert not Delivery.objects.filter(kind="calendar_publish").exists()
    opts = {"preferences": [{"type_group": "calendar", "in_app": False, "email": True}]}
    assert patch_prefs(client, opts).status_code == 200
    tasks.schedule()
    tasks.schedule()
    assert Delivery.objects.filter(kind="calendar_publish", account=account).count() == 1


def test_financial_notices_are_personal_and_hide_completed_actions(logged, event, another):
    from events.models import Membership

    account, client = another()
    _, stranger = another()
    owner = Membership.objects.get(event=event, account=event.owner)
    member = join(logged, event, account, client)
    item = paid(logged, event, owner, [owner, member])
    rows = [row for row in get_feed(client)["items"] if row["type"] == "expense_approval"]
    assert len(rows) == 1 and rows[0]["path"].endswith("/costs/" + item["id"])
    assert get_feed(stranger)["items"] == []
    assert respond(client, event, item, member).status_code == 200
    assert not any(row["type"] == "expense_approval" for row in get_feed(client)["items"])
    pending = ok(call(client, base(event) + "/transfers", transfer(member, owner, 1000)), 201)
    assert pending["state"] == "pending"
    path = "/transfers/" + pending["id"]
    assert any(
        row["type"] == "transfer_confirmation" and row["path"].endswith(path)
        for row in get_feed(logged)["items"]
    )
    assert get_feed(stranger)["items"] == []
    assert (
        update(logged, base(event) + path + "/respond", pending, {"decision": "confirm"}).status_code == 200
    )
    assert not any(row["type"] == "transfer_confirmation" for row in get_feed(logged)["items"])
