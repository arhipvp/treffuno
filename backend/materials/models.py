from django.db import models

from events.models import Versioned


class Attachment(Versioned):
    # The cleanup record survives deletion of its domain parents.
    event_id = models.UUIDField(null=True, db_index=True)
    uploader_id = models.UUIDField(db_index=True)
    context_type = models.CharField(max_length=20)
    context_id = models.UUIDField()
    binding_kind = models.CharField(max_length=20)
    parent_id = models.UUIDField(null=True)
    bound_at = models.DateTimeField(null=True)
    state = models.CharField(max_length=12, default="reserved", db_index=True)
    display_name = models.CharField(max_length=200)
    mime = models.CharField(max_length=150)
    byte_size = models.PositiveIntegerField()
    allocated_bytes = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64, blank=True)
    is_image = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True)
    retry_at = models.DateTimeField(null=True)
    lease_until = models.DateTimeField(null=True)
    failure = models.CharField(max_length=40, blank=True)
    source_bytes = models.PositiveIntegerField(default=0)
    failures = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["binding_kind", "parent_id", "state"])]


class QuotaLock(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)


class AlbumOrder(Versioned):
    event = models.OneToOneField("events.Event", on_delete=models.CASCADE)


class AlbumPhoto(Versioned):
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE)
    attachment = models.OneToOneField(Attachment, on_delete=models.PROTECT)
    uploader = models.ForeignKey("events.Membership", null=True, on_delete=models.SET_NULL)
    caption = models.CharField(max_length=500, blank=True)
    captured_at = models.DateTimeField(null=True)
    sort_key = models.PositiveIntegerField()
    deleted = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["event", "deleted", "sort_key"])]
