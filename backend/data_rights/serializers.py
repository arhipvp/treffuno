from rest_framework import serializers as d

from accounts.serializers import StrictSerializer


class ExportInput(StrictSerializer):
    event_id = d.UUIDField(required=False)
    scope = d.ChoiceField(choices=("account", "event", "photos"))
    format = d.ChoiceField(choices=("json", "csv", "zip"))

    def validate(self, attrs):
        formats = {"account": ("json",), "event": ("json", "csv"), "photos": ("zip",)}
        if attrs["format"] not in formats[attrs["scope"]] or (
            ("event_id" in attrs) != (attrs["scope"] != "account")
        ):
            raise d.ValidationError("Invalid combination of export scope, format and event")
        return attrs


class ExportDTO(d.Serializer):
    id = d.UUIDField()
    event_id = d.UUIDField(allow_null=True)
    scope = d.CharField()
    format = d.CharField()
    state = d.CharField()
    failure = d.CharField(allow_blank=True)
    created_at = d.DateTimeField()
    expires_at = d.DateTimeField(allow_null=True)


class ExportPage(d.Serializer):
    items = ExportDTO(many=True)
    next_cursor = d.CharField(allow_null=True)


class DeletionInput(StrictSerializer):
    scope = d.ChoiceField(choices=("account",))
    password = d.CharField(trim_whitespace=False, max_length=128, write_only=True)


class Person(d.Serializer):
    id = d.UUIDField()
    name = d.CharField()


class OwnedEvent(d.Serializer):
    id = d.UUIDField()
    title = d.CharField()
    etag = d.CharField()
    candidates = Person(many=True)
    offer_id = d.UUIDField(allow_null=True)
    offer_expires_at = d.DateTimeField(allow_null=True)


class DeletionDTO(d.Serializer):
    state = d.CharField()
    requested_at = d.DateTimeField(allow_null=True)
    grace_until = d.DateTimeField(allow_null=True)
    due_at = d.DateTimeField(allow_null=True)
    owned_events = OwnedEvent(many=True)


class MfaInput(StrictSerializer):
    kind = d.ChoiceField(choices=("totp", "recovery"))
    code = d.CharField(trim_whitespace=False, max_length=32, write_only=True)


class MfaDTO(d.Serializer):
    expires_at = d.DateTimeField()


class StaffStatus(d.Serializer):
    database = d.CharField()
    queue = d.CharField()
    storage = d.CharField()
    mail = d.CharField()
    exports = d.DictField(child=d.IntegerField())
    deletions = d.DictField(child=d.IntegerField())
    deliveries = d.DictField(child=d.IntegerField())
    gates = d.DictField(child=d.BooleanField())
