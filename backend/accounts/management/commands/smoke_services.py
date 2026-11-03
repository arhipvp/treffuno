import asyncio

from channels.layers import get_channel_layer
from django.core.management.base import BaseCommand
from django.db import connection

from accounts.services import connection as valkey


class Command(BaseCommand):
    help = "Check real local PostgreSQL, Valkey and channel layer."

    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            cursor.execute("SELECT version()")
            assert "PostgreSQL" in cursor.fetchone()[0]
        assert valkey().ping()

        async def channel():
            layer = get_channel_layer()
            name = await layer.new_channel()
            await layer.send(name, {"type": "smoke", "ok": True})
            value = await asyncio.wait_for(layer.receive(name), timeout=3)
            assert value["ok"]

        asyncio.run(channel())
        self.stdout.write("PostgreSQL / Valkey / Channels: OK")
