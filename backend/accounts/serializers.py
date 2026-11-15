from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from measurement.serializers import ConsentStatus

from .crypto import normalize_email


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError("Expected object")
        unknown = set(data) - set(self.fields)
        if unknown:
            raise serializers.ValidationError({key: ["Unknown field"] for key in sorted(unknown)})
        return super().to_internal_value(data)


class EmailField(serializers.CharField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        try:
            return normalize_email(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError("Invalid email", code="invalid") from exc


class EmailSerializer(StrictSerializer):
    email = EmailField(max_length=254)


class RegisterSerializer(EmailSerializer):
    password = serializers.CharField(min_length=12, max_length=128, trim_whitespace=False, write_only=True)
    nickname = serializers.RegexField(r"^[a-z0-9_]{3,30}$")
    display_name = serializers.CharField(min_length=1, max_length=80)
    locale = serializers.ChoiceField(choices=["de", "en"], default="de")
    adult_confirmed = serializers.BooleanField()

    def validate_adult_confirmed(self, value):
        if not value:
            raise serializers.ValidationError("Adult confirmation required", code="required")
        return value


class LoginSerializer(EmailSerializer):
    password = serializers.CharField(max_length=128, trim_whitespace=False, write_only=True)


class TokenSerializer(StrictSerializer):
    token = serializers.CharField(min_length=40, max_length=256, write_only=True)


class VerifySerializer(TokenSerializer):
    password = serializers.CharField(max_length=128, trim_whitespace=False, write_only=True, required=False)


class ResetSerializer(TokenSerializer):
    password = serializers.CharField(min_length=12, max_length=128, trim_whitespace=False, write_only=True)


class PasswordSerializer(StrictSerializer):
    password = serializers.CharField(max_length=128, trim_whitespace=False, write_only=True)


class ProfilePatchSerializer(StrictSerializer):
    avatar_id = serializers.UUIDField(allow_null=True, required=False)
    nickname = serializers.RegexField(r"^[a-z0-9_]{3,30}$", required=False)
    display_name = serializers.CharField(min_length=1, max_length=80, required=False)
    locale = serializers.ChoiceField(choices=["de", "en"], required=False)
    timezone = serializers.CharField(max_length=80, required=False)
    discoverable = serializers.BooleanField(required=False)

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise serializers.ValidationError("Invalid timezone") from exc
        return value

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("No changes")
        return attrs


class AccountSerializer(serializers.Serializer):
    analytics_consent = serializers.SerializerMethodField()
    avatar_id = serializers.SerializerMethodField()
    id = serializers.UUIDField()
    revision = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    nickname = serializers.CharField()
    display_name = serializers.CharField()
    email = serializers.CharField()
    email_verified = serializers.SerializerMethodField()
    locale = serializers.CharField()
    timezone = serializers.CharField()
    discoverable = serializers.BooleanField()
    state = serializers.CharField()
    is_staff = serializers.BooleanField(read_only=True)

    @extend_schema_field(ConsentStatus)
    def get_analytics_consent(self, obj):
        from measurement.services import preference

        return preference(obj)

    def get_email_verified(self, obj) -> bool:
        return obj.email_verified_at is not None

    def get_avatar_id(self, obj) -> str | None:
        from materials.models import Attachment

        identifier = (
            Attachment.objects.filter(
                binding_kind="account_avatar",
                parent_id=obj.pk,
                state="ready",
            )
            .values_list("pk", flat=True)
            .first()
        )
        return str(identifier) if identifier else None


class AccountSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    nickname = serializers.CharField()
    display_name = serializers.CharField()


class SessionSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    issued_at = serializers.DateTimeField()
    last_seen_at = serializers.DateTimeField()
    expires_at = serializers.DateTimeField()
    is_current = serializers.BooleanField()


class SessionListSerializer(serializers.Serializer):
    items = SessionSerializer(many=True)
    next_cursor = serializers.CharField(allow_null=True)


class AccountListSerializer(serializers.Serializer):
    items = AccountSummarySerializer(many=True)
    next_cursor = serializers.CharField(allow_null=True)


class AckSerializer(serializers.Serializer):
    ok = serializers.BooleanField()
    operation_id = serializers.UUIDField(required=False)


class CsrfSerializer(serializers.Serializer):
    csrf_token = serializers.CharField()


class FieldErrorSerializer(serializers.Serializer):
    field = serializers.CharField()
    code = serializers.CharField()


class ErrorSerializer(serializers.Serializer):
    code = serializers.CharField()
    message_key = serializers.CharField()
    request_id = serializers.UUIDField()
    fields = FieldErrorSerializer(many=True)
