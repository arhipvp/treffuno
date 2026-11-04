from django.conf import settings
from django.db import models
from django.db.models import Q

from events.models import Event, Membership, Versioned


class ProgramOrder(models.Model):
    event = models.OneToOneField(Event, primary_key=True, on_delete=models.CASCADE)
    revision = models.PositiveBigIntegerField(default=1)


class ProgramItem(Versioned):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    starts_at = models.DateTimeField(null=True)
    ends_at = models.DateTimeField(null=True)
    location_label = models.CharField(max_length=500, blank=True)
    sort_key = models.PositiveIntegerField(default=0)
    deleted = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["event", "deleted", "sort_key"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(ends_at__isnull=True)
                | Q(starts_at__isnull=False, ends_at__gt=models.F("starts_at")),
                name="prep_program_time_range",
            )
        ]


class Task(Versioned):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    author = models.ForeignKey(Membership, null=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    group_label = models.CharField(max_length=80, blank=True)
    due_at = models.DateTimeField(null=True)
    state = models.CharField(max_length=15, default="open")
    priority = models.CharField(max_length=10, default="normal")
    assignment_mode = models.CharField(max_length=10, default="inherit")
    completed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    completed_at = models.DateTimeField(null=True)
    deleted = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["event", "state", "deleted"])]


class TaskAssignment(Versioned):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="assignments")
    member = models.ForeignKey(Membership, on_delete=models.CASCADE)
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    state = models.CharField(max_length=15)
    responded_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["task"],
                condition=Q(state__in=["proposed", "accepted"]),
                name="prep_one_active_assignment",
            )
        ]


class Poll(Versioned):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    author = models.ForeignKey(Membership, null=True, on_delete=models.SET_NULL)
    question = models.CharField(max_length=200)
    kind = models.CharField(max_length=10)
    mode = models.CharField(max_length=10)
    state = models.CharField(max_length=10, default="draft")
    closes_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)
    has_ever_voted = models.BooleanField(default=False)
    selected_option = models.ForeignKey("PollOption", null=True, on_delete=models.SET_NULL, related_name="+")
    decision_note = models.CharField(max_length=2000, blank=True)
    decided_at = models.DateTimeField(null=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    result_snapshot = models.JSONField(default=dict)
    deleted = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["event", "state", "closes_at"])]


class PollOption(Versioned):
    poll = models.ForeignKey(Poll, on_delete=models.CASCADE, related_name="options")
    label = models.CharField(max_length=200)
    starts_at = models.DateTimeField(null=True)
    ends_at = models.DateTimeField(null=True)
    timezone = models.CharField(max_length=80, blank=True)
    location_label = models.CharField(max_length=500, blank=True)
    sort_key = models.PositiveSmallIntegerField()


class PollBallot(Versioned):
    poll = models.ForeignKey(Poll, on_delete=models.CASCADE, related_name="ballots")
    member = models.ForeignKey(Membership, on_delete=models.CASCADE)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["poll", "member"], name="prep_one_ballot")]


class Vote(models.Model):
    ballot = models.ForeignKey(PollBallot, on_delete=models.CASCADE, related_name="votes")
    option = models.ForeignKey(PollOption, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ballot", "option"], name="prep_one_option_vote")]


class BringItem(Versioned):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    author = models.ForeignKey(Membership, null=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=160)
    group_label = models.CharField(max_length=80, blank=True)
    unit = models.CharField(max_length=30)
    required_quantity = models.DecimalField(max_digits=12, decimal_places=3)
    note = models.CharField(max_length=2000, blank=True)
    deleted = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(required_quantity__gt=0), name="prep_required_positive")
        ]


class BringClaim(Versioned):
    item = models.ForeignKey(BringItem, on_delete=models.CASCADE, related_name="claims")
    member = models.ForeignKey(Membership, on_delete=models.CASCADE)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    state = models.CharField(max_length=15, default="committed")
    fulfilled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    fulfilled_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["item", "member"], name="prep_one_bring_claim"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="prep_claim_positive"),
        ]


class PreparationChange(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=80)
    object_id = models.UUIDField()
    reason = models.CharField(max_length=1000, blank=True)
    facts = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
