from rest_framework import serializers as d

from accounts.serializers import StrictSerializer

from .models import GROUPS

SCOPES = ("event", "organizer", "global_invites", "global_optional")


class NoticeDTO(d.Serializer):
    id = d.UUIDField()
    type = d.CharField()
    event_id = d.UUIDField(allow_null=True)
    resource_id = d.UUIDField()
    path = d.CharField()
    created_at = d.DateTimeField()
    read_at = d.DateTimeField(allow_null=True)


class NoticePage(d.Serializer):
    items = NoticeDTO(many=True)
    next_cursor = d.CharField(allow_null=True)
    unread_count = d.IntegerField()


class ReadNotices(StrictSerializer):
    ids = d.ListField(child=d.UUIDField(), min_length=1, max_length=100)


class ReadResult(d.Serializer):
    unread_count = d.IntegerField()


class Category(StrictSerializer):
    type_group = d.ChoiceField(choices=GROUPS)
    in_app = d.BooleanField()
    email = d.BooleanField()


class PreferencesDTO(d.Serializer):
    preferences = Category(many=True)
    muted_event_ids = d.ListField(child=d.UUIDField())
    etag = d.CharField()


class Mute(StrictSerializer):
    event_id = d.UUIDField()
    muted = d.BooleanField()


class PreferencesPatch(StrictSerializer):
    preferences = Category(many=True, required=False)
    event = Mute(required=False)

    def validate(self, attrs):
        groups = [value["type_group"] for value in attrs.get("preferences", [])]
        if not attrs or len(groups) != len(set(groups)):
            raise d.ValidationError("Invalid preferences")
        return attrs


class GuestSubscribe(StrictSerializer):
    email = d.EmailField(max_length=254)
    calendar = d.BooleanField()
    important_changes = d.BooleanField()
    requested_by_recipient = d.BooleanField()
    locale = d.ChoiceField(choices=("de", "en"), default="de")

    def validate(self, attrs):
        if not attrs["requested_by_recipient"] or not (attrs["calendar"] or attrs["important_changes"]):
            raise d.ValidationError("Consent for a purpose is required")
        return attrs


class Token(StrictSerializer):
    token = d.RegexField(r"^[A-Za-z0-9_-]{43}$")


class Unsubscribe(Token):
    scope = d.ChoiceField(choices=SCOPES)
