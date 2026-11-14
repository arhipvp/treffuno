import re
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rest_framework import serializers as d

from accounts.serializers import StrictSerializer
from events.serializers import OffsetDateTime, local_instant


def times(attrs, context, sides=("starts", "ends")):
    instance = context.get("instance")
    event = context["event"]
    zone = attrs.get("timezone") or event.timezone
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise d.ValidationError({"timezone": "Invalid timezone"}) from exc
    for side in sides:
        name = side + "_local"
        if name in attrs:
            if side + "_at" in attrs:
                raise d.ValidationError("Conflicting time inputs")
            value = attrs.pop(name)
            attrs[side + "_at"] = (
                local_instant(value, zone, attrs.pop(side + "_fold", None)) if value else None
            )
        elif side + "_fold" in attrs:
            raise d.ValidationError("Fold needs local time")
    if sides == ("starts", "ends"):
        start = attrs.get("starts_at", getattr(instance, "starts_at", None))
        end = attrs.get("ends_at", getattr(instance, "ends_at", None))
        if end and (not start or end <= start):
            raise d.ValidationError({"ends_at": "End must follow start"})
    return attrs


class TimeInput(StrictSerializer):
    starts_at = OffsetDateTime(allow_null=True, required=False)
    ends_at = OffsetDateTime(allow_null=True, required=False)
    starts_local = d.CharField(allow_null=True, allow_blank=True, required=False, max_length=40)
    ends_local = d.CharField(allow_null=True, allow_blank=True, required=False, max_length=40)
    starts_fold = d.ChoiceField(choices=[0, 1], required=False)
    ends_fold = d.ChoiceField(choices=[0, 1], required=False)

    def validate(self, attrs):
        if not attrs:
            raise d.ValidationError("No changes")
        return times(attrs, self.context)


class ProgramPatch(TimeInput):
    title = d.CharField(max_length=160, required=False)
    description = d.CharField(max_length=10000, allow_blank=True, required=False)
    location_label = d.CharField(max_length=500, allow_blank=True, required=False)


class ProgramCreate(ProgramPatch):
    title = d.CharField(max_length=160)


class TaskPatch(StrictSerializer):
    from materials.serializers import AttachmentRefs

    attachment_ids = AttachmentRefs(required=False)
    title = d.CharField(max_length=160, required=False)
    description = d.CharField(max_length=10000, allow_blank=True, required=False)
    group_label = d.CharField(max_length=80, allow_blank=True, required=False)
    due_at = OffsetDateTime(allow_null=True, required=False)
    due_local = d.CharField(allow_null=True, allow_blank=True, required=False, max_length=40)
    due_fold = d.ChoiceField(choices=[0, 1], required=False)
    state = d.ChoiceField(choices=["open", "in_progress", "done", "cancelled"], required=False)
    priority = d.ChoiceField(choices=["normal", "high"], required=False)
    assignment_mode = d.ChoiceField(choices=["inherit", "accept", "direct"], required=False)

    def validate(self, attrs):
        if not attrs:
            raise d.ValidationError("No changes")
        return times(attrs, self.context, ("due",))


class TaskCreate(TaskPatch):
    title = d.CharField(max_length=160)


class PreparationReason(StrictSerializer):
    reason = d.CharField(max_length=1000)


Reason = PreparationReason


class AssignTask(StrictSerializer):
    member_id = d.UUIDField()


class AssignmentResponse(StrictSerializer):
    decision = d.ChoiceField(choices=["accept", "decline"])
    reason = d.CharField(max_length=1000, allow_blank=True, required=False, default="")


class PollOptionInput(TimeInput):
    label = d.CharField(max_length=200)
    timezone = d.CharField(max_length=80, allow_null=True, allow_blank=True, required=False)
    location_label = d.CharField(max_length=500, allow_null=True, allow_blank=True, required=False)


