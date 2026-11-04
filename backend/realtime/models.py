import uuid

from django.db import models
from django.utils import timezone


class SyncState(models.Model):
    scope = models.CharField(max_length=10)
    resource_id = models.UUIDField()
    revision = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "resource_id"], name="one_sync_state")]


class RealtimeOutbox(models.Model):
    # Routing UUIDs intentionally have no FK: a deletion must not erase its revocation.
    event_key = models.UUIDField(default=uuid.uuid4, unique=True)
    event_id = models.UUIDField(null=True)
    resource_type = models.CharField(max_length=30)
    resource_id = models.UUIDField()
    revision = models.PositiveBigIntegerField(default=0)
    recipient_ids = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_until = models.DateTimeField(null=True)
    attempts = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["published_at", "next_attempt_at"])]
