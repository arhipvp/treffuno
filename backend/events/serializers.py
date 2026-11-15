from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rest_framework import serializers as d

from accounts.http import DomainError
from accounts.serializers import AccountSummarySerializer, StrictSerializer

from .models import Event, policy_default


def local_instant(value, zone, fold):
    try:
        local = datetime.fromisoformat(value)
        if local.tzinfo:
            raise ValueError
    except ValueError as exc:
        raise d.ValidationError("Invalid local date/time") from exc
    variants = {}
    for f in [0, 1]:
        candidate = local.replace(tzinfo=ZoneInfo(zone), fold=f)
        if candidate.astimezone(ZoneInfo("UTC")).astimezone(ZoneInfo(zone)).replace(tzinfo=None) == local:
            variants[f] = candidate
    if not variants:
        raise DomainError("LOCAL_TIME_INVALID", 422)
    if len({v.utcoffset() for v in variants.values()}) > 1 and fold is None:
        raise DomainError("LOCAL_TIME_AMBIGUOUS", 422)
    return variants.get(fold if fold is not None else 0, next(iter(variants.values())))


class OffsetDateTime(d.DateTimeField):
    def to_internal_value(self, value):
        if value is not None:
            try:
                if datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is None:
                    raise ValueError
            except (ValueError, TypeError, AttributeError) as exc:
                raise d.ValidationError("Explicit UTC offset required") from exc
        return super().to_internal_value(value)


class EventPatch(StrictSerializer):
    cover_attachment_id = d.UUIDField(allow_null=True, required=False)
    title = d.CharField(max_length=160, required=False)
    description = d.CharField(max_length=10000, allow_blank=True, required=False)
    timezone = d.CharField(max_length=80, required=False)
    starts_at = OffsetDateTime(allow_null=True, required=False)
    ends_at = OffsetDateTime(allow_null=True, required=False)
    starts_local = d.CharField(max_length=40, allow_null=True, required=False)
    ends_local = d.CharField(max_length=40, allow_null=True, required=False)
    starts_fold = d.ChoiceField(choices=[0, 1], required=False)
    ends_fold = d.ChoiceField(choices=[0, 1], required=False)
    city = d.CharField(max_length=120, allow_blank=True, required=False)
    venue = d.CharField(max_length=500, allow_blank=True, required=False)
    online_url = d.URLField(max_length=2000, allow_blank=True, allow_null=True, required=False)

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise d.ValidationError("Invalid timezone") from exc
        return value

    def validate(self, attrs):
        if not attrs:
            raise d.ValidationError("No changes")
        event = self.context.get("event")
        zone = attrs.get("timezone", event.timezone if event else "Europe/Berlin")
        for side in ["starts", "ends"]:
            if side + "_local" in attrs:
                if side + "_at" in attrs:
                    raise d.ValidationError("Conflicting time inputs")
                val = attrs.pop(side + "_local")
                attrs[side + "_at"] = (
                    local_instant(val, zone, attrs.pop(side + "_fold", None)) if val else None
                )
            elif side + "_fold" in attrs:
                raise d.ValidationError("Fold needs local time")
        start = attrs.get("starts_at", event.starts_at if event else None)
        end = attrs.get("ends_at", event.ends_at if event else None)
        if end and (not start or end <= start):
            raise d.ValidationError({"ends_at": "End must follow start"})
        if attrs.get("online_url") is None and "online_url" in attrs:
            attrs["online_url"] = ""
        return attrs


class EventCreate(EventPatch):
    title = d.CharField(max_length=160)
    timezone = d.CharField(max_length=80)
    measurement_flow_id = d.UUIDField(required=False, allow_null=True, write_only=True)

    def validate(self, attrs):
        if "cover_attachment_id" in attrs:
            raise d.ValidationError("Create the event before uploading a cover")
        return super().validate(attrs)


class Reason(StrictSerializer):
    reason = d.CharField(max_length=1000, allow_blank=True, required=False, default="")


class SettingsPatch(StrictSerializer):
    modules = d.DictField(child=d.BooleanField(), required=False)
    capacity = d.IntegerField(min_value=1, max_value=10000, allow_null=True, required=False)
    allow_companions = d.BooleanField(required=False)
    max_companions = d.IntegerField(min_value=0, max_value=20, required=False)
    waitlist_enabled = d.BooleanField(required=False)
    join_policy = d.ChoiceField(choices=["auto", "request"], required=False)
    task_assignment_default = d.ChoiceField(choices=["accept", "direct"], required=False)
    share_policy = d.ChoiceField(choices=["confirm", "immediate"], required=False)
    invitation_preview_exact_location = d.BooleanField(required=False)
    calendar_enabled = d.BooleanField(required=False)

    def validate_modules(self, value):
        if set(value) - {"tasks", "polls", "bring", "discussions", "finances", "album"}:
            raise d.ValidationError("Unknown module")
        return value

    def validate(self, attrs):
        if not attrs:
            raise d.ValidationError("No changes")
        return attrs


