from rest_framework import serializers as d

from accounts.serializers import StrictSerializer
from materials.serializers import AttachmentRefs, FileReference

from .models import MAX_CENTS


class Cents(d.IntegerField):
    def __init__(self, **kwargs):
        kwargs.setdefault("max_value", MAX_CENTS)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if type(data) is not int:
            self.fail("invalid")
        return super().to_internal_value(data)


class GroupCreate(StrictSerializer):
    title = d.CharField(max_length=80)
    sort_key = d.IntegerField(min_value=-2147483648, max_value=2147483647, default=0)


class GroupPatch(StrictSerializer):
    title = d.CharField(max_length=80, required=False)
    sort_key = d.IntegerField(min_value=-2147483648, max_value=2147483647, required=False)


class SplitShare(StrictSerializer):
    member_id = d.UUIDField()
    amount_cents = Cents(min_value=0, required=False)
    weight = d.IntegerField(min_value=1, max_value=10_000, required=False)
    basis_points = d.IntegerField(min_value=0, max_value=10_000, required=False)

    def to_internal_value(self, data):
        if isinstance(data, dict) and any(
            key in data and type(data[key]) is not int for key in ("amount_cents", "weight", "basis_points")
        ):
            raise d.ValidationError("Split values must be integers")
        return super().to_internal_value(data)


class Split(StrictSerializer):
    method = d.ChoiceField(choices=["equal", "exact", "weights", "percent"])
    shares = SplitShare(many=True, min_length=1, max_length=200)

    def validate(self, data):
        extra = {
            "equal": set(),
            "exact": {"amount_cents"},
            "weights": {"weight"},
            "percent": {"basis_points"},
        }
        expected = {"member_id"} | extra[data["method"]]
        if any(set(share) != expected for share in data["shares"]):
            raise d.ValidationError({"shares": "Fields must match the chosen method"})
        return data


class ExpenseInput(StrictSerializer):
    payer_member_id = d.UUIDField()
    amount_cents = Cents(min_value=1)
    occurred_on = d.DateField()
    split = Split()


class ReviseExpense(ExpenseInput):
    title = d.CharField(max_length=160, required=False)
    reason = d.CharField(max_length=500)


class CostPatch(StrictSerializer):
    attachment_ids = AttachmentRefs(required=False)
    title = d.CharField(max_length=160, required=False)
    note = d.CharField(max_length=2000, allow_blank=True, required=False)
    group_id = d.UUIDField(allow_null=True, required=False)
    task_id = d.UUIDField(allow_null=True, required=False)
    estimated_amount_cents = Cents(min_value=0, allow_null=True, required=False)


class CostCreate(CostPatch):
    title = d.CharField(max_length=160)
    expense = ExpenseInput(required=False)


class RevisionDecision(StrictSerializer):
    expense_revision_id = d.UUIDField()
    amount_cents = Cents(min_value=0)


class ShareDecision(RevisionDecision):
    decision = d.ChoiceField(choices=["approve", "dispute"])
    reason = d.CharField(max_length=500, required=False)


class FinanceReason(StrictSerializer):
    reason = d.CharField(max_length=500)


class TransferSubmit(StrictSerializer):
    confirm_overpayment = d.BooleanField(default=False)


class TransferCreate(TransferSubmit):
    sender_member_id = d.UUIDField(required=False)
    receiver_member_id = d.UUIDField()
    amount_cents = Cents(min_value=1)
    occurred_on = d.DateField()
    note = d.CharField(max_length=500, allow_blank=True, default="")


class TransferDecision(StrictSerializer):
    decision = d.ChoiceField(choices=["confirm", "reject"])
    reason = d.CharField(max_length=500, allow_blank=True, default="")


class VersionDTO(d.Serializer):
    id = d.UUIDField()
    revision = d.IntegerField()
    etag = d.CharField()


class GroupDTO(VersionDTO):
    title = d.CharField()
    sort_key = d.IntegerField()
    allowed_actions = d.ListField(child=d.CharField())


class FinancePersonDTO(d.Serializer):
    member_id = d.UUIDField()
    name = d.CharField()
    is_self = d.BooleanField()
    former = d.BooleanField()


