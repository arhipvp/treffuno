import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.utils import timezone
from test_discussions import base, send
from test_events import another as another
from test_events import call
from test_events import event as event

from events.models import Event
from events.tasks import maintain_events
from realtime import access
from realtime.models import RealtimeOutbox
from realtime.tasks import publish_pending

pytestmark = pytest.mark.django_db(transaction=True)


def communicator(client, origin=None):
    from config.asgi import application

    cookie = f"{settings.SESSION_COOKIE_NAME}={client.cookies[settings.SESSION_COOKIE_NAME].value}".encode()
    return WebsocketCommunicator(
        application,
        "/ws/v1/updates",
        headers=[(b"origin", (origin or settings.PUBLIC_ORIGIN).encode()), (b"cookie", cookie)],
    )


async def until(socket, kind, predicate=lambda value: True):
    for _ in range(50):
        value = await socket.receive_json_from(timeout=10)
        if value["type"] == kind and predicate(value):
            return value
    raise AssertionError("Expected control was not delivered")


async def subscribe(socket, scope, identifier):
    await socket.send_json_to(
        {"type": "subscribe", "scope": scope, "resource_id": str(identifier), "after_revision": 0}
    )
    return await until(socket, "subscribed")


def test_origin_and_session(logged):
    async def scenario():
        bad = communicator(logged, "https://foreign.invalid")
        assert not (await bad.connect(timeout=10))[0]
        await bad.disconnect()
        good = communicator(logged)
        assert (await good.connect(timeout=10))[0]
        await until(good, "hello")
        await good.send_json_to({"type": "subscribe", "scope": "self", "resource_id": str(uuid.uuid4())})
        assert (await until(good, "error"))["code"] == "ACCESS_DENIED"
        await good.disconnect()
        await get_channel_layer().close_pools()

    async_to_sync(scenario)()


def test_real_layer_delivery_and_logout(logged, event, user):
    async def scenario():
        socket = communicator(logged)
        assert (await socket.connect(timeout=10))[0]
        await until(socket, "hello")
        await subscribe(socket, "self", user.pk)
        await subscribe(socket, "event", event.pk)
        result = await database_sync_to_async(lambda: send(logged, event, "Never in invalidation"))()
        assert result.status_code == 201
        await database_sync_to_async(publish_pending)()
        update = await until(
            socket, "resource_changed", lambda value: value["resource_id"] == result.json()["id"]
        )
        assert set(update) == {"type", "event_id", "resource_type", "resource_id", "revision", "event_key"}
        assert "Never in invalidation" not in str(update)
        await database_sync_to_async(lambda: call(logged, "/auth/logout", {}))()
        await database_sync_to_async(publish_pending)()
        for _ in range(50):
            message = await socket.receive_output(timeout=10)
            if message["type"] == "websocket.close":
                assert message["code"] == 4401
                break
        else:
            raise AssertionError("Revoked socket remained open")
        await socket.disconnect()
        await get_channel_layer().close_pools()

    async_to_sync(scenario)()


def test_slot_limit_and_release(logged):
    async def scenario():
        connections = []
        try:
            for _ in range(5):
                socket = communicator(logged)
                assert (await socket.connect(timeout=10))[0]
                await until(socket, "hello")
                connections.append(socket)
            rejected = communicator(logged)
            assert await rejected.connect(timeout=10) == (False, 4429)
            await rejected.disconnect()
            await connections.pop().disconnect()
            replacement = communicator(logged)
            assert (await replacement.connect(timeout=10))[0]
            connections.append(replacement)
        finally:
            for socket in connections:
                await socket.disconnect()
            await get_channel_layer().close_pools()

    async_to_sync(scenario)()


def test_outbox_retry_lease_and_deletion(logged, event):
    row = RealtimeOutbox.objects.create(event_id=event.pk, resource_type="event", resource_id=event.pk)
    layer = get_channel_layer()

    async def unavailable(*args, **kwargs):
        raise ConnectionError("Synthetic dependency failure")

    with patch.object(layer, "group_send", side_effect=unavailable):
        publish_pending()
    assert RealtimeOutbox.objects.filter(published_at=None, attempts__gte=1).exists()
    RealtimeOutbox.objects.filter(published_at=None).update(
        next_attempt_at=timezone.now() - timedelta(seconds=1)
    )
    publish_pending()
    row.refresh_from_db()
    assert row.published_at
    event.refresh_from_db()
    assert call(logged, base(event), method="delete", obj=event).status_code == 200
    identifier = event.pk
    maintain_events()
    assert not Event.objects.filter(pk=identifier).exists()
    assert RealtimeOutbox.objects.filter(event_id=identifier, published_at=None).exists()


