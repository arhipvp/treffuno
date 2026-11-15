import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from threading import Event as ThreadEvent
from unittest.mock import patch

import pytest
from conftest import PASSWORD
from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.crypto import token_value
from accounts.models import Account
from events import services as d
from events.models import (
    BlockRule,
    Event,
    EventOutbox,
    GuestBrowser,
    GuestReplay,
    Invitation,
    InvitationToken,
    Membership,
    OwnershipOffer,
    PersonalContact,
    WaitlistEntry,
)
from events.tasks import maintain_events

pytestmark = pytest.mark.django_db


def call(client, path, body=None, method="post", obj=None, key=None, **headers):
    h = {"HTTP_IDEMPOTENCY_KEY": key or str(uuid.uuid4()), "HTTP_ORIGIN": settings.PUBLIC_ORIGIN, **headers}
    if obj:
        obj.refresh_from_db()
        h["HTTP_IF_MATCH"] = d.tag(obj)
    return getattr(client, method)("/api/v1" + path, body if body is not None else {}, format="json", **h)


@pytest.fixture
def another(db):
    counter = 0

    def create():
        nonlocal counter
        counter += 1
        user = Account.objects.create_user(
            f"other{counter}@example.invalid",
            PASSWORD,
            nickname=f"other{counter}",
            display_name=f"Other {counter}",
            email_verified_at=timezone.now(),
        )
        client = APIClient()
        assert call(client, "/auth/login", {"email": user.email, "password": PASSWORD}).status_code == 200
        return user, client

    return create


@pytest.fixture
def event(logged, user):
    response = call(
        logged,
        "/events",
        {
            "title": "Synthetic gathering",
            "timezone": "Europe/Berlin",
            "venue": "PRIVATE ADDRESS",
            "online_url": "https://private.invalid/room",
        },
    )
    assert response.status_code == 201, response.content
    event = Event.objects.get(pk=response.json()["id"])
    assert call(logged, f"/events/{event.pk}/open", obj=event).status_code == 200
    event.refresh_from_db()
    return event


def invite(logged, event, user=None, purpose="participation", role="participant"):
    response = call(
        logged,
        f"/events/{event.pk}/invitations",
        {
            "purpose": purpose,
            "requested_role": role,
            **({"target_account_id": str(user.pk)} if user else {"guest_label": "Synthetic guest"}),
        },
    )
    assert response.status_code == 201, response.content
    return response.json()


def join(logged, event, user, client):
    invite(logged, event, user)
    member = Membership.objects.get(event=event, account=user)
    response = call(client, f"/events/{event.pk}/participation", {"response": "yes"}, obj=member)
    assert response.status_code == 200, response.content
    member.refresh_from_db()
    return member


def configure(logged, event, **values):
    event.refresh_from_db()
    return call(
        logged, f"/events/{event.pk}/settings", values, method="patch", HTTP_IF_MATCH=d.tag(event, "settings")
    )


def test_create_no_date_and_idempotency(logged, user):
    key = str(uuid.uuid4())
    body = {"title": "No date", "timezone": "Europe/Berlin"}
    first = call(logged, "/events", body, key=key)
    again = call(logged, "/events", body, key=key)
    assert first.status_code == 201 and first.json() == again.json()
    assert first["ETag"] == again["ETag"]
    assert first.json()["starts_at"] is None and first.json()["lifecycle"] == "draft"
    assert Membership.objects.get().account == user and Event.objects.count() == 1
    assert call(logged, "/events", {**body, "title": "Different"}, key=key).status_code == 409


@pytest.mark.parametrize(
    "data",
    [
        {"title": ""},
        {"timezone": "Invalid/Zone"},
        {"owner_id": str(uuid.uuid4())},
        {"starts_at": "2026-11-01T12:00:00"},
        {"ends_at": "2026-11-01T12:00:00Z"},
        {"starts_at": "2026-11-02T12:00:00Z", "ends_at": "2026-11-01T12:00:00Z"},
    ],
)
def test_event_validation(logged, data):
    response = call(logged, "/events", {"title": "Event", "timezone": "Europe/Berlin", **data})
    assert response.status_code == 422, response.content


def test_dst_nonexistent_and_ambiguous(logged):
    body = {"title": "DST", "timezone": "Europe/Berlin", "starts_local": "2027-03-28T02:30"}
    response = call(logged, "/events", body)
    assert response.status_code == 422 and response.json()["code"] == "LOCAL_TIME_INVALID"
    body["starts_local"] = "2027-10-31T02:30"
    assert call(logged, "/events", body).json()["code"] == "LOCAL_TIME_AMBIGUOUS"
    a = call(logged, "/events", {**body, "starts_fold": 0}).json()["starts_at"]
    b = call(logged, "/events", {**body, "starts_fold": 1}).json()["starts_at"]
    assert a != b


