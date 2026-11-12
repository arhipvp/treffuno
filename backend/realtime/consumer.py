import asyncio
import contextlib
import json
import time
import uuid

import redis
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.db import DatabaseError

from accounts.http import DomainError
from accounts.services import connection, limit

from . import access
from .tasks import event_group, self_group

LEASE_SCRIPT = """
local t=redis.call('TIME'); local now=tonumber(t[1]);
redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now);
if ARGV[2]=='open' and redis.call('ZCARD',KEYS[1])>=5 then return 0 end;
if ARGV[2]=='refresh' and not redis.call('ZSCORE',KEYS[1],ARGV[1]) then return 0 end;
redis.call('ZADD',KEYS[1],now+90,ARGV[1]);redis.call('EXPIRE',KEYS[1],90);return 1;
"""


# Autobahn permits application-initiated close codes 1000 or 3000..4999.
class Updates(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.subscriptions = {}
        self.slot = uuid.uuid4().hex
        self.heartbeat_task = None
        self.session_key = self.scope["session"].session_key
        try:
            self.user = await database_sync_to_async(access.session_user)(self.session_key)
        except DatabaseError:
            await self.close(code=4503)
            return False
        if not self.user:
            await self.close(code=4401)
            return
        self.lease_key = f"ws:treffuno:{settings.APP_ENV}:connections:{self.user.pk}"
        try:
            allowed = await asyncio.to_thread(self.lease, "open")
        except redis.RedisError:
            await self.close(code=4503)
            return
        if not allowed:
            await self.close(code=4429)
            return
        await self.accept()
        self.last_control = time.monotonic()
        await self.send_json({"type": "hello", "heartbeat_seconds": 30})
        self.heartbeat_task = asyncio.create_task(self.heartbeat())

    def lease(self, mode):
        return connection().eval(LEASE_SCRIPT, 1, self.lease_key, self.slot, mode)

    async def authenticate(self):
        try:
            self.user = await database_sync_to_async(access.session_user)(self.session_key)
        except DatabaseError:
            await self.close(code=4503)
            return False
        if not self.user:
            await self.close(code=4401)
            return False
        return True

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if bytes_data is not None:
            await self.close(code=4400)
            return
        if len((text_data or "").encode()) > 8192:
            await self.close(code=4409)
            return
        # Malformed controls consume the same quota as valid controls. A revoked
        # session must not keep its connection alive by sending invalid JSON.
        if not await self.authenticate():
            return
        try:
            await asyncio.to_thread(limit, "ws-control", str(self.user.pk) + self.slot, 30, 60)
        except DomainError as error:
            if error.code == "RATE_LIMITED":
                await self.send_json({"type": "error", "code": "RATE_LIMITED"})
            else:
                await self.close(code=4503)
            return
        except redis.RedisError:
            await self.close(code=4503)
            return
        try:
            content = json.loads(text_data or "")
            if not isinstance(content, dict):
                raise ValueError
        except (ValueError, TypeError):
            await self.send_json({"type": "error", "code": "CONTROL_INVALID"})
            return
        await self.receive_json(content)

    async def receive_json(self, content, **kwargs):
        self.last_control = time.monotonic()
        kind = content.get("type")
        if kind == "pong":
            return
        if kind == "ping":
            await self.send_json({"type": "pong"})
            return
        if kind not in {"subscribe", "unsubscribe"}:
            await self.send_json({"type": "error", "code": "CONTROL_UNSUPPORTED"})
            return
        try:
            scope = content.get("scope")
            identifier = uuid.UUID(str(content.get("resource_id")))
            after = content.get("after_revision", 0)
            if not isinstance(after, int) or isinstance(after, bool) or after < 0:
                raise ValueError
            key = (scope, str(identifier))
            if kind == "unsubscribe":
                await self.remove(key)
                await self.send_json({"type": "unsubscribed", "scope": scope, "resource_id": str(identifier)})
                return
            if key not in self.subscriptions and len(self.subscriptions) >= 20:
                await self.send_json({"type": "error", "code": "SUBSCRIPTION_LIMIT"})
                return
            state = await database_sync_to_async(access.subscription)(self.user, scope, identifier)
        except DomainError as error:
            await self.send_json({"type": "error", "code": error.code})
            return
        except (ValueError, TypeError):
            await self.send_json({"type": "error", "code": "CONTROL_INVALID"})
            return
        group = self_group(identifier) if scope == "self" else event_group(state["event_id"])
        self.subscriptions[key] = {**state, "group": group}
        await self.channel_layer.group_add(group, self.channel_name)
        await self.send_json(
            {
                "type": "subscribed",
                "scope": scope,
                "resource_id": str(identifier),
                "current_revision": state["revision"],
            }
        )
        if after != state["revision"]:
            await self.send_json({"type": "resync_required", "scope": scope, "resource_id": str(identifier)})

    async def remove(self, key):
        old = self.subscriptions.pop(key, None)
        if old and not any(v["group"] == old["group"] for v in self.subscriptions.values()):
            await self.channel_layer.group_discard(old["group"], self.channel_name)

    async def checked(self, key):
        try:
            await database_sync_to_async(access.subscription)(self.user, key[0], uuid.UUID(key[1]))
            return True
        except DomainError:
            await self.remove(key)
            await self.send_json({"type": "access_revoked", "scope": key[0], "resource_id": key[1]})
            return False

    async def invalidate(self, event):
        if not await self.authenticate():
            return
        payload = event["payload"]
        for key, state in list(self.subscriptions.items()):
            if not await self.checked(key):
                continue
            if key[0] == "self":
                if payload["event_id"] is None and payload["resource_id"] == key[1]:
                    await self.send_json(payload)
                    return
            elif state["event_id"] == payload["event_id"]:
                allowed = await database_sync_to_async(access.visible)(
                    self.user,
                    payload["resource_type"],
                    payload["resource_id"],
                    payload["event_id"],
                    key[1] if key[0] == "channel" else None,
                )
                if allowed:
                    await self.send_json(payload)
                    return

    async def heartbeat(self):
        try:
            while True:
                await asyncio.sleep(30)
                if time.monotonic() - self.last_control > 90:
                    await self.close(code=4408)
                    return
                if not await self.authenticate():
                    return
                try:
                    alive = await asyncio.to_thread(self.lease, "refresh")
                except redis.RedisError:
                    await self.close(code=4503)
                    return
                if not alive:
                    await self.close(code=4429)
                    return
                for key in list(self.subscriptions):
                    await self.checked(key)
                await self.send_json({"type": "ping"})
        except asyncio.CancelledError:
            pass

    async def disconnect(self, code):
        if self.heartbeat_task:
            self.heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.heartbeat_task
        for key in list(self.subscriptions):
            await self.remove(key)
        if hasattr(self, "lease_key"):
            with contextlib.suppress(redis.RedisError):
                await asyncio.to_thread(connection().zrem, self.lease_key, self.slot)
