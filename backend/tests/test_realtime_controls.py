import json
from unittest.mock import patch

import pytest
import redis
from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from test_discussions import base, send
from test_events import another as another
from test_events import call, join
from test_events import event as event
from test_realtime import communicator, subscribe, until

from discussions.models import Channel
from realtime.tasks import publish_pending

pytestmark = pytest.mark.django_db(transaction=True)


def test_subscriptions_control_rate_and_frame_limit(logged, event, user):
    Channel.objects.bulk_create([Channel(event=event, title=f"Topic {i}") for i in range(20)])
    identifiers = list(Channel.objects.filter(event=event, kind="topic").values_list("pk", flat=True))

    async def scenario():
        socket = communicator(logged)
        assert (await socket.connect(timeout=10))[0]
        await until(socket, "hello")
        try:
            for identifier in identifiers:
                await subscribe(socket, "channel", identifier)
            await socket.send_json_to({"type": "subscribe", "scope": "self", "resource_id": str(user.pk)})
            assert (await until(socket, "error"))["code"] == "SUBSCRIPTION_LIMIT"
            for _ in range(15):
                await socket.send_json_to({"type": "ping"})
            assert (await until(socket, "error", lambda row: row["code"] == "RATE_LIMITED"))[
                "code"
            ] == "RATE_LIMITED"
            await socket.send_to(text_data="x" * 8193)
            while True:
                result = await socket.receive_output(timeout=10)
                if result["type"] == "websocket.close":
                    assert result["code"] == 4409
                    break
        finally:
            await socket.disconnect()
            await get_channel_layer().close_pools()

    async_to_sync(scenario)()


def test_revocation_prevents_later_identifier_delivery(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)

    async def scenario():
        socket = communicator(client)
        assert (await socket.connect(timeout=10))[0]
        await until(socket, "hello")
        await subscribe(socket, "event", event.pk)
        try:
            result = await database_sync_to_async(
                lambda: call(
                    logged,
                    base(event) + f"/members/{member.pk}",
                    {"reason": "Removed"},
                    method="delete",
                    obj=member,
                )
            )()
            assert result.status_code == 200, result.content
            message = await database_sync_to_async(lambda: send(logged, event, "After exclusion"))()
            await database_sync_to_async(publish_pending)()
            revoked = await until(socket, "access_revoked")
            assert revoked["scope"] == "event"
            assert message.json()["id"] not in json.dumps(revoked)
            assert await socket.receive_nothing(timeout=0.3)
        finally:
            await socket.disconnect()
            await get_channel_layer().close_pools()

    async_to_sync(scenario)()


def test_policy_is_checked_again_at_delivery(logged, event, another):
    other, client = another()
    join(logged, event, other, client)

    async def scenario():
        socket = communicator(client)
        assert (await socket.connect(timeout=10))[0]
        await until(socket, "hello")
        await subscribe(socket, "event", event.pk)
        result = await database_sync_to_async(lambda: send(logged, event, "Queued before module off"))()

        def disable():
            from test_events import configure

            assert configure(logged, event, modules={"discussions": False}).status_code == 200

        await database_sync_to_async(disable)()
        await database_sync_to_async(publish_pending)()
        update = await until(socket, "resource_changed")
        assert update["resource_type"] == "event" and result.json()["id"] not in json.dumps(update)
        while not await socket.receive_nothing(timeout=0.3):
            update = await socket.receive_json_from(timeout=10)
            assert update["resource_type"] == "event" and result.json()["id"] not in json.dumps(update)
        await socket.disconnect()
        await get_channel_layer().close_pools()

    async_to_sync(scenario)()


def test_invalid_json_controls_share_the_rate_limit(logged):
    async def scenario():
        socket = communicator(logged)
        assert (await socket.connect(timeout=10))[0]
        await until(socket, "hello")
        for _ in range(30):
            await socket.send_to(text_data="{")
            assert (await until(socket, "error"))["code"] == "CONTROL_INVALID"
        await socket.send_to(text_data="{")
        assert (await until(socket, "error"))["code"] == "RATE_LIMITED"
        await socket.disconnect()
        await get_channel_layer().close_pools()

    async_to_sync(scenario)()


@pytest.mark.parametrize("failure", ["binary", "dependency"])
def test_unsupported_frame_and_dependency_failure_close(logged, failure):
    async def scenario():
        socket = communicator(logged)
        assert (await socket.connect(timeout=10))[0]
        await until(socket, "hello")
        try:
            if failure == "binary":
                await socket.send_to(bytes_data=b"unsupported")
                expected = 4400
                result = await socket.receive_output(timeout=10)
            else:
                with patch("realtime.consumer.limit", side_effect=redis.ConnectionError):
                    await socket.send_json_to({"type": "ping"})
                    result = await socket.receive_output(timeout=10)
                expected = 4503
            assert result == {"type": "websocket.close", "code": expected}
        finally:
            await socket.disconnect()
            await get_channel_layer().close_pools()

    async_to_sync(scenario)()
