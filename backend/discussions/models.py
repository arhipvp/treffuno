from django.conf import settings
from django.db import models
from django.db.models import Q

from events.models import Versioned


class DiscussionState(models.Model):
    event = models.OneToOneField("events.Event", primary_key=True, on_delete=models.CASCADE)
    message_sequence = models.PositiveBigIntegerField(default=0)


class Channel(Versioned):
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE, related_name="channels")
    author = models.ForeignKey("events.Membership", null=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=160)
    kind = models.CharField(max_length=10, default="topic")
    state = models.CharField(max_length=10, default="open")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event"], condition=Q(kind="general"), name="one_general_channel")
        ]
        indexes = [models.Index(fields=["event", "created_at", "id"])]


class Message(Versioned):
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey("events.Membership", null=True, on_delete=models.SET_NULL)
    body = models.TextField()
    sequence = models.PositiveBigIntegerField()
    reply_to = models.ForeignKey("self", null=True, on_delete=models.SET_NULL)
    edited_at = models.DateTimeField(null=True)
    deleted = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["channel", "sequence"], name="unique_message_position")
        ]
        indexes = [models.Index(fields=["channel", "sequence"])]

    @property
    def event(self):
        return self.channel.event


class Comment(Versioned):
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE)
    task = models.ForeignKey("preparation.Task", null=True, on_delete=models.CASCADE, related_name="comments")
    cost_item = models.ForeignKey(
        "finances.CostItem", null=True, on_delete=models.CASCADE, related_name="comments"
    )
    author = models.ForeignKey("events.Membership", null=True, on_delete=models.SET_NULL)
    body = models.TextField()
    edited_at = models.DateTimeField(null=True)
    deleted = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=["task", "created_at", "id"]),
            models.Index(fields=["cost_item", "created_at", "id"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(task__isnull=False, cost_item__isnull=True)
                | Q(task__isnull=True, cost_item__isnull=False),
                name="comment_exactly_one_parent",
            )
        ]

    @property
    def parent_type(self):
        return "task" if self.task_id else "cost_item"

    @property
    def parent_id(self):
        return self.task_id or self.cost_item_id

    @property
    def parent_module(self):
        return "tasks" if self.task_id else "finances"


class ReadMarker(Versioned):
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE)
    account = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    sequence = models.PositiveBigIntegerField(default=0)
    last_message = models.ForeignKey(Message, null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["channel", "account"], name="one_channel_read_marker")]


class DiscussionChange(models.Model):
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=80)
    reference = models.UUIDField()
    reason = models.CharField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
