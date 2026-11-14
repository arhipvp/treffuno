import secrets
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

GROUPS = (
    "invitations",
    "important_changes",
    "tasks",
    "task_reminders",
    "chat",
    "finance",
    "digest",
    "calendar",
)
DEFAULT_EMAIL = ("invitations", "important_changes", "finance")


class Preferences(models.Model):
    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    revision = models.PositiveBigIntegerField(default=1)
    channels = models.JSONField(default=dict)
    calendar_sync_pending = models.BooleanField(default=False, db_index=True)
    muted = models.ManyToManyField("events.Event", blank=True)


class Notice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE, null=True)
    kind = models.CharField(max_length=35)
    subject_id = models.UUIDField()
    subject_revision = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "event", "kind", "subject_id", "subject_revision"],
                name="unique_notice_revision",
                nulls_distinct=False,
            )
        ]
        indexes = [models.Index(fields=["recipient", "-created_at", "-id"])]


class GuestSubscription(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    member_id = models.UUIDField(unique=True)
    event_id = models.UUIDField(db_index=True)
    email_ciphertext = models.TextField(blank=True)
    email_key = models.CharField(max_length=64, blank=True)
    locale = models.CharField(max_length=2)
    calendar = models.BooleanField(default=False)
    important_changes = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)


class CalendarRevision(models.Model):
    event = models.OneToOneField("events.Event", on_delete=models.CASCADE)
    sequence = models.PositiveIntegerField(default=0)
    fingerprint = models.CharField(max_length=64)
    updated_at = models.DateTimeField(auto_now=True)


class CalendarRecipient(models.Model):
    # Survives an event/member purge long enough to send a redacted cancellation.
    event_id = models.UUIDField(db_index=True)
    member_id = models.UUIDField(db_index=True)
    uid = models.UUIDField(default=uuid.uuid4)
    account = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE)
    guest = models.ForeignKey(GuestSubscription, null=True, on_delete=models.CASCADE)
    sequence = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=False)
    published_revision = models.PositiveIntegerField(null=True)
    last_publish = models.JSONField(default=dict)
    published_email_key = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["member_id", "account", "guest"],
                nulls_distinct=False,
                name="unique_calendar_recipient",
            )
        ]


class Delivery(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    key = models.CharField(max_length=160, unique=True)
    kind = models.CharField(max_length=25)
    event_id = models.UUIDField(null=True, db_index=True)
    account = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE)
    guest = models.ForeignKey(GuestSubscription, null=True, on_delete=models.CASCADE)
    guest_receipt = models.ForeignKey("events.InvitationToken", null=True, on_delete=models.SET_NULL)
    notice = models.ForeignKey(Notice, null=True, on_delete=models.CASCADE)
    calendar = models.ForeignKey(CalendarRecipient, null=True, on_delete=models.CASCADE)
    organizer_id = models.UUIDField(null=True)
    email_key = models.CharField(max_length=64, blank=True)
    revision = models.PositiveIntegerField(null=True)
    calendar_revision = models.PositiveIntegerField(null=True)
    state = models.CharField(max_length=20, default="pending")
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_until = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["state", "next_attempt_at"])]


class MailToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    nonce = models.CharField(max_length=64, default=secrets.token_hex)
    digest = models.CharField(max_length=64, unique=True)
    purpose = models.CharField(max_length=25)
    guest = models.ForeignKey(GuestSubscription, null=True, on_delete=models.CASCADE)
    delivery = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name="tokens")
    email_key = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)


class Suppression(models.Model):
    email_key = models.CharField(max_length=64)
    scope = models.CharField(max_length=20)
    target_id = models.UUIDField(null=True)
    reason = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["email_key", "scope", "target_id"],
                nulls_distinct=False,
                name="unique_mail_suppression",
            )
        ]