def test_unverified_no_event_permissions(logged, user):
    user.email_verified_at = None
    user.save()
    assert call(logged, "/events", {"title": "Event", "timezone": "Europe/Berlin"}).status_code == 403


def test_draft_management_invitation(logged, user, another):
    event = Event.objects.create(owner=user, title="Draft")
    Membership.objects.create(event=event, account=user, state="accepted", rsvp="yes")
    other, client = another()
    assert (
        call(
            logged,
            f"/events/{event.pk}/invitations",
            {"purpose": "participation", "target_account_id": str(other.pk)},
        ).status_code
        == 409
    )
    result = invite(logged, event, other, "management", "coorganizer")
    assert client.get(f"/api/v1/events/{event.pk}").status_code == 404
    assert client.get("/api/v1/me/invitations").json()["items"][0]["id"] == result["invitation"]["id"]
    member = Membership.objects.get(event=event, account=other)
    assert (
        call(client, f"/events/{event.pk}/participation", {"response": "yes"}, obj=member).status_code == 200
    )
    assert client.get(f"/api/v1/events/{event.pk}").status_code == 200
    assert (
        call(
            client,
            f"/events/{event.pk}/roles",
            event.policy,
            method="put",
            HTTP_IF_MATCH=d.tag(event, "policy"),
        ).status_code
        == 403
    )