class PollPatch(StrictSerializer):
    question = d.CharField(max_length=200, required=False)
    kind = d.ChoiceField(choices=["date", "location", "custom"], required=False)
    mode = d.ChoiceField(choices=["single", "multiple"], required=False)
    options = PollOptionInput(many=True, min_length=2, max_length=20, required=False)
    closes_at = OffsetDateTime(allow_null=True, required=False)
    closes_local = d.CharField(allow_null=True, allow_blank=True, required=False, max_length=40)
    closes_fold = d.ChoiceField(choices=[0, 1], required=False)

    def validate(self, attrs):
        if not attrs:
            raise d.ValidationError("No changes")
        attrs = times(attrs, self.context, ("closes",))
        kind = attrs.get("kind", getattr(self.context.get("instance"), "kind", None))
        for option in attrs.get("options", []):
            if kind == "date":
                if not option.get("starts_at"):
                    raise d.ValidationError({"options": "Date requires a start"})
                option["timezone"] = option.get("timezone") or self.context["event"].timezone
            elif option.get("starts_at") or option.get("ends_at"):
                raise d.ValidationError({"options": "Only date options have times"})
            if kind == "location":
                option["location_label"] = option.get("location_label") or option["label"]
            option["timezone"] = option.get("timezone") or ""
            option["location_label"] = option.get("location_label") or ""
        return attrs


class PollCreate(PollPatch):
    question = d.CharField(max_length=200)
    kind = d.ChoiceField(choices=["date", "location", "custom"])
    mode = d.ChoiceField(choices=["single", "multiple"])
    options = PollOptionInput(many=True, min_length=2, max_length=20)


class VoteInput(StrictSerializer):
    option_ids = d.ListField(child=d.UUIDField(), max_length=20)


class PollDecision(StrictSerializer):
    selected_option_id = d.UUIDField(allow_null=True, required=False)
    decision_note = d.CharField(max_length=2000, allow_blank=True, required=False, default="")


class PositiveQuantity(d.DecimalField):
    def __init__(self, **kwargs):
        super().__init__(max_digits=12, decimal_places=3, min_value=Decimal("0.001"), **kwargs)

    def to_internal_value(self, data):
        if not isinstance(data, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,3})?", data):
            raise d.ValidationError("Quantity must be a decimal string")
        return super().to_internal_value(data)


class BringPatch(StrictSerializer):
    title = d.CharField(max_length=160, required=False)
    group_label = d.CharField(max_length=80, allow_blank=True, required=False)
    unit = d.CharField(max_length=30, required=False)
    required_quantity = PositiveQuantity(required=False)
    note = d.CharField(max_length=2000, allow_blank=True, required=False)

    def validate(self, attrs):
        if not attrs:
            raise d.ValidationError("No changes")
        return attrs


class BringCreate(BringPatch):
    title = d.CharField(max_length=160)
    unit = d.CharField(max_length=30)
    required_quantity = PositiveQuantity()


class BringClaimInput(StrictSerializer):
    quantity = PositiveQuantity()
    state = d.ChoiceField(choices=["committed", "fulfilled"])
    reason = d.CharField(max_length=1000, allow_blank=True, required=False, default="")


class FulfillmentInput(StrictSerializer):
    fulfilled = d.BooleanField()
    reason = d.CharField(max_length=1000, allow_blank=True, required=False, default="")


class ProgramTimes(StrictSerializer):
    id = d.UUIDField()
    revision = d.IntegerField(min_value=1)
    starts_local = d.CharField(max_length=40, allow_null=True, allow_blank=True)
    ends_local = d.CharField(max_length=40, allow_null=True, allow_blank=True)
    starts_fold = d.ChoiceField(choices=[0, 1], required=False)
    ends_fold = d.ChoiceField(choices=[0, 1], required=False)


class ScheduleChange(TimeInput):
    timezone = d.CharField(max_length=80, required=False)


class RescheduleInput(StrictSerializer):
    event = ScheduleChange()
    program_etag = d.CharField(max_length=150, required=False)
    program_items = ProgramTimes(many=True, max_length=1000, required=False)


class ApplyPoll(StrictSerializer):
    event_etag = d.CharField(max_length=150)
    program_etag = d.CharField(max_length=150, required=False)
    program_items = ProgramTimes(many=True, max_length=1000, required=False)


class BaseDTO(d.Serializer):
    id = d.UUIDField()
    revision = d.IntegerField()
    etag = d.CharField()
    created_at = d.DateTimeField()
    updated_at = d.DateTimeField()
    deleted = d.BooleanField()
    allowed_actions = d.ListField(child=d.CharField())


class ProgramDTO(BaseDTO):
    title = d.CharField()
    description = d.CharField()
    starts_at = d.DateTimeField(allow_null=True)
    ends_at = d.DateTimeField(allow_null=True)
    location_label = d.CharField()
    sort_key = d.IntegerField()
    overlaps = d.ListField(child=d.UUIDField())