class ShareDTO(VersionDTO):
    member_id = d.UUIDField()
    member = FinancePersonDTO()
    amount_cents = d.IntegerField()
    state = d.ChoiceField(choices=["pending", "approved", "disputed"])
    decision_basis = d.CharField()
    reason = d.CharField()
    input_weight = d.IntegerField(allow_null=True)
    basis_points = d.IntegerField(allow_null=True)
    allowed_actions = d.ListField(child=d.CharField())


class ExpenseDTO(VersionDTO):
    number = d.IntegerField()
    title = d.CharField()
    payer_member_id = d.UUIDField()
    payer = FinancePersonDTO()
    amount_cents = d.IntegerField()
    occurred_on = d.DateField()
    method = d.ChoiceField(choices=["equal", "exact", "weights", "percent"])
    payer_state = d.ChoiceField(choices=["pending", "approved"])
    policy_snapshot = d.ChoiceField(choices=["confirm", "immediate"])
    reason = d.CharField()
    is_void = d.BooleanField()
    superseded = d.BooleanField()
    shares = ShareDTO(many=True)
    allowed_actions = d.ListField(child=d.CharField())


class CostDTO(VersionDTO):
    attachments = FileReference(many=True)
    title = d.CharField()
    note = d.CharField()
    group_id = d.UUIDField(allow_null=True)
    task_id = d.UUIDField(allow_null=True)
    estimated_amount_cents = d.IntegerField(allow_null=True)
    state = d.ChoiceField(choices=["planned", "paid", "voided"])
    expense_revision_id = d.UUIDField(allow_null=True)
    expense = ExpenseDTO(allow_null=True)
    allowed_actions = d.ListField(child=d.CharField())


class CorrectionDTO(VersionDTO):
    requested_by = d.UUIDField()
    responded_by = d.UUIDField(allow_null=True)
    state = d.ChoiceField(choices=["pending", "confirmed", "rejected"])
    reason = d.CharField()
    response_reason = d.CharField()


class TransferDTO(VersionDTO):
    sender_member_id = d.UUIDField()
    receiver_member_id = d.UUIDField()
    sender = FinancePersonDTO()
    receiver = FinancePersonDTO()
    amount_cents = d.IntegerField()
    occurred_on = d.DateField()
    note = d.CharField()
    state = d.ChoiceField(
        choices=["draft", "pending", "confirmed", "rejected", "cancelled", "voided_by_correction"]
    )
    has_pending_duplicate = d.BooleanField()
    response_reason = d.CharField()
    corrections = CorrectionDTO(many=True)
    allowed_actions = d.ListField(child=d.CharField())


class BalanceRow(d.Serializer):
    member = FinancePersonDTO()
    member_id = d.UUIDField()
    balance_cents = d.IntegerField()
    pending_share_cents = d.IntegerField()
    disputed_share_cents = d.IntegerField()


class Recommendation(d.Serializer):
    sender_member_id = d.UUIDField()
    receiver_member_id = d.UUIDField()
    sender = FinancePersonDTO()
    receiver = FinancePersonDTO()
    amount_cents = d.IntegerField()


class BalancesDTO(d.Serializer):
    scope = d.ChoiceField(choices=["all", "own"])
    finance_revision = d.IntegerField(required=False)
    currency = d.ChoiceField(choices=["EUR"])
    balances = BalanceRow(many=True)
    recommendations = Recommendation(many=True)
    incomplete = d.BooleanField()
    allowed_actions = d.ListField(child=d.CharField())


class FinancePage(d.Serializer):
    next_cursor = d.CharField(allow_null=True)


class GroupList(FinancePage):
    items = GroupDTO(many=True)
    allowed_actions = d.ListField(child=d.CharField())


class CostList(FinancePage):
    items = CostDTO(many=True)
    allowed_actions = d.ListField(child=d.CharField())


class RevisionList(FinancePage):
    items = ExpenseDTO(many=True)


class TransferList(FinancePage):
    items = TransferDTO(many=True)
    allowed_actions = d.ListField(child=d.CharField())


class StatementEvent(d.Serializer):
    id = d.UUIDField()
    title = d.CharField()


class StatementList(FinancePage):
    items = StatementEvent(many=True)


class StatementDTO(d.Serializer):
    event = StatementEvent()
    balances = BalancesDTO()
    costs = CostList()
    transfers = TransferList()
