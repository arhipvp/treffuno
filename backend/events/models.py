import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from accounts.crypto import token_digest, token_value


def modules_default():
    return dict.fromkeys(["tasks", "polls", "bring", "discussions", "finances", "album"], True)


def policy_default():
    co = dict.fromkeys(
        [
            "event.view",
            "event.info.write",
            "event.schedule.write",
            "event.settings.write",
            "members.view",
            "members.invite",
            "members.manage",
            "tasks.create",
            "tasks.edit.any",
            "tasks.delete.any",
            "tasks.assign",
            "tasks.claim",
            "polls.manage",
            "bring.manage",
            "discussions.write",
            "discussions.moderate",
            "finances.create",
            "finances.edit.any",
            "finances.record_for_other",
            "media.upload",
            "media.delete.any",
            "album.view",
            "history.view",
            "event.archive",
            "event.cancel",
            "event.export",
        ],
        True,
    )
    co["event.roles.write"] = False
    co["finances.view"] = "all"
    participant = {**co}
    for key in [
        "event.settings.write",
        "members.invite",
        "members.manage",
        "tasks.delete.any",
        "discussions.moderate",
        "finances.edit.any",
        "finances.record_for_other",
        "media.delete.any",
        "event.archive",
        "event.cancel",
        "event.export",
    ]:
        participant[key] = False
    return {"coorganizer": co, "participant": participant}


class Versioned(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Event(Versioned):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    timezone = models.CharField(max_length=80, default="Europe/Berlin")
    starts_at = models.DateTimeField(null=True)
    ends_at = models.DateTimeField(null=True)
    city = models.CharField(max_length=120, blank=True)
    venue = models.CharField(max_length=500, blank=True)
    online_url = models.URLField(max_length=2000, blank=True)
    visibility = models.CharField(max_length=12, default="personal")
    lifecycle = models.CharField(max_length=12, default="draft")
    modules = models.JSONField(default=modules_default)
    capacity = models.PositiveIntegerField(null=True)
    allow_companions = models.BooleanField(default=False)
    max_companions = models.PositiveSmallIntegerField(default=0)
    waitlist_enabled = models.BooleanField(default=True)
    join_policy = models.CharField(max_length=10, default="auto")
    task_assignment_default = models.CharField(max_length=10, default="accept")
    share_policy = models.CharField(max_length=10, default="confirm")
    invitation_preview_exact_location = models.BooleanField(default=False)
    calendar_enabled = models.BooleanField(default=True)
    settings_revision = models.PositiveBigIntegerField(default=1)
    policy_revision = models.PositiveBigIntegerField(default=1)
    policy = models.JSONField(default=policy_default)
    cancellation_reason = models.CharField(max_length=1000, blank=True)
    deletion_requested_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(ends_at__isnull=True)
                | Q(starts_at__isnull=False, ends_at__gt=models.F("starts_at")),
                name="event_time_range",
            )
        ]


class Membership(Versioned):
    discussion_baseline = models.PositiveBigIntegerField(default=0)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="memberships")
    account = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    guest_label = models.CharField(max_length=80, blank=True)
    role = models.CharField(max_length=15, default="participant")
    state = models.CharField(max_length=15, default="invited")
    rsvp = models.CharField(max_length=5, default="none")
    accompanying_adults = models.PositiveSmallIntegerField(default=0)
    accompanying_children = models.PositiveSmallIntegerField(default=0)
    responded_at = models.DateTimeField(null=True)
    response_source = models.CharField(max_length=10, blank=True)
    reason = models.CharField(max_length=1000, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["event", "account"], condition=Q(account__isnull=False), name="unique_event_account"
            )
        ]
        indexes = [models.Index(fields=["event", "state"])]

    @property
    def seats(self):
        return 1 + self.accompanying_adults + self.accompanying_children


class Invitation(Versioned):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    member = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="invitations")
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    purpose = models.CharField(max_length=15, default="participation")
    state = models.CharField(max_length=12, default="active")
    expires_at = models.DateTimeField()


class InvitationToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invitation = models.ForeignKey(Invitation, on_delete=models.CASCADE, related_name="tokens")
    purpose = models.CharField(max_length=30)
    nonce = models.CharField(max_length=64, default=secrets.token_hex)
    digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)

    @classmethod
    def issue(cls, invitation, purpose, hours):
        token = cls(
            invitation=invitation, purpose=purpose, expires_at=timezone.now() + timedelta(hours=hours)
        )
        token.digest = token_digest(token_value(token))
        token.save()
        return token


class GuestBrowser(models.Model):
    digest = models.CharField(max_length=64, primary_key=True)
    expires_at = models.DateTimeField()
    grants = models.ManyToManyField(InvitationToken)


class ShareLink(Versioned):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    nonce = models.CharField(max_length=64, default=secrets.token_hex)
    digest = models.CharField(max_length=64, unique=True)
    active = models.BooleanField(default=True)
    purpose = "event_share"


class WaitlistEntry(models.Model):
    member = models.OneToOneField(
        Membership, primary_key=True, on_delete=models.CASCADE, related_name="waitlist"
    )
    queued_at = models.DateTimeField(default=timezone.now)
    paused = models.BooleanField(default=False)
    offer_expires_at = models.DateTimeField(null=True)


class OwnershipOffer(Versioned):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    offered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    candidate = models.ForeignKey(Membership, on_delete=models.CASCADE)
    expires_at = models.DateTimeField()
    state = models.CharField(max_length=12, default="active")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["event"], condition=Q(state="active"), name="one_active_owner_offer"
            )
        ]


class PersonalContact(Versioned):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contacts")
    target = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_by")
    label = models.CharField(max_length=80)
    note = models.CharField(max_length=1000, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "target"], name="unique_personal_contact")]


class BlockRule(Versioned):
    account = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="blocks")
    organizer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="blocked_by", null=True
    )
    scope = models.CharField(max_length=20)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "organizer", "scope"], nulls_distinct=False, name="unique_block_rule"
            )
        ]


class GuestReplay(models.Model):
    capability = models.CharField(max_length=64)
    operation = models.CharField(max_length=160)
    key = models.UUIDField()
    request_digest = models.CharField(max_length=64)
    response_ciphertext = models.TextField()
    status = models.PositiveSmallIntegerField()
    etag = models.CharField(max_length=150, blank=True)
    operation_id = models.UUIDField(default=uuid.uuid4)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["capability", "operation", "key"], name="unique_guest_replay")
        ]


class EventAudit(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    action = models.CharField(max_length=80)
    reference = models.UUIDField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class EventOutbox(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    kind = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True)