class TaskDTO(BaseDTO):
    from materials.serializers import FileReference

    attachments = FileReference(many=True)
    title = d.CharField()
    description = d.CharField()
    group_label = d.CharField()
    due_at = d.DateTimeField(allow_null=True)
    state = d.CharField()
    priority = d.CharField()
    assignment_mode = d.CharField()
    effective_assignment_mode = d.CharField()
    author_member_id = d.UUIDField(allow_null=True)
    author_name = d.CharField()
    author_is_self = d.BooleanField()
    assignee_member_id = d.UUIDField(allow_null=True)
    assignee_name = d.CharField()
    assignee_is_self = d.BooleanField()
    assignment_state = d.CharField(allow_null=True)
    completed_by = d.UUIDField(allow_null=True)
    completed_at = d.DateTimeField(allow_null=True)
    completion_is_self = d.BooleanField()
    limited = d.BooleanField()


class PollOptionDTO(d.Serializer):
    id = d.UUIDField()
    label = d.CharField()
    starts_at = d.DateTimeField(allow_null=True)
    ends_at = d.DateTimeField(allow_null=True)
    timezone = d.CharField()
    location_label = d.CharField()
    votes = d.IntegerField()


class BallotDTO(d.Serializer):
    member_id = d.UUIDField(allow_null=True)
    display_name = d.CharField()
    option_ids = d.ListField(child=d.UUIDField())
    former = d.BooleanField()
    is_self = d.BooleanField()


class PollDTO(BaseDTO):
    question = d.CharField()
    kind = d.CharField()
    mode = d.CharField()
    state = d.CharField()
    author_member_id = d.UUIDField(allow_null=True)
    author_name = d.CharField()
    author_is_self = d.BooleanField()
    closes_at = d.DateTimeField(allow_null=True)
    closed_at = d.DateTimeField(allow_null=True)
    has_ever_voted = d.BooleanField()
    voting_open = d.BooleanField()
    selected_option_id = d.UUIDField(allow_null=True)
    decision_note = d.CharField()
    decision_status = d.CharField()
    decided_at = d.DateTimeField(allow_null=True)
    options = PollOptionDTO(many=True)
    votes = BallotDTO(many=True)
    my_option_ids = d.ListField(child=d.UUIDField())
    my_vote_etag = d.CharField()


class ClaimDTO(d.Serializer):
    id = d.UUIDField()
    revision = d.IntegerField()
    etag = d.CharField()
    member_id = d.UUIDField(allow_null=True)
    display_name = d.CharField()
    is_self = d.BooleanField()
    former = d.BooleanField()
    quantity = d.CharField()
    state = d.CharField()
    fulfilled_by = d.UUIDField(allow_null=True)
    fulfilled_at = d.DateTimeField(allow_null=True)
    fulfillment_is_self = d.BooleanField()


class BringDTO(BaseDTO):
    title = d.CharField()
    group_label = d.CharField()
    unit = d.CharField()
    required_quantity = d.CharField()
    note = d.CharField()
    author_member_id = d.UUIDField(allow_null=True)
    author_name = d.CharField()
    author_is_self = d.BooleanField()
    claimed_quantity = d.CharField()
    fulfilled_quantity = d.CharField()
    remaining_quantity = d.CharField()
    claims = ClaimDTO(many=True)
    my_claim = ClaimDTO(allow_null=True)
    my_claim_etag = d.CharField()
    limited = d.BooleanField()


class DutyDTO(d.Serializer):
    id = d.UUIDField()
    kind = d.CharField()
    event_id = d.UUIDField()
    event_title = d.CharField()
    timezone = d.CharField()
    resource_id = d.UUIDField()
    title = d.CharField()
    state = d.CharField()
    due_at = d.DateTimeField(allow_null=True)
    quantity = d.CharField(allow_null=True)
    unit = d.CharField()
    etag = d.CharField()
    can_read = d.BooleanField()
    allowed_actions = d.ListField(child=d.CharField())


def collection(name, item):
    return type(
        name, (d.Serializer,), {"items": item(many=True), "next_cursor": d.CharField(allow_null=True)}
    )


ProgramList = type(
    "ProgramList",
    (collection("ProgramPage", ProgramDTO),),
    {"collection_etag": d.CharField(), "allowed_actions": d.ListField(child=d.CharField())},
)
TaskList = collection("TaskList", TaskDTO)
PollList = collection("PollList", PollDTO)
BringList = collection("BringList", BringDTO)
DutyList = collection("DutyList", DutyDTO)
