import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class ExportJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    event_id = models.UUIDField(null=True, db_index=True)
    scope = models.CharField(max_length=10)
    format = models.CharField(max_length=4)
    state = models.CharField(max_length=12, default="pending")
    failure = models.CharField(max_length=40, blank=True)
    fingerprint = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    ready_at = models.DateTimeField(null=True)
    expires_at = models.DateTimeField(null=True)
    purge_at = models.DateTimeField(null=True)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_until = models.DateTimeField(null=True)
    attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["state", "next_attempt_at"])]


class DeletionRequest(models.Model):
    # This record also works as the erasure ledger after removal of the Account row.
    account_id = models.UUIDField(primary_key=True)
    requested_at = models.DateTimeField()
    grace_until = models.DateTimeField()
    due_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["completed_at", "grace_until"])]


class StaffAuthenticator(models.Model):
    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    secret = models.TextField()
    generation = models.UUIDField(default=uuid.uuid4)
    last_step = models.BigIntegerField(default=-1)


class RecoveryCode(models.Model):
    device = models.ForeignKey(StaffAuthenticator, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64)
    used_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["device", "digest"], name="unique_staff_recovery_digest")
        ]
