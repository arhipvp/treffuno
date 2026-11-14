import hashlib
import io
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from threading import Event as Signal

import pytest
from django.utils import timezone
from PIL import Image
from test_discussion_races import actor, parallel
from test_discussions import base, general
from test_events import another as another
from test_events import call, join
from test_events import event as event
from test_finances import expense, paid, update

from materials.models import Attachment
from materials.storage import blob
from materials.tasks import process_media

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolate_files(tmp_path, settings, monkeypatch):
    settings.PRIVATE_STORAGE_ROOT = tmp_path
    for path in ["ready", "quarantine", "derivatives"]:
        (tmp_path / path).mkdir()
    monkeypatch.setattr("materials.tasks.process_media.delay", lambda: None)
    monkeypatch.setattr("materials.validation.scan", lambda path: None)


def reserve(client, event, kind, context, binding, content, name, mime, **kwargs):
    return call(
        client,
        base(event) + "/attachments" if event else "/me/avatar/uploads",
        {
            "context_type": kind,
            "context_id": str(context),
            "binding_kind": binding,
            "display_name": name,
            "mime": mime,
            "byte_size": len(content),
        },
        **kwargs,
    )


def upload(client, item, body, key=None, digest=None):
    digest = digest or hashlib.sha256(body).hexdigest()
    from django.conf import settings

    return client.put(
        f"/api/v1/attachments/{item['id']}/content",
        body,
        content_type="application/octet-stream",
        HTTP_ORIGIN=settings.PUBLIC_ORIGIN,
        HTTP_X_CONTENT_SHA256=digest,
        HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()),
        HTTP_IF_MATCH=item["etag"],
    )


def file_ready(client, event, kind, context, binding, content, name, mime):
    response = reserve(client, event, kind, context, binding, content, name, mime)
    assert response.status_code == 201, response.content
    item = response.json()
    response = upload(client, item, content)
    assert response.status_code == 200, response.content
    response = call(
        client,
        f"/attachments/{item['id']}/finalize",
        {
            "sha256": hashlib.sha256(content).hexdigest(),
        },
        HTTP_IF_MATCH=response.json()["etag"],
    )
    assert response.status_code == 200, response.content
    current = Attachment.objects.get(pk=item["id"])
    while current.state == "quarantined" and current.retry_at <= timezone.now():
        assert process_media()
        current.refresh_from_db()
    return current


def image_bytes():
    with io.BytesIO() as file:
        image = Image.new("RGB", (20, 12), "red")
        exif = image.getexif()
        exif[274] = 6
        exif[315] = "Private photographer"
        image.save(file, format="JPEG", exif=exif)
        return file.getvalue()


def test_message_attachment_privacy_and_purge(logged, event, another):
    account, client = another()
    member = join(logged, event, account, client)
    channel = general(event)
    item = file_ready(
        logged, event, "channel", channel.pk, "message", b"Test attachment", "note.txt", "text/plain"
    )
    path = f"/api/v1/attachments/{item.pk}/download"
    assert client.get(path).status_code == 404
    message = call(
        logged, base(event) + f"/channels/{channel.pk}/messages", {"attachment_ids": [str(item.pk)]}
    )
    assert message.status_code == 201, message.content
    assert len(message.json()["attachments"]) == 1
    response = client.get(path)
    assert response.status_code == 200
    assert response["Cache-Control"] == "private, no-store"
    assert response["Content-Disposition"].startswith("attachment")
    assert call(client, base(event) + "/leave", obj=member).status_code == 200
    assert client.get(path).status_code == 404
    item.refresh_from_db()
    assert call(logged, f"/attachments/{item.pk}", {}, method="delete", obj=item).status_code == 200
    assert logged.get(path).status_code == 404
    assert process_media()
    item.refresh_from_db()
    assert item.state == "deleted" and not blob(item, "ready").exists() and item.allocated_bytes == 0
    record = logged.get(f"/api/v1{base(event)}/messages/{message.json()['id']}").json()
    assert record["deleted"] and record["attachments"] == []


def test_scanner_failure_and_retry(logged, event, monkeypatch):
    from materials.validation import ScannerUnavailable

    def offline(path):
        raise ScannerUnavailable

    monkeypatch.setattr("materials.validation.scan", offline)
    item = file_ready(logged, event, "album", event.pk, "album", image_bytes(), "photo.jpg", "image/jpeg")
    assert item.state == "quarantined"
    assert logged.get(f"/api/v1/attachments/{item.pk}/download").status_code == 404
    monkeypatch.setattr("materials.validation.scan", lambda path: None)
    Attachment.objects.filter(pk=item.pk).update(retry_at=timezone.now())
    assert process_media()
    assert process_media()  # Release the source allocation after ready commits.
    item.refresh_from_db()
    assert item.state == "ready" and not blob(item, "quarantine").exists()
    with Image.open(blob(item, "ready")) as image:
        assert image.size == (12, 20) and not image.getexif()


