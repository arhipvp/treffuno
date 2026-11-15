import json
import zipfile

import pytest
from django.utils import timezone
from django_otp.oath import TOTP
from rest_framework.test import APIClient
from test_discussion_races import parallel
from test_discussions import base, general
from test_events import PASSWORD, call, configure, invite, join
from test_events import another as another
from test_events import event as event
from test_finances import balances, paid
from test_materials import file_ready, image_bytes
from test_materials import isolate_files as isolate_files

from accounts.models import Account, AccountAudit
from data_rights import deletion, exporting, staff, tasks
from data_rights.models import DeletionRequest, ExportJob
from discussions.models import Message
from events.models import Event, Membership
from events.tasks import maintain_events
from materials.tasks import process_media
from notifications.models import Notice

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def rights_storage(isolate_files, tmp_path, settings, monkeypatch):
    settings.EXPORT_ROOT = tmp_path / "exports"
    settings.EXPORT_ROOT.mkdir()
    usage = type("Usage", (), {"total": 10**12, "free": 10**11 * 8})()
    monkeypatch.setattr(exporting.shutil, "disk_usage", lambda path: usage)
    monkeypatch.setattr(tasks.maintain, "delay", lambda: None)


def export(client, scope="account", format="json", event=None, key=None):
    payload = {"scope": scope, "format": format}
    if event:
        payload["event_id"] = str(event.pk)
    response = call(client, "/exports", payload, key=key)
    assert response.status_code == 202, response.content
    return ExportJob.objects.get(pk=response.json()["id"])


def download(client, row):
    return client.get(f"/api/v1/exports/{row.pk}/download")


def test_account_export_is_private_idempotent_and_expires(logged, user, event, another):
    _, other = another()
    AccountAudit.objects.create(account=user, action="profile.updated", reference=user.pk)
    row = export(logged, key="ed3305d2-a40b-41c1-970b-a39a7fca2ac2")
    assert export(logged, key="ed3305d2-a40b-41c1-970b-a39a7fca2ac2").pk == row.pk
    assert download(logged, row).status_code == 410
    assert download(other, row).status_code == 404
    tasks.maintain()
    row.refresh_from_db()
    assert row.state == "ready", row.failure
    assert Notice.objects.filter(recipient=user, kind="export_ready").count() == 1
    data = json.loads(exporting.path(row).read_bytes())
    assert data["profile"]["email"] == user.email
    assert "tokens" not in data and "password" not in data["profile"]
    assert any(row["action"] == "profile.updated" for row in data["account_actions"])
    assert all("reference" not in row for row in data["account_actions"])
    result = download(logged, row)
    assert result.status_code == 200 and result["Cache-Control"] == "private, no-store"
    ExportJob.objects.filter(pk=row.pk).update(expires_at=timezone.now(), purge_at=timezone.now())
    assert download(logged, row).status_code == 410
    tasks.maintain()
    assert not exporting.path(row).exists()
    assert logged.get("/api/v1/exports").json()["items"][0]["state"] == "expired"


def test_export_does_not_publish_if_account_is_purged_during_generation(logged, user, monkeypatch):
    row = export(logged)
    assert call(logged, "/me/deletion", {"scope": "account", "password": PASSWORD}).status_code == 202
    request = DeletionRequest.objects.get(account_id=user.pk)
    write = exporting.write

    def purge_after_write(job, payload, content, target):
        write(job, payload, content, target)
        assert deletion.purge_account(request)

    monkeypatch.setattr(exporting, "write", purge_after_write)
    tasks.maintain()
    assert not ExportJob.objects.filter(pk=row.pk).exists()
    assert not exporting.path(row).exists()
    assert not exporting.path(row, partial=True).exists()


def test_event_export_acl_and_formula_protection(logged, event, another):
    account, client = another()
    member = join(logged, event, account, client)
    owner = Membership.objects.get(event=event, account=event.owner)
    assert configure(logged, event, share_policy="immediate").status_code == 200
    paid(logged, event, owner, [owner, member], amount=455)
    assert (
        call(client, "/exports", {"scope": "event", "format": "json", "event_id": str(event.pk)}).status_code
        == 403
    )
    policy = event.policy.copy()
    policy["participant"].update({"event.export": True, "finances.view": "own"})
    Event.objects.filter(pk=event.pk).update(policy=policy, title="=Synthetic")
    row = export(client, "event", "csv", event)
    tasks.maintain()
    result = exporting.path(row).read_text(encoding="utf8")
    assert "'=Synthetic" in result
    assert event.owner.email not in result
    assert download(client, row).status_code == 200
    policy["participant"]["finances.view"] = "none"
    Event.objects.filter(pk=event.pk).update(policy=policy)
    assert download(client, row).status_code == 410
    policy["participant"]["event.export"] = False
    Event.objects.filter(pk=event.pk).update(policy=policy)
    assert download(client, row).status_code == 403