def test_member_default_write_and_field_permissions(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    assert (
        call(client, f"/events/{event.pk}", {"description": "Changed"}, method="patch", obj=event).status_code
        == 200
    )
    event.refresh_from_db()
    policy = json.loads(json.dumps(event.policy))
    policy["participant"]["event.schedule.write"] = False
    assert (
        call(
            logged, f"/events/{event.pk}/roles", policy, method="put", HTTP_IF_MATCH=d.tag(event, "policy")
        ).status_code
        == 200
    )
    event.refresh_from_db()
    assert (
        call(
            client, f"/events/{event.pk}", {"starts_at": "2026-12-01T12:00:00Z"}, method="patch", obj=event
        ).status_code
        == 403
    )
    assert (
        call(client, f"/events/{event.pk}", {"city": "Berlin"}, method="patch", obj=event).status_code == 200
    )
    event.refresh_from_db()
    assert configure(client, event, capacity=10).status_code == 403


def test_policy_dependency_and_unknown_keys(logged, event):
    policy = json.loads(json.dumps(event.policy))
    policy["participant"]["unknown"] = True
    assert (
        call(
            logged, f"/events/{event.pk}/roles", policy, method="put", HTTP_IF_MATCH=d.tag(event, "policy")
        ).status_code
        == 422
    )
    policy = json.loads(json.dumps(event.policy))
    policy["participant"]["members.view"] = False
    assert (
        call(
            logged, f"/events/{event.pk}/roles", policy, method="put", HTTP_IF_MATCH=d.tag(event, "policy")
        ).json()["code"]
        == "POLICY_DEPENDENCY"
    )


def test_revision_and_cross_resource_idempotency(logged, event, another):
    stale = d.tag(event)
    assert call(logged, f"/events/{event.pk}", {"title": "New"}, method="patch", obj=event).status_code == 200
    assert (
        call(
            logged, f"/events/{event.pk}", {"title": "Lost"}, method="patch", HTTP_IF_MATCH=stale
        ).status_code
        == 409
    )
    assert call(logged, f"/events/{event.pk}", {"title": "Missing"}, method="patch").status_code == 428
    a, ca = another()
    b, cb = another()
    ma = join(logged, event, a, ca)
    mb = join(logged, event, b, cb)
    key = str(uuid.uuid4())
    assert (
        call(
            logged,
            f"/events/{event.pk}/members/{ma.pk}",
            {"role": "coorganizer"},
            method="patch",
            obj=ma,
            key=key,
        ).status_code
        == 200
    )
    assert (
        call(
            logged,
            f"/events/{event.pk}/members/{mb.pk}",
            {"role": "coorganizer"},
            method="patch",
            obj=mb,
            key=key,
        ).status_code
        == 200
    )
    ma.refresh_from_db()
    mb.refresh_from_db()
    assert ma.role == mb.role == "coorganizer"


def test_ownership_offer_accept_revoke_and_old_owner_role(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    policy = json.loads(json.dumps(event.policy))
    policy["participant"] = {k: "none" if k == "finances.view" else False for k in policy["participant"]}
    event.refresh_from_db()
    assert (
        call(
            logged, f"/events/{event.pk}/roles", policy, method="put", HTTP_IF_MATCH=d.tag(event, "policy")
        ).status_code
        == 200
    )
    assert client.get(f"/api/v1/events/{event.pk}").status_code == 403
    result = call(
        logged,
        f"/events/{event.pk}/ownership",
        {"candidate_member_id": str(member.pk), "password": PASSWORD},
        obj=event,
    )
    assert result.status_code == 201, result.content
    event.refresh_from_db()
    assert client.get(f"/api/v1/events/{event.pk}/ownership").status_code == 200
    assert (
        call(
            client, f"/events/{event.pk}/ownership/accept", {"offer_id": result.json()["id"]}, obj=event
        ).status_code
        == 200
    )
    event.refresh_from_db()
    assert event.owner == other
    assert (
        Membership.objects.get(event=event, account_id=logged.get("/api/v1/me").json()["id"]).role
        == "coorganizer"
    )
    assert (
        call(
            logged, f"/events/{event.pk}/ownership/accept", {"offer_id": result.json()["id"]}, obj=event
        ).status_code
        == 410
    )
    old = Membership.objects.get(event=event, account_id=logged.get("/api/v1/me").json()["id"])
    result = call(
        client,
        f"/events/{event.pk}/ownership",
        {"candidate_member_id": str(old.pk), "password": PASSWORD},
        obj=event,
    )
    assert result.status_code == 201
    event.refresh_from_db()
    assert call(client, f"/events/{event.pk}/ownership", method="delete", obj=event).status_code == 200
    assert not OwnershipOffer.objects.filter(state="active").exists()


def test_owner_cannot_leave_or_remove_owner(logged, event):
    owner = event.memberships.get(account=event.owner)
    assert call(logged, f"/events/{event.pk}/leave", obj=owner).status_code == 409
    assert (
        call(
            logged, f"/events/{event.pk}/members/{owner.pk}", {"reason": "x"}, method="delete", obj=owner
        ).status_code
        == 403
    )


def test_lifecycle_and_purge(logged, event):
    for action, state in [
        ("complete", "completed"),
        ("archive", "archived"),
        ("reopen", "planning"),
        ("cancel", "cancelled"),
        ("reopen", "planning"),
    ]:
        event.refresh_from_db()
        response = call(logged, f"/events/{event.pk}/{action}", {"reason": "Synthetic reason"}, obj=event)
        assert response.status_code == 200, response.content
        assert response.json()["lifecycle"] == state
        if state == "archived":
            event.refresh_from_db()
            assert (
                call(
                    logged, f"/events/{event.pk}", {"title": "Read only"}, method="patch", obj=event
                ).status_code
                == 409
            )
    event.refresh_from_db()
    assert call(logged, f"/events/{event.pk}", method="delete", obj=event).status_code == 200
    assert logged.get(f"/api/v1/events/{event.pk}").status_code == 404
    maintain_events()
    maintain_events()
    assert not Event.objects.filter(pk=event.pk).exists()


def test_guest_preview_single_use_replay_and_cookie(logged, event):
    result = invite(logged, event)
    iid = result["invitation"]["id"]
    assert result["link"]["id"] == iid
    raw = result["link"]["token"]
    guest = APIClient()
    h = {"HTTP_X_INVITATION_TOKEN": raw}
    path = f"/guest-invitations/{iid}"
    assert guest.get("/api/v1" + path + "/preview", **h).status_code == 405
    preview = call(guest, path + "/preview", **h)
    assert preview.status_code == 200 and preview.json()["venue"] == preview.json()["online_url"] == ""
    assert set(preview.json()).isdisjoint({"members", "email", "account_id"})
    assert not InvitationToken.objects.get(digest=d.token_digest(raw)).used_at
    key = str(uuid.uuid4())
    first = call(guest, path + "/respond", {"response": "yes"}, key=key, **h)
    assert first.status_code == 200 and first.json()["state"] == "accepted"
    second = call(guest, path + "/respond", {"response": "yes"}, key=key, **h)
    assert first.json() == second.json() and GuestReplay.objects.count() == 1
    assert raw not in GuestReplay.objects.get().response_ciphertext
    assert call(guest, path + "/respond", {"response": "no"}, key=key, **h).status_code == 409
    assert call(guest, path + "/respond", {"response": "yes"}, **h).status_code == 410
    assert first.cookies[d.BROWSER_COOKIE]["httponly"]
    assert guest.get(f"/api/v1/events/{event.pk}").status_code == 401


def test_multiple_guest_claims_after_login_and_no_double_seats(logged, event, another):
    guest = APIClient()
    # Two different responses persist in the same browser collection.
    ids = []
    for response in ["yes", "no"]:
        result = invite(logged, event)
        iid = result["invitation"]["id"]
        h = {"HTTP_X_INVITATION_TOKEN": result["link"]["token"]}
        call(guest, f"/guest-invitations/{iid}/preview", **h)
        assert (
            call(guest, f"/guest-invitations/{iid}/respond", {"response": response}, **h).status_code == 200
        )
        ids.append(iid)
    assert GuestBrowser.objects.get().grants.count() == 2
    user, _ = another()
    call(guest, "/auth/login", {"email": user.email, "password": PASSWORD})
    inbox = guest.get("/api/v1/me/invitations").json()["items"]
    assert len(inbox) == 2 and all(i["claimable"] for i in inbox)
    before = d.occupied(event)
    first = call(guest, f"/guest-invitations/{ids[0]}/claim")
    assert first.status_code == 200 and first.json()["state"] == "accepted"
    assert d.occupied(event) == before
    # More recent explicit account yes wins over older guest no.
    existing = Membership.objects.get(event=event, account=user)
    existing.responded_at = timezone.now()
    existing.response_source = "personal"
    existing.save()
    assert call(guest, f"/guest-invitations/{ids[1]}/claim").status_code == 200
    assert event.memberships.filter(account=user).count() == 1
    assert event.memberships.get(account=user).rsvp == "yes"
    assert not GuestBrowser.objects.get().grants.exists()


def test_declined_claim_does_not_join_and_foreign_claim_rejected(logged, event, another):
    result = invite(logged, event)
    iid = result["invitation"]["id"]
    guest = APIClient()
    response = call(
        guest,
        f"/guest-invitations/{iid}/respond",
        {"response": "no"},
        HTTP_X_INVITATION_TOKEN=result["link"]["token"],
    )
    _, stranger = another()
    assert call(stranger, f"/guest-invitations/{iid}/claim").status_code == 410
    user, _ = another()
    call(guest, "/auth/login", {"email": user.email, "password": PASSWORD})
    linked = call(guest, f"/guest-invitations/{iid}/claim")
    assert linked.status_code == 200 and linked.json()["state"] == "declined"
    assert guest.get(f"/api/v1/events/{event.pk}").status_code == 404
    assert response.json()["claim_grant"]


def test_logout_clears_guest_proof(logged, event):
    guest = APIClient()
    result = invite(logged, event)
    call(
        guest,
        f"/guest-invitations/{result['invitation']['id']}/respond",
        {"response": "yes"},
        HTTP_X_INVITATION_TOKEN=result["link"]["token"],
    )
    assert GuestBrowser.objects.exists()
    assert call(guest, "/auth/logout").status_code == 200
    assert not GuestBrowser.objects.exists()


def test_guest_expired_rotated_and_cancelled(logged, event):
    result = invite(logged, event)
    iid = result["invitation"]["id"]
    inv = Invitation.objects.get(pk=iid)
    rotated = call(logged, f"/events/{event.pk}/invitations/{iid}/rotate", obj=inv)
    assert rotated.status_code == 200
    guest = APIClient()
    assert (
        call(
            guest, f"/guest-invitations/{iid}/preview", HTTP_X_INVITATION_TOKEN=result["link"]["token"]
        ).status_code
        == 410
    )
    token = InvitationToken.objects.get(digest=d.token_digest(rotated.json()["token"]))
    token.expires_at = timezone.now() - timedelta(seconds=1)
    token.save()
    assert (
        call(
            guest,
            f"/guest-invitations/{iid}/respond",
            {"response": "yes"},
            HTTP_X_INVITATION_TOKEN=rotated.json()["token"],
        ).status_code
        == 410
    )
    assert call(logged, f"/events/{event.pk}/cancel", {"reason": "Cancelled"}, obj=event).status_code == 200


def test_share_modes_rotation_and_downgrade(logged, event, another):
    assert (
        call(
            logged, f"/events/{event.pk}/visibility", {"visibility": "public"}, method="put", obj=event
        ).status_code
        == 422
    )
    assert (
        call(
            logged, f"/events/{event.pk}/visibility", {"visibility": "unlisted"}, method="put", obj=event
        ).status_code
        == 200
    )
    link = call(logged, f"/events/{event.pk}/share-link").json()
    h = {"HTTP_X_SHARE_TOKEN": link["token"]}
    path = f"/shared-invitations/{link['id']}"
    anon = APIClient()
    assert call(anon, path + "/preview", **h).json()["venue"] == ""
    assert call(anon, path + "/join", {"response": "yes"}, **h).status_code == 401
    user, client = another()
    assert call(client, path + "/join", {"response": "yes"}, **h).json()["state"] == "accepted"
    assert configure(logged, event, join_policy="request").status_code == 200
    second, c2 = another()
    assert call(c2, path + "/join", {"response": "yes"}, **h).json()["state"] == "requested"
    event.refresh_from_db()
    assert call(logged, f"/events/{event.pk}/share-link/rotate").status_code == 201
    assert call(anon, path + "/preview", **h).status_code == 410
    assert (
        call(
            logged, f"/events/{event.pk}/visibility", {"visibility": "personal"}, method="put", obj=event
        ).status_code
        == 200
    )
    assert event.memberships.get(account=user).state == "accepted"
    assert event.memberships.get(account=second).state == "declined"


def test_companions_capacity_and_fifo(logged, event, another):
    assert configure(logged, event, capacity=4, allow_companions=True).status_code == 200
    a, ca = another()
    ma = join(logged, event, a, ca)
    event.refresh_from_db()
    assert (
        call(
            ca, f"/events/{event.pk}/participation", {"response": "yes", "accompanying_adults": 1}, obj=ma
        ).status_code
        == 200
    )
    ma.refresh_from_db()
    assert configure(logged, event, capacity=2).status_code == 409
    assert (
        call(
            ca, f"/events/{event.pk}/participation", {"response": "yes", "accompanying_adults": 3}, obj=ma
        ).status_code
        == 409
    )
    b, cb = another()
    invite(logged, event, b)
    mb = Membership.objects.get(event=event, account=b)
    assert (
        call(
            cb, f"/events/{event.pk}/participation", {"response": "yes", "accompanying_adults": 1}, obj=mb
        ).json()["state"]
        == "waitlisted"
    )
    c, cc = another()
    invite(logged, event, c)
    mc = Membership.objects.get(event=event, account=c)
    assert (
        call(cc, f"/events/{event.pk}/participation", {"response": "yes"}, obj=mc).json()["state"]
        == "waitlisted"
    )
    assert call(ca, f"/events/{event.pk}/leave", obj=ma).status_code == 200
    mb.refresh_from_db()
    mc.refresh_from_db()
    assert mb.state == "offered" and mc.state == "offered"
    assert d.occupied(event) == 4
    assert call(cb, f"/events/{event.pk}/participation/offer", obj=mb).json()["state"] == "accepted"


def test_offer_expiry_pauses_and_resume(logged, event, another):
    configure(logged, event, capacity=1)
    user, client = another()
    invite(logged, event, user)
    member = Membership.objects.get(event=event, account=user)
    assert (
        call(client, f"/events/{event.pk}/participation", {"response": "yes"}, obj=member).json()["state"]
        == "waitlisted"
    )
    configure(logged, event, capacity=2)
    member.refresh_from_db()
    assert member.state == "offered"
    WaitlistEntry.objects.filter(member=member).update(offer_expires_at=timezone.now() - timedelta(seconds=1))
    maintain_events()
    member.refresh_from_db()
    assert member.state == "waitlisted" and member.waitlist.paused
    assert call(client, f"/events/{event.pk}/participation/offer", obj=member).status_code == 410
    assert call(client, f"/events/{event.pk}/participation/waitlist/resume", obj=member).status_code == 200
    member.refresh_from_db()
    assert member.state == "offered"


def test_contact_notes_blocks_and_discovery(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    result = call(
        logged,
        "/me/contacts",
        {"target_account_id": str(other.pk), "label": "Private label", "note": "PRIVATE NOTE"},
    )
    assert result.status_code == 201
    assert "PRIVATE NOTE" not in client.get(f"/api/v1/events/{event.pk}/members").content.decode()
    assert (
        call(client, "/me/contacts", {"email": "third@example.invalid", "label": "Blocked"}).status_code
        == 409
    )
    assert call(logged, f"/events/{event.pk}/complete", obj=event).status_code == 200
    assert logged.get("/api/v1/me/contact-suggestions").json()["items"]
    block = call(client, "/me/blocks", {"scope": "organizer", "organizer_id": str(event.owner_id)})
    assert block.status_code == 201
    assert logged.get("/api/v1/accounts?nickname=" + other.nickname).json()["items"] == []
    assert logged.get("/api/v1/me/contact-suggestions").json()["items"] == []
    assert logged.get("/api/v1/me/contacts").json()["items"][0]["profile"] is None
    assert client.get(f"/api/v1/events/{event.pk}").status_code == 200
    assert client.get("/api/v1/me/contacts").json()["items"] == []
    rule = BlockRule.objects.get()
    assert call(client, f"/me/blocks/{rule.pk}", method="delete", obj=rule).status_code == 200
    member.refresh_from_db()
    assert member.state == "accepted"


def test_remove_revokes_next_request_and_no_foreign_uuid(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    assert (
        call(
            client,
            f"/events/{event.pk}/members/{uuid.uuid4()}",
            {"role": "coorganizer"},
            method="patch",
            obj=member,
        ).status_code
        == 403
    )
    assert (
        call(
            logged,
            f"/events/{event.pk}/members/{member.pk}",
            {"reason": "Removed"},
            method="delete",
            obj=member,
        ).status_code
        == 200
    )
    assert client.get(f"/api/v1/events/{event.pk}").status_code == 404
    member.refresh_from_db()
    assert (
        call(client, f"/events/{event.pk}/participation", {"response": "yes"}, obj=member).status_code == 410
    )


def test_event_outbox_retains_intent_if_broker_fails(logged, event, django_capture_on_commit_callbacks):
    with (
        patch("events.tasks.maintain_events.delay", side_effect=RuntimeError) as notify,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert (
            call(logged, f"/events/{event.pk}", {"title": "Outbox"}, method="patch", obj=event).status_code
            == 200
        )
    assert (
        notify.called
        and EventOutbox.objects.filter(event=event, kind="event.updated", processed_at__isnull=True).exists()
    )


def test_owner_keeps_rights_when_coorganizer_policy_changes(logged, event):
    policy = json.loads(json.dumps(event.policy))
    for k in policy["coorganizer"]:
        policy["coorganizer"][k] = "none" if k == "finances.view" else False
    assert (
        call(
            logged, f"/events/{event.pk}/roles", policy, method="put", HTTP_IF_MATCH=d.tag(event, "policy")
        ).status_code
        == 200
    )
    assert (
        call(
            logged, f"/events/{event.pk}", {"city": "Owner still edits"}, method="patch", obj=event
        ).status_code
        == 200
    )


def test_scale_pagination_privacy_and_cursor_scope(logged, event, another):
    rows = []
    for i in range(999):
        user = Account(nickname=f"scale_{i}", display_name=f"Synthetic {i}", email_verified_at=timezone.now())
        user.set_email(f"scale-{i}@example.invalid")
        user.set_unusable_password()
        rows.append(user)
    Account.objects.bulk_create(rows)
    Membership.objects.bulk_create(
        [Membership(event=event, account=a, state="accepted", rsvp="yes") for a in rows[:199]]
    )
    assert Account.objects.count() == 1000
    cursor = None
    found = set()
    first_cursor = None
    while True:
        response = logged.get(f"/api/v1/events/{event.pk}/members", {"cursor": cursor} if cursor else {})
        assert response.status_code == 200 and "@example.invalid" not in response.content.decode()
        page = response.json()
        found.update(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
        if not first_cursor:
            first_cursor = cursor
        if not cursor:
            break
    assert len(found) == 200 and len(event.memberships.all()) == 200
    assert logged.get("/api/v1/me/contacts", {"cursor": first_cursor}).status_code == 422
    other, client = another()
    assert client.get(f"/api/v1/events/{event.pk}/members", {"cursor": first_cursor}).status_code == 404


def test_request_approval_reject_and_reorder(logged, event, another):
    configure(logged, event, join_policy="request", capacity=1)
    call(logged, f"/events/{event.pk}/visibility", {"visibility": "unlisted"}, method="put", obj=event)
    link = call(logged, f"/events/{event.pk}/share-link").json()
    members = []
    for _ in range(2):
        user, client = another()
        result = call(
            client,
            f"/shared-invitations/{link['id']}/join",
            {"response": "yes"},
            HTTP_X_SHARE_TOKEN=link["token"],
        )
        assert result.json()["state"] == "requested"
        member = event.memberships.get(account=user)
        assert (
            call(logged, f"/events/{event.pk}/members/{member.pk}/approve", obj=member).json()["state"]
            == "waitlisted"
        )
        members.append(member)
    result = call(
        logged,
        f"/events/{event.pk}/waitlist/reorder",
        {"ids": [str(members[1].pk), str(members[0].pk)], "reason": "Synthetic reordering"},
        obj=event,
    )
    assert result.status_code == 200
    assert list(WaitlistEntry.objects.order_by("queued_at").values_list("member_id", flat=True)) == [
        members[1].pk,
        members[0].pk,
    ]
    third, client = another()
    call(
        client,
        f"/shared-invitations/{link['id']}/join",
        {"response": "yes"},
        HTTP_X_SHARE_TOKEN=link["token"],
    )
    member = event.memberships.get(account=third)
    assert (
        call(
            logged,
            f"/events/{event.pk}/members/{member.pk}/reject",
            {"reason": "Synthetic rejection"},
            obj=member,
        ).json()["state"]
        == "declined"
    )


def test_block_prevents_new_invites_but_remains_after_contact_deletion(logged, event, another):
    other, client = another()
    contact = call(logged, "/me/contacts", {"target_account_id": str(other.pk), "label": "Private"}).json()
    assert (
        call(client, "/me/blocks", {"scope": "organizer", "organizer_id": str(event.owner_id)}).status_code
        == 201
    )
    assert (
        call(
            logged,
            f"/events/{event.pk}/invitations",
            {"purpose": "participation", "target_account_id": str(other.pk)},
        ).status_code
        == 409
    )
    obj = PersonalContact.objects.get(pk=contact["id"])
    assert call(logged, f"/me/contacts/{obj.pk}", method="delete", obj=obj).status_code == 200
    assert BlockRule.objects.exists()


def test_guest_offer_can_be_accepted_and_expired_claim_is_denied(logged, event, another):
    configure(logged, event, capacity=1)
    result = invite(logged, event)
    guest = APIClient()
    iid = result["invitation"]["id"]
    response = call(
        guest,
        f"/guest-invitations/{iid}/respond",
        {"response": "yes"},
        HTTP_X_INVITATION_TOKEN=result["link"]["token"],
    )
    assert response.json()["state"] == "waitlisted"
    configure(logged, event, capacity=2)
    offer = Invitation.objects.get(event=event, purpose="seat_offer")
    token = offer.tokens.get(purpose="guest_offer")
    path = f"/guest-invitations/{offer.pk}/respond"
    headers = {"HTTP_X_INVITATION_TOKEN": token_value(token)}
    key = str(uuid.uuid4())
    Account.objects.filter(pk=event.owner_id).update(state="deletion_pending")
    blocked = call(guest, path, {"response": "yes"}, key=key, **headers)
    assert blocked.status_code == 409 and blocked.json()["code"] == "EVENT_READ_ONLY"
    token.refresh_from_db()
    assert token.used_at is None
    Account.objects.filter(pk=event.owner_id).update(state="active")
    assert call(guest, path, {"response": "yes"}, key=key, **headers).json()["state"] == "accepted"
    Account.objects.filter(pk=event.owner_id).update(state="deletion_pending")
    replay = call(guest, path, {"response": "yes"}, key=key, **headers)
    assert replay.status_code == 409 and replay.json()["code"] == "EVENT_READ_ONLY"
    Account.objects.filter(pk=event.owner_id).update(state="active")
    InvitationToken.objects.filter(purpose="guest_claim").update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    user, _ = another()
    call(guest, "/auth/login", {"email": user.email, "password": PASSWORD})
    assert call(guest, f"/guest-invitations/{offer.pk}/claim").status_code == 410


@pytest.mark.django_db(transaction=True)
def test_guest_response_waits_for_owner_deletion(event, logged, user):
    invitation = invite(logged, event)
    path = f"/guest-invitations/{invitation['invitation']['id']}/respond"
    headers = {"HTTP_X_INVITATION_TOKEN": invitation["link"]["token"]}
    acquiring_owner = ThreadEvent()

    def observe_owner_lock(execute, sql, params, many, context):
        if '"accounts_account"' in sql and "FOR UPDATE" in sql:
            acquiring_owner.set()
        return execute(sql, params, many, context)

    def respond():
        try:
            with connection.execute_wrapper(observe_owner_lock):
                return call(APIClient(), path, {"response": "yes"}, **headers)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Account.objects.select_for_update().get(pk=user.pk)
            response = pool.submit(respond)
            assert acquiring_owner.wait(timeout=10)
            Account.objects.filter(pk=user.pk).update(state="deletion_pending")
        blocked = response.result(timeout=10)
    assert blocked.status_code == 409 and blocked.json()["code"] == "EVENT_READ_ONLY"


@pytest.mark.django_db(transaction=True)
def test_twenty_concurrent_requests_last_seat(user):
    event = Event.objects.create(owner=user, title="Race", lifecycle="planning", capacity=2)
    Membership.objects.create(event=event, account=user, state="accepted", rsvp="yes")
    people = [
        Account(nickname=f"race_{i}", display_name=f"Race {i}", email_verified_at=timezone.now())
        for i in range(20)
    ]
    for i, person in enumerate(people):
        person.set_email(f"race-{i}@example.invalid")
        person.set_unusable_password()
    Account.objects.bulk_create(people)
    members = [Membership.objects.create(event=event, account=p) for p in people]
    barrier = Barrier(20)

    def accept(mid):
        close_old_connections()
        try:
            barrier.wait(timeout=20)
            with transaction.atomic():
                locked = Event.objects.select_for_update().get(pk=event.pk)
                member = Membership.objects.get(pk=mid)
                d.change_rsvp(locked, member, {"response": "yes"})
                return member.state
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(accept, [m.pk for m in members]))
    assert results.count("accepted") == 1 and results.count("waitlisted") == 19
    assert d.occupied(event) == 2


@pytest.mark.django_db(transaction=True)
def test_twenty_concurrent_ownership_accepts(logged, event, another):
    target, client = another()
    member = join(logged, event, target, client)
    offer = call(
        logged,
        f"/events/{event.pk}/ownership",
        {
            "candidate_member_id": str(member.pk),
            "password": PASSWORD,
        },
        obj=event,
    )
    assert offer.status_code == 201
    etag = offer["ETag"]
    cookies = client.cookies.copy()
    barrier = Barrier(20)

    def accept(_):
        close_old_connections()
        try:
            worker = APIClient()
            worker.cookies = cookies.copy()
            barrier.wait(timeout=20)
            return call(
                worker,
                f"/events/{event.pk}/ownership/accept",
                {"offer_id": offer.json()["id"]},
                HTTP_IF_MATCH=etag,
            ).status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(accept, range(20)))
    assert results.count(200) == 1 and results.count(409) == 19
    event.refresh_from_db()
    assert event.owner_id == target.pk
    assert OwnershipOffer.objects.filter(event=event, state="accepted").count() == 1


def test_guest_capability_requires_same_origin_json(logged, event):
    created = invite(logged, event)
    client = APIClient()
    path = f"/guest-invitations/{created['invitation']['id']}/respond"
    headers = {"HTTP_X_INVITATION_TOKEN": created["link"]["token"]}
    assert (
        call(client, path, {"response": "yes"}, HTTP_ORIGIN="https://foreign.invalid", **headers).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1" + path, {"response": "yes"}, HTTP_ORIGIN=settings.PUBLIC_ORIGIN, **headers
        ).status_code
        == 415
    )
    assert Membership.objects.get(pk=created["invitation"]["membership_id"]).state == "invited"


def test_suggestions_disappear_when_members_permission_revoked(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    assert client.get("/api/v1/me/contact-suggestions").json()["items"] == []

    assert call(logged, f"/events/{event.pk}/complete", obj=event).status_code == 200
    assert client.get("/api/v1/me/contact-suggestions").json()["items"]
    policy = json.loads(json.dumps(event.policy))
    policy["participant"]["members.view"] = False
    policy["participant"]["tasks.assign"] = False
    event.refresh_from_db()
    assert (
        call(
            logged, f"/events/{event.pk}/roles", policy, method="put", HTTP_IF_MATCH=d.tag(event, "policy")
        ).status_code
        == 200
    )
    assert client.get("/api/v1/me/contact-suggestions").json()["items"] == []


def test_manual_offer_cannot_skip_fifo_head(logged, event, another):
    assert configure(logged, event, capacity=2, allow_companions=True, max_companions=3).status_code == 200
    first, first_client = another()
    invite(logged, event, first)
    head = Membership.objects.get(event=event, account=first)
    assert (
        call(
            first_client,
            f"/events/{event.pk}/participation",
            {"response": "yes", "accompanying_adults": 2},
            obj=head,
        ).json()["state"]
        == "waitlisted"
    )
    second, second_client = another()
    invite(logged, event, second)
    tail = Membership.objects.get(event=event, account=second)
    assert (
        call(second_client, f"/events/{event.pk}/participation", {"response": "yes"}, obj=tail).json()[
            "state"
        ]
        == "waitlisted"
    )
    assert call(logged, f"/events/{event.pk}/waitlist/{tail.pk}/offer", obj=tail).status_code == 409
    assert d.occupied(event) == 1