def test_digest_and_replay(logged, event):
    channel = general(event)
    body = b"report"
    response = reserve(logged, event, "channel", channel.pk, "message", body, "a.txt", "text/plain")
    item = response.json()
    assert upload(logged, item, body, digest="0" * 64).status_code == 422
    key = str(uuid.uuid4())
    first = upload(logged, item, body, key=key)
    replay = upload(logged, item, body, key=key)
    assert first.status_code == replay.status_code == 200
    assert first["X-Operation-Id"] == replay["X-Operation-Id"]
    assert Attachment.objects.get(pk=item["id"]).allocated_bytes == len(body)
    final_key = str(uuid.uuid4())
    payload = {"sha256": hashlib.sha256(body).hexdigest()}
    path = f"/attachments/{item['id']}/finalize"
    done = call(logged, path, payload, key=final_key, HTTP_IF_MATCH=first["ETag"])
    assert done.status_code == 200
    assert process_media()
    again = call(logged, path, payload, key=final_key, HTTP_IF_MATCH=first["ETag"])
    assert again.status_code == 200
    assert again["X-Operation-Id"] == done["X-Operation-Id"]
    assert again.json()["state"] == "ready"


def test_disguised_and_active_document_rejected(logged, event):
    import pikepdf

    output = io.BytesIO()
    with pikepdf.new() as document:
        document.add_blank_page()
        document.Root.OpenAction = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS="app.alert('test')")
        document.save(output)
    channel = general(event)
    for content, name, mime in [
        (b"Not an image", "a.jpg", "image/jpeg"),
        (output.getvalue(), "a.pdf", "application/pdf"),
    ]:
        item = file_ready(logged, event, "channel", channel.pk, "message", content, name, mime)
        assert item.state == "rejected" and item.allocated_bytes == 0
        assert not blob(item, "ready").exists()


def office_bytes(unsafe=None):
    output = io.BytesIO()
    types = (
        '<Types><Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    relations = (
        '<Relationships><Relationship Type="http://schemas.openxmlformats.org/officeDocument/'
        '2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
    )
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as container:
        container.writestr("[Content_Types].xml", types)
        container.writestr("_rels/.rels", relations)
        container.writestr(
            "word/document.xml",
            '<document xmlns="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<body><p><r><t>Notes</t></r></p></body></document>",
        )
        if unsafe:
            container.writestr(*unsafe)
    return output.getvalue()


def test_office_relationships_and_expansion(logged, event):
    channel = general(event)
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    samples = [
        (None, "ready", ""),
        (("word/vbaProject.bin", b"test"), "rejected", "ACTIVE_DOCUMENT"),
        (
            (
                "word/_rels/document.xml.rels",
                '<Relationships><Relationship Target="https://example.invalid/x" TargetMode="External"/>'
                "</Relationships>",
            ),
            "rejected",
            "ACTIVE_DOCUMENT",
        ),
        (("word/data.xml", bytes(100 * 1024**2)), "rejected", "DOCUMENT_TOO_LARGE"),
    ]
    for unsafe, expected, reason in samples:
        item = file_ready(
            logged, event, "channel", channel.pk, "message", office_bytes(unsafe), "notes.docx", mime
        )
        assert (item.state, item.failure) == (expected, reason)
        if expected == "ready":
            assert process_media()


def test_heif_orientation_and_album_binding(logged, event):
    from pillow_heif import register_heif_opener

    register_heif_opener()
    image = Image.new("RGB", (64, 48), "#226344")
    exif = image.getexif()
    exif[274] = 6
    exif[315] = "Private photographer"
    output = io.BytesIO()
    image.save(output, format="HEIF", exif=exif.tobytes())
    item = file_ready(
        logged, event, "album", event.pk, "album", output.getvalue(), "garden.heic", "image/heic"
    )
    assert item.state == "ready"
    with Image.open(blob(item, "ready")) as ready:
        assert ready.format == "WEBP"
        assert ready.size == (48, 64)
        assert not ready.getexif()
    payload = {"attachment_id": str(item.pk), "caption": "Garden"}
    assert call(logged, base(event) + "/photos", payload).status_code == 201
    assert call(logged, base(event) + "/photos", payload).status_code == 422