class RolePolicy(StrictSerializer):
    coorganizer = d.DictField(child=d.JSONField())
    participant = d.DictField(child=d.JSONField())

    def validate(self, attrs):
        for permissions in attrs.values():
            expected = policy_default()["participant"]
            if set(permissions) != set(expected):
                raise d.ValidationError("Complete known policy required")
            for key, value in permissions.items():
                if key == "finances.view":
                    if not isinstance(value, str) or value not in {"all", "own", "none"}:
                        raise d.ValidationError("Invalid finance scope")
                elif not isinstance(value, bool):
                    raise d.ValidationError("Boolean required")
            if permissions["event.roles.write"]:
                raise DomainError("OWNER_ONLY", 422)
            if (
                (permissions["finances.create"] and permissions["finances.view"] == "none")
                or (permissions["tasks.assign"] and not permissions["members.view"])
                or (
                    not permissions["event.view"]
                    and any(v not in {False, "none"} for k, v in permissions.items() if k != "event.view")
                )
            ):
                raise DomainError("POLICY_DEPENDENCY", 422)
        return attrs


class Rsvp(StrictSerializer):
    response = d.ChoiceField(choices=["yes", "no"])
    accompanying_adults = d.IntegerField(min_value=0, max_value=20, default=0)
    accompanying_children = d.IntegerField(min_value=0, max_value=20, default=0)


class GuestRsvp(Rsvp):
    display_name = d.CharField(max_length=80, allow_blank=True, required=False)


class GuestClaim(StrictSerializer):
    claim_grant = d.CharField(min_length=40, max_length=256, required=False, write_only=True)


class InvitationCreate(StrictSerializer):
    target_account_id = d.UUIDField(allow_null=True, required=False)
    guest_label = d.CharField(max_length=80, allow_blank=True, allow_null=True, required=False)
    guest_email = d.CharField(max_length=254, allow_null=True, required=False)
    purpose = d.ChoiceField(choices=["participation", "management"])
    requested_role = d.ChoiceField(choices=["participant", "coorganizer"], default="participant")

    def validate(self, attrs):
        if attrs.get("guest_email") is not None:
            raise DomainError("FEATURE_GATED", 409)
        if attrs.get("target_account_id") and attrs.get("guest_label"):
            raise d.ValidationError("Choose account or manual guest")
        if not attrs.get("target_account_id") and attrs["requested_role"] != "participant":
            raise d.ValidationError("Guest cannot be coorganizer")
        if attrs["purpose"] == "management" and (
            not attrs.get("target_account_id") or attrs["requested_role"] != "coorganizer"
        ):
            raise d.ValidationError("Management invitation requires an account coorganizer")
        return attrs


class MemberRole(StrictSerializer):
    role = d.ChoiceField(choices=["coorganizer", "participant"])


class Visibility(StrictSerializer):
    visibility = d.ChoiceField(choices=["personal", "unlisted"])


class OwnershipCreate(StrictSerializer):
    candidate_member_id = d.UUIDField()
    password = d.CharField(max_length=128, write_only=True)


class OwnershipAccept(StrictSerializer):
    offer_id = d.UUIDField()


class IdList(StrictSerializer):
    ids = d.ListField(child=d.UUIDField(), min_length=1, max_length=10000)
    reason = d.CharField(max_length=1000)