def test_session_validation_against_database(logged, user):
    key = logged.cookies[settings.SESSION_COOKIE_NAME].value
    assert access.session_user(key).pk == user.pk
    user.set_password("Different!Copper82")
    user.save()
    assert access.session_user(key) is None


@pytest.mark.parametrize("operation", ["reset", "revoke"])
def test_open_socket_observes_reset_or_session_revoke(logged, user, operation):
    from accounts.crypto import token_value
    from accounts.models import AuthToken

    async def scenario():
        socket = communicator(logged)
        assert (await socket.connect(timeout=10))[0]
        await until(socket, "hello")
        await subscribe(socket, "self", user.pk)

        def revoke():
            if operation == "reset":
                token = AuthToken.issue(user, "reset", 30)
                return call(
                    logged,
                    "/auth/password-reset/complete",
                    {"token": token_value(token), "password": "Different!Copper82"},
                )
            identifier = logged.get("/api/v1/me/sessions").json()["items"][0]["id"]
            return call(logged, "/me/sessions/" + identifier, method="delete")

        result = await database_sync_to_async(revoke)()
        assert result.status_code == 200, result.content
        await database_sync_to_async(publish_pending)()
        for _ in range(50):
            output = await socket.receive_output(timeout=10)
            if output["type"] == "websocket.close":
                assert output["code"] == 4401
                break
        else:
            raise AssertionError("Revoked socket remained open")
        await socket.disconnect()
        await get_channel_layer().close_pools()

    async_to_sync(scenario)()


def test_contacts_and_blocks_emit_private_self_updates(logged, user, another):
    from accounts.models import AccountAudit
    from events.models import BlockRule, PersonalContact

    other, _ = another()
    RealtimeOutbox.objects.all().delete()
    contact_key = str(uuid.uuid4())
    contact_body = {"target_account_id": str(other.pk), "label": "Friend", "note": "Private note sentinel"}
    contact = call(
        logged,
        "/me/contacts",
        contact_body,
        key=contact_key,
    )
    assert contact.status_code == 201, contact.content
    assert set(RealtimeOutbox.objects.values_list("resource_id", flat=True)) == {user.pk}
    assert AccountAudit.objects.filter(account=user, action="createContact").exists()
    record = PersonalContact.objects.get(pk=contact.json()["id"])
    assert (
        call(
            logged, f"/me/contacts/{record.pk}", {"note": "Changed private note"}, method="patch", obj=record
        ).status_code
        == 200
    )
    assert (
        call(logged, "/me/blocks", {"scope": "organizer", "organizer_id": str(other.pk)}).status_code == 201
    )
    assert set(RealtimeOutbox.objects.values_list("resource_id", flat=True)) == {user.pk, other.pk}
    repeated = call(logged, "/me/contacts", contact_body, key=contact_key)
    assert repeated.status_code == 201 and repeated.json()["profile"] is None
    assert repeated.json()["note"] == "Changed private note"
    assert repeated["ETag"] == repeated.json()["etag"]
    block = BlockRule.objects.get(account=user)
    RealtimeOutbox.objects.all().delete()
    assert call(logged, f"/me/blocks/{block.pk}", method="delete", obj=block).status_code == 200
    assert set(RealtimeOutbox.objects.values_list("resource_id", flat=True)) == {user.pk, other.pk}
    rows = list(RealtimeOutbox.objects.values())
    assert all(row["resource_type"] == "self" and row["event_id"] is None for row in rows)
    assert "private note" not in str(rows).lower() and user.email not in str(rows)


@pytest.mark.parametrize("loss", ["removed", "deleting"])
def test_creation_replay_does_not_reveal_revoked_event(logged, user, another, loss):
    from events.models import Membership

    key = str(uuid.uuid4())
    body = {"title": "Private event creation sentinel", "timezone": "Europe/Berlin"}
    result = call(logged, "/events", body, key=key)
    assert result.status_code == 201, result.content
    event = Event.objects.get(pk=result.json()["id"])
    if loss == "deleting":
        event.lifecycle = "deleting"
    else:
        other, _ = another()
        event.owner = other
        Membership.objects.filter(event=event, account=user).update(state="removed")
    event.save()
    result = call(logged, "/events", body, key=key)
    assert result.status_code == 404
    assert "Private event creation sentinel" not in result.content.decode()
