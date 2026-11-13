from django.conf import settings
from django.db import models
from django.db.models import F, Q

from events.models import Versioned

MAX_CENTS = 100_000_000


class FinanceState(models.Model):
    event = models.OneToOneField("events.Event", primary_key=True, on_delete=models.CASCADE)
    revision = models.PositiveBigIntegerField(default=0)


class ExpenseGroup(Versioned):
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE)
    title = models.CharField(max_length=80)
    sort_key = models.IntegerField(default=0)
    author = models.ForeignKey("events.Membership", null=True, on_delete=models.SET_NULL)


class CostItem(Versioned):
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE)
    group = models.ForeignKey(ExpenseGroup, null=True, on_delete=models.SET_NULL)
    author = models.ForeignKey("events.Membership", null=True, on_delete=models.SET_NULL)
    task = models.ForeignKey("preparation.Task", null=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=160)
    note = models.CharField(max_length=2000, blank=True)
    state = models.CharField(max_length=10, default="planned")
    estimated_amount_cents = models.PositiveIntegerField(null=True)
    active_expense_revision = models.ForeignKey(
        "ExpenseRevision", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    deleted = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["event", "state", "group"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(estimated_amount_cents__isnull=True) | Q(estimated_amount_cents__lte=MAX_CENTS),
                name="cost_estimate_range",
            )
        ]


class ExpenseRevision(Versioned):
    item = models.ForeignKey(CostItem, on_delete=models.CASCADE, related_name="expense_revisions")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=160)
    payer = models.ForeignKey("events.Membership", on_delete=models.RESTRICT)
    amount_cents = models.PositiveIntegerField()
    method = models.CharField(max_length=10)
    occurred_on = models.DateField()
    policy_snapshot = models.CharField(max_length=10)
    payer_state = models.CharField(max_length=10, default="pending")
    payer_confirmed_at = models.DateTimeField(null=True)
    reason = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    is_void = models.BooleanField(default=False)
    superseded_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["item", "number"], name="unique_expense_revision"),
            models.CheckConstraint(
                condition=Q(is_void=True, amount_cents=0)
                | Q(is_void=False, amount_cents__range=(1, MAX_CENTS)),
                name="expense_amount_range",
            ),
        ]


class ExpenseShare(Versioned):
    expense_revision = models.ForeignKey(ExpenseRevision, on_delete=models.CASCADE, related_name="shares")
    member = models.ForeignKey("events.Membership", on_delete=models.RESTRICT)
    amount_cents = models.PositiveIntegerField()
    input_weight = models.PositiveSmallIntegerField(null=True)
    basis_points = models.PositiveSmallIntegerField(null=True)
    state = models.CharField(max_length=10, default="pending")
    decision_basis = models.CharField(max_length=12, blank=True)
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["expense_revision", "member"], name="unique_expense_share"),
            models.CheckConstraint(condition=Q(amount_cents__lte=MAX_CENTS), name="share_amount_range"),
        ]
        indexes = [models.Index(fields=["member", "state"])]


class Transfer(Versioned):
    event = models.ForeignKey("events.Event", on_delete=models.CASCADE)
    sender = models.ForeignKey("events.Membership", on_delete=models.RESTRICT, related_name="sent_transfers")
    receiver = models.ForeignKey(
        "events.Membership", on_delete=models.RESTRICT, related_name="received_transfers"
    )
    amount_cents = models.PositiveIntegerField()
    occurred_on = models.DateField()
    note = models.CharField(max_length=500, blank=True)
    state = models.CharField(max_length=24)
    has_pending_duplicate = models.BooleanField(default=False)
    confirm_overpayment = models.BooleanField(default=False)
    response_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        indexes = [models.Index(fields=["event", "state"])]
        constraints = [
            models.CheckConstraint(condition=~Q(sender=F("receiver")), name="transfer_distinct_parties"),
            models.CheckConstraint(
                condition=Q(amount_cents__range=(1, MAX_CENTS)), name="transfer_amount_range"
            ),
        ]


class TransferCorrection(Versioned):
    transfer = models.ForeignKey(Transfer, on_delete=models.CASCADE, related_name="corrections")
    requested_by = models.ForeignKey("events.Membership", on_delete=models.RESTRICT, related_name="+")
    responded_by = models.ForeignKey(
        "events.Membership", null=True, on_delete=models.RESTRICT, related_name="+"
    )
    reason = models.CharField(max_length=500)
    response_reason = models.CharField(max_length=500, blank=True)
    state = models.CharField(max_length=12, default="pending")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["transfer"], condition=Q(state="pending"), name="one_pending_transfer_correction"
            )
        ]