def test_album_zip_is_revoked_when_photo_is_removed(logged, event):
    file = file_ready(logged, event, "album", event.pk, "album", image_bytes(), "photo.jpg", "image/jpeg")
    attached = call(logged, base(event) + "/photos", {"attachment_id": str(file.pk), "caption": "Caption"})
    assert attached.status_code == 201, attached.content
    row = export(logged, "photos", "zip", event)
    tasks.maintain()
    row.refresh_from_db()
    assert row.state == "ready", row.failure
    with zipfile.ZipFile(exporting.path(row)) as archive:
        data = json.loads(archive.read("manifest.json"))
        assert data["photos"][0]["caption"] == "Caption"
        assert archive.read(data["photos"][0]["name"]).startswith(b"RIFF")
    assert download(logged, row).status_code == 200
    assert (
        call(
            logged,
            base(event) + "/photos/" + attached.json()["id"],
            {},
            method="delete",
            HTTP_IF_MATCH=attached.json()["etag"],
        ).status_code
        == 200
    )
    assert download(logged, row).status_code == 410


def test_deletion_restricts_sessions_and_can_transfer_before_grace(logged, user, event, another):
    candidate, candidate_client = another()
    member = join(logged, event, candidate, candidate_client)
    another_event = call(
        logged, "/events", {"title": "Remaining synthetic event", "timezone": "Europe/Berlin"}
    )
    assert another_event.status_code == 201
    pending = invite(logged, event)
    guest = APIClient()
    response_path = f"/guest-invitations/{pending['invitation']['id']}/respond"
    guest_headers = {"HTTP_X_INVITATION_TOKEN": pending["link"]["token"]}
    first = call(logged, "/me/deletion", {"scope": "account", "password": PASSWORD})
    assert first.status_code == 202, first.content
    assert logged.get("/api/v1/me").status_code == 401
    denied = call(guest, response_path, {"response": "yes"}, **guest_headers)
    assert denied.status_code == 409 and denied.json()["code"] == "EVENT_READ_ONLY"
    assert candidate_client.get(f"/api/v1/events/{event.pk}").status_code == 200
    assert call(logged, "/auth/login", {"email": user.email, "password": PASSWORD}).status_code == 200
    assert logged.get("/api/v1/events").status_code == 403
    assert logged.get("/api/v1/auth/csrf").status_code == 200
    repeat = call(logged, "/me/deletion", {"scope": "account", "password": PASSWORD})
    assert repeat.json()["due_at"] == first.json()["due_at"]
    assert len(repeat.json()["owned_events"]) == 2
    assert Notice.objects.filter(recipient=candidate, kind="owner_deletion").count() == 1
    transferred_export = export(logged, "event", "json", event)
    tasks.maintain()
    assert download(logged, transferred_export).status_code == 200
    export(logged)
    offer = call(
        logged,
        base(event) + "/ownership",
        {"candidate_member_id": str(member.pk), "password": PASSWORD},
        obj=event,
    )
    assert offer.status_code == 201, offer.content
    accepted = call(
        candidate_client, base(event) + "/ownership/accept", {"offer_id": offer.json()["id"]}, obj=event
    )
    assert accepted.status_code == 200, accepted.content
    assert call(guest, response_path, {"response": "yes"}, **guest_headers).json()["state"] == "accepted"
    assert download(logged, transferred_export).status_code in (403, 410)
    DeletionRequest.objects.update(grace_until=timezone.now())
    tasks.maintain()
    maintain_events()
    tasks.maintain()
    assert Event.objects.filter(pk=event.pk, owner=candidate).exists()
    assert not Event.objects.filter(pk=another_event.json()["id"]).exists()
    assert not Account.objects.filter(pk=user.pk).exists()


