import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class Consent(models.Model):
    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    subject_id = models.CharField(max_length=64, unique=True)
    version = models.CharField(max_length=40)
    granted_at = models.DateTimeField(auto_now_add=True)


class Flow(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    consent = models.ForeignKey(Consent, on_delete=models.CASCADE)
    locale = models.CharField(max_length=2)
    page = models.CharField(max_length=20)
    opened_at = models.DateTimeField(default=timezone.now)
    operation_id = models.UUIDField(null=True, unique=True)
    event_id = models.UUIDField(null=True)


class Delivery(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    flow = models.ForeignKey(Flow, on_delete=models.CASCADE)
    phase = models.CharField(max_length=20)
    occurred_at = models.DateTimeField(default=timezone.now)
    synthetic = models.BooleanField(default=True)
    state = models.CharField(max_length=10, default="pending")
    attempts = models.PositiveIntegerField(default=0)
    next_at = models.DateTimeField(default=timezone.now)
    delivered_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["flow", "phase"], name="measurement_unique_phase")]
        indexes = [models.Index(fields=["state", "next_at"])]


class Erasure(models.Model):
    account = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    subject_id = models.CharField(max_length=64, unique=True)
    requested_at = models.DateTimeField(default=timezone.now)
    next_at = models.DateTimeField(default=timezone.now)
    attempts = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True)