def test_avatar_and_cover_inherit_event_access(logged, event, user, another):
    account, client = another()
    member = join(logged, event, account, client)
    pixels = image_bytes()
    avatar = file_ready(
        logged, None, "account_avatar", user.pk, "account_avatar", pixels, "avatar.jpg", "image/jpeg"
    )
    cover = file_ready(
        logged, event, "event_cover", event.pk, "event_cover", pixels, "cover.jpg", "image/jpeg"
    )
    profile = logged.get("/api/v1/me")
    assert (
        call(
            logged, "/me", {"avatar_id": str(avatar.pk)}, method="patch", HTTP_IF_MATCH=profile["ETag"]
        ).status_code
        == 200
    )
    assert (
        call(
            logged, base(event), {"cover_attachment_id": str(cover.pk)}, method="patch", obj=event
        ).status_code
        == 200
    )
    avatar_url = f"/api/v1/attachments/{avatar.pk}/download"
    cover_url = f"/api/v1/attachments/{cover.pk}/download"
    assert client.get(avatar_url).status_code == 404
    assert client.get(avatar_url, {"event_id": event.pk}).status_code == 200
    assert client.get(cover_url).status_code == 200
    assert call(client, base(event) + "/leave", obj=member).status_code == 200
    assert client.get(avatar_url, {"event_id": event.pk}).status_code == 404
    assert client.get(cover_url).status_code == 404
    assert logged.get(avatar_url).status_code == 200


def test_low_disk_preserves_existing_file(logged, event, monkeypatch):
    channel = general(event)
    item = file_ready(logged, event, "channel", channel.pk, "message", b"note", "note.txt", "text/plain")
    from collections import namedtuple

    disk = namedtuple("Disk", "total used free")
    monkeypatch.setattr("materials.storage.shutil.disk_usage", lambda path: disk(100, 81, 19))
    response = reserve(logged, event, "channel", channel.pk, "message", b"new", "note.txt", "text/plain")
    assert response.status_code == 507
    assert logged.get(f"/api/v1/attachments/{item.pk}/download").status_code == 200


def test_expired_reservation_remains_recoverable_after_worker_loss(logged, event):
    from datetime import timedelta

    from materials.tasks import next_item

    channel = general(event)
    response = reserve(logged, event, "channel", channel.pk, "message", b"new", "note.txt", "text/plain")
    now = timezone.now()
    Attachment.objects.filter(pk=response.json()["id"]).update(expires_at=now - timedelta(seconds=1))
    claimed = next_item()
    assert claimed.state == "deleting" and claimed.retry_at is not None
    Attachment.objects.filter(pk=claimed.pk).update(lease_until=now - timedelta(seconds=1))
    assert process_media()
    claimed.refresh_from_db()
    assert claimed.state == "deleted" and claimed.allocated_bytes == 0


def test_receipt_requires_current_financial_relation(logged, event, another):
    from test_discussions import set_policy

    def scope(value):
        policy = logged.get("/api/v1" + base(event) + "/roles").json()
        set_policy(
            logged,
            event,
            {
                "coorganizer": policy["coorganizer"],
                "participant": {
                    **policy["participant"],
                    "finances.view": value,
                    "finances.create": value != "none",
                },
            },
        )

    owner = event.memberships.get(account=event.owner)
    account, client = another()
    member = join(logged, event, account, client)
    spectator, third = another()
    join(logged, event, spectator, third)
    cost = paid(logged, event, owner, [owner, member])
    path = base(event) + "/costs/" + cost["id"]
    item = file_ready(
        logged, event, "cost_item", cost["id"], "cost_item", b"Receipt", "receipt.txt", "text/plain"
    )
    response = update(logged, path, cost, {"attachment_ids": [str(item.pk)]}, method="patch")
    assert response.status_code == 200, response.content
    download = f"/api/v1/attachments/{item.pk}/download"
    assert third.get(download).status_code == 200
    scope("own")
    assert client.get(download).status_code == 200
    assert third.get(download).status_code == 404
    scope("none")
    assert client.get(download).status_code == 200  # Current personal financial fact.
    assert third.get(download).status_code == 404
    assert call(client, base(event) + "/leave", obj=member).status_code == 200
    assert client.get(download).status_code == 200
    revised = update(
        logged,
        path + "/revisions",
        response.json(),
        {**expense(owner, [owner]), "reason": "Correct the participants"},
    )
    assert revised.status_code == 200, revised.content
    assert client.get(download).status_code == 404