def test_erasure_preserves_financial_totals_and_tombstones(logged, user, event, another):
    account, client = another()
    member = join(logged, event, account, client)
    owner = Membership.objects.get(event=event, account=user)
    assert configure(logged, event, share_policy="immediate").status_code == 200
    paid(logged, event, owner, [owner, member])
    channel = general(event)
    assert (
        call(client, base(event) + f"/channels/{channel.pk}/messages", {"body": "Sensitive body"}).status_code
        == 201
    )
    uploaded = file_ready(client, event, "album", event.pk, "album", image_bytes(), "old.jpg", "image/jpeg")
    assert (
        call(
            client, base(event) + "/photos", {"attachment_id": str(uploaded.pk), "caption": "Private"}
        ).status_code
        == 201
    )
    before = balances(logged, event)
    assert sum(before.values()) == 0
    result = call(client, "/me/deletion", {"scope": "account", "password": PASSWORD})
    assert result.status_code == 202
    snapshot = DeletionRequest.objects.values().get(account_id=account.pk)
    snapshot["completed_at"] = timezone.now()
    deletion.restore_erasure([snapshot])
    tasks.maintain()
    for _ in range(4):
        process_media()
    tasks.maintain()
    member.refresh_from_db()
    message = Message.objects.get(channel=channel)
    assert member.account_id is None and member.state == "removed"
    assert message.deleted and not message.body and message.author_id is None
    assert not Account.objects.filter(pk=account.pk).exists()
    assert DeletionRequest.objects.get(pk=account.pk).completed_at
    after = balances(logged, event)
    assert before == after and sum(after.values()) == 0


def test_staff_required_and_recovery_is_single_use(logged, user, another):
    assert logged.get("/api/v1/staff/status").status_code == 404
    Account.objects.filter(pk=user.pk).update(is_staff=True)
    user.refresh_from_db()
    secret, codes = staff.provision(user, False)
    assert logged.get("/api/v1/staff/status").json()["code"] == "MFA_REQUIRED"
    sample = str(TOTP(secret, step=30, digits=6).token()).zfill(6)
    assert call(logged, "/auth/mfa/verify", {"kind": "totp", "code": sample}).status_code == 200
    assert logged.get("/api/v1/staff/status").json()["database"] == "ok"
    assert call(logged, "/auth/mfa/verify", {"kind": "totp", "code": sample}).status_code == 403
    assert call(logged, "/auth/mfa/verify", {"kind": "recovery", "code": codes[0]}).status_code == 200
    staff.revoke(user)
    assert logged.get("/api/v1/staff/status").status_code == 404
    Account.objects.filter(pk=user.pk).update(is_staff=True)
    assert logged.get("/api/v1/staff/status").json()["code"] == "MFA_REQUIRED"


def test_mfa_rate_limit_counts_failed_codes_only(logged, user):
    Account.objects.filter(pk=user.pk).update(is_staff=True)
    _, codes = staff.provision(user, False)
    for index in range(5):
        assert call(logged, "/auth/mfa/verify", {"kind": "totp", "code": "invalid"}).status_code == 403
        if index < 4:
            valid = call(logged, "/auth/mfa/verify", {"kind": "recovery", "code": codes[index]})
            assert valid.status_code == 200
    limited = call(logged, "/auth/mfa/verify", {"kind": "recovery", "code": codes[4]})
    assert limited.status_code == 429


@pytest.mark.django_db(transaction=True)
def test_parallel_staff_verification_in_distinct_sessions_consumes_token_once(logged, user):
    Account.objects.filter(pk=user.pk).update(is_staff=True)
    user.refresh_from_db()
    secret, codes = staff.provision(user, False)
    first, second = APIClient(), APIClient()
    for client in (first, second):
        assert call(client, "/auth/login", {"email": user.email, "password": PASSWORD}).status_code == 200
        assert client.get("/api/v1/staff/status").json()["code"] == "MFA_REQUIRED"
    otp = str(TOTP(secret, step=30, digits=6).token()).zfill(6)
    for kind, code in (("totp", otp), ("recovery", codes[0])):
        payload = {"kind": kind, "code": code}
        result = parallel(
            [
                lambda payload=payload: call(first, "/auth/mfa/verify", payload).status_code,
                lambda payload=payload: call(second, "/auth/mfa/verify", payload).status_code,
            ]
        )
        assert sorted(result) == [200, 403]