class ContactCreate(StrictSerializer):
    target_account_id = d.UUIDField(required=False, allow_null=True)
    email = d.CharField(required=False, allow_null=True)
    label = d.CharField(max_length=80)
    note = d.CharField(max_length=1000, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs.get("email") is not None:
            raise DomainError("FEATURE_GATED", 409)
        if not attrs.get("target_account_id"):
            raise d.ValidationError({"target_account_id": "Required"})
        return attrs


class ContactPatch(StrictSerializer):
    label = d.CharField(max_length=80, required=False)
    note = d.CharField(max_length=1000, allow_blank=True, required=False)


class BlockCreate(StrictSerializer):
    organizer_id = d.UUIDField(required=False, allow_null=True)
    scope = d.ChoiceField(choices=["organizer", "global_invites", "global_optional"])

    def validate(self, attrs):
        if (attrs["scope"] == "organizer") != bool(attrs.get("organizer_id")):
            raise d.ValidationError("Organizer scope requires organizer_id only")
        return attrs


# Explicit response allowlists; all personalized data is assembled after authorization.
class MemberDTO(d.Serializer):
    avatar_id = d.UUIDField(allow_null=True, required=False)
    etag = d.CharField()
    id = d.UUIDField()
    revision = d.IntegerField()
    account_id = d.UUIDField(allow_null=True)
    display_name = d.CharField()
    role = d.CharField()
    state = d.CharField()
    rsvp = d.CharField()
    accompanying_adults = d.IntegerField()
    accompanying_children = d.IntegerField()
    offer_expires_at = d.DateTimeField(allow_null=True)
    queued_at = d.DateTimeField(allow_null=True)
    paused = d.BooleanField()


class EventDTO(d.ModelSerializer):
    cover_attachment_id = d.UUIDField(allow_null=True)
    owner_id = d.UUIDField()
    modules = d.DictField(child=d.BooleanField())
    etag = d.SerializerMethodField()
    my_membership = MemberDTO()
    allowed_actions = d.ListField(child=d.CharField())
    finance_scope = d.ChoiceField(choices=["none", "own", "all"])
    occupied_seats = d.IntegerField()
    ownership_candidate = d.BooleanField()

    def get_etag(self, obj) -> str:
        from .services import tag

        return tag(obj)

    class Meta:
        model = Event
        fields = [
            "id",
            "revision",
            "created_at",
            "updated_at",
            "owner_id",
            "cover_attachment_id",
            "modules",
            "etag",
            "title",
            "description",
            "timezone",
            "starts_at",
            "ends_at",
            "city",
            "venue",
            "online_url",
            "visibility",
            "lifecycle",
            "cancellation_reason",
            "my_membership",
            "allowed_actions",
            "finance_scope",
            "calendar_enabled",
            "occupied_seats",
            "ownership_candidate",
            "capacity",
            "allow_companions",
            "max_companions",
            "waitlist_enabled",
            "join_policy",
        ]


class SettingsDTO(d.ModelSerializer):
    revision = d.IntegerField(source="settings_revision")
    modules = d.DictField(child=d.BooleanField())

    class Meta:
        model = Event
        fields = [
            "revision",
            "modules",
            "capacity",
            "allow_companions",
            "max_companions",
            "waitlist_enabled",
            "join_policy",
            "task_assignment_default",
            "share_policy",
            "invitation_preview_exact_location",
            "calendar_enabled",
        ]


class PolicyDTO(RolePolicy):
    revision = d.IntegerField(read_only=True)


class PreviewDTO(d.Serializer):
    is_seat_offer = d.BooleanField(required=False)
    offer_expires_at = d.DateTimeField(allow_null=True, required=False)
    accompanying_adults = d.IntegerField(required=False)
    accompanying_children = d.IntegerField(required=False)
    display_name = d.CharField(required=False)
    title = d.CharField()
    description = d.CharField()
    organizer_name = d.CharField()
    timezone = d.CharField()
    starts_at = d.DateTimeField(allow_null=True)
    ends_at = d.DateTimeField(allow_null=True)
    city = d.CharField()
    venue = d.CharField()
    online_url = d.CharField()
    allow_companions = d.BooleanField()
    max_companions = d.IntegerField()
    join_policy = d.CharField()


class InvitationDTO(d.Serializer):
    target_name = d.CharField()
    can_rotate = d.BooleanField()
    etag = d.CharField()
    id = d.UUIDField()
    revision = d.IntegerField()
    event_id = d.UUIDField()
    membership_id = d.UUIDField()
    purpose = d.CharField()
    state = d.CharField()
    expires_at = d.DateTimeField()
    participation_etag = d.CharField()
    preview = PreviewDTO()
    claimable = d.BooleanField()


class LinkDTO(d.Serializer):
    id = d.UUIDField()
    revision = d.IntegerField()
    token = d.CharField()
    expires_at = d.DateTimeField(allow_null=True)


class InviteCreatedDTO(d.Serializer):
    invitation = InvitationDTO()
    link = LinkDTO(allow_null=True)


class GuestResponseDTO(d.Serializer):
    state = d.CharField()
    guest_receipt = d.CharField()
    claim_grant = d.CharField()
    receipt_expires_at = d.DateTimeField()


class OwnershipDTO(d.Serializer):
    id = d.UUIDField()
    revision = d.IntegerField()
    candidate_member_id = d.UUIDField()
    expires_at = d.DateTimeField()
    state = d.CharField()


class ContactDTO(d.Serializer):
    etag = d.CharField()
    id = d.UUIDField()
    revision = d.IntegerField()
    target_account_id = d.UUIDField()
    label = d.CharField()
    note = d.CharField()
    profile = AccountSummarySerializer(allow_null=True)


class BlockDTO(d.Serializer):
    etag = d.SerializerMethodField()
    id = d.UUIDField()
    revision = d.IntegerField()
    organizer_id = d.UUIDField(allow_null=True)
    scope = d.CharField()

    def get_etag(self, obj) -> str:
        from .services import tag

        return tag(obj)


def collection(name, item):
    return type(
        name, (d.Serializer,), {"items": item(many=True), "next_cursor": d.CharField(allow_null=True)}
    )


EventList = collection("EventList", EventDTO)
MemberList = collection("MemberList", MemberDTO)
InvitationList = collection("InvitationList", InvitationDTO)
ContactList = collection("ContactList", ContactDTO)
SuggestionList = collection("SuggestionList", AccountSummarySerializer)
BlockList = collection("BlockList", BlockDTO)