def test_album_archive_and_event_purge(logged, event):
    from events.models import Event
    from events.tasks import maintain_events

    item = file_ready(logged, event, "album", event.pk, "album", image_bytes(), "photo.jpg", "image/jpeg")
    result = call(logged, base(event) + "/photos", {"attachment_id": str(item.pk), "caption": "Archive"})
    assert result.status_code == 201, result.content
    assert call(logged, base(event) + "/complete", obj=event).status_code == 200
    assert call(logged, base(event) + "/archive", obj=event).status_code == 200
    download = f"/api/v1/attachments/{item.pk}/download"
    assert logged.get(download).status_code == 200
    photo_path = base(event) + "/photos/" + result.json()["id"]
    assert (
        call(
            logged, photo_path, {"caption": "Edit"}, method="patch", HTTP_IF_MATCH=result["ETag"]
        ).status_code
        == 409
    )
    assert call(logged, base(event), method="delete", obj=event).status_code == 200
    assert logged.get(download).status_code == 404
    maintain_events()
    assert not Event.objects.filter(pk=event.pk).exists()
    assert process_media()
    item.refresh_from_db()
    assert item.state == "deleted"
    assert all(not blob(item, kind).exists() for kind in ("quarantine", "ready", "derivatives"))


def test_binary_upload_requires_origin_and_csrf(logged, event):
    from django.conf import settings
    from rest_framework.test import APIClient

    channel = general(event)
    body = b"report"
    reserved = reserve(logged, event, "channel", channel.pk, "message", body, "note.txt", "text/plain")
    assert reserved.status_code == 201
    item = reserved.json()
    client = APIClient(enforce_csrf_checks=True)
    client.cookies.update(logged.cookies)
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    headers = {
        "HTTP_X_CONTENT_SHA256": hashlib.sha256(body).hexdigest(),
        "HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4()),
        "HTTP_IF_MATCH": item["etag"],
    }
    path = f"/api/v1/attachments/{item['id']}/content"
    mime = "application/octet-stream"
    assert (
        client.put(path, body, content_type=mime, HTTP_ORIGIN=settings.PUBLIC_ORIGIN, **headers).status_code
        == 403
    )
    assert (
        client.put(
            path,
            body,
            content_type=mime,
            HTTP_ORIGIN="https://example.invalid",
            HTTP_X_CSRFTOKEN=csrf,
            **headers,
        ).status_code
        == 403
    )
    assert (
        client.put(
            path,
            body,
            content_type=mime,
            HTTP_ORIGIN=settings.PUBLIC_ORIGIN,
            HTTP_X_CSRFTOKEN=csrf,
            **headers,
        ).status_code
        == 200
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_global_reservations(logged, event, settings):
    settings.MEDIA_TOTAL_LIMIT = 9
    channel = general(event)
    statuses = parallel(
        [
            lambda: (
                reserve(
                    actor(logged.cookies),
                    event,
                    "channel",
                    channel.pk,
                    "message",
                    b"abc",
                    "a.txt",
                    "text/plain",
                ).status_code
            )
            for _ in range(20)
        ]
    )
    assert statuses.count(201) == 3 and statuses.count(422) == 17
    assert sum(Attachment.objects.values_list("allocated_bytes", flat=True)) == 9


@pytest.mark.django_db(transaction=True)
def test_binding_same_file_to_concurrent_messages(logged, event):
    channel = general(event)
    item = file_ready(logged, event, "channel", channel.pk, "message", b"one", "one.txt", "text/plain")
    path = base(event) + f"/channels/{channel.pk}/messages"
    body = {"attachment_ids": [str(item.pk)]}
    statuses = parallel([lambda: call(actor(logged.cookies), path, body).status_code for _ in range(20)])
    assert statuses.count(201) == 1 and statuses.count(422) == 19
    assert channel.messages.filter(deleted=False).count() == 1


@pytest.mark.django_db(transaction=True)
def test_deletion_wins_over_running_scan(logged, event, monkeypatch):
    from django.db import close_old_connections

    from materials.validation import ScannerUnavailable

    entered = Signal()
    release = Signal()

    def offline(path):
        raise ScannerUnavailable

    monkeypatch.setattr("materials.validation.scan", offline)
    item = file_ready(logged, event, "album", event.pk, "album", image_bytes(), "photo.jpg", "image/jpeg")
    assert item.state == "quarantined"
    Attachment.objects.filter(pk=item.pk).update(retry_at=timezone.now())

    def wait_for_delete(path):
        entered.set()
        assert release.wait(10)

    def work():
        try:
            return process_media()
        finally:
            close_old_connections()

    monkeypatch.setattr("materials.validation.scan", wait_for_delete)
    with ThreadPoolExecutor(max_workers=1) as pool:
        work_result = pool.submit(work)
        try:
            assert entered.wait(10)
            assert call(logged, f"/attachments/{item.pk}", {}, method="delete", obj=item).status_code == 200
        finally:
            release.set()
        assert work_result.result(timeout=10) is False
    assert logged.get(f"/api/v1/attachments/{item.pk}/download").status_code == 404
    assert process_media()
    item.refresh_from_db()
    assert item.state == "deleted" and item.allocated_bytes == 0
