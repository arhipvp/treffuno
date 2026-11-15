from rest_framework import serializers as s

from .services import SCENARIO


class ConsentInput(s.Serializer):
    enabled = s.BooleanField()
    consent_version = s.CharField(max_length=40)


class ConsentStatus(s.Serializer):
    available = s.BooleanField()
    enabled = s.BooleanField()
    consent_version = s.CharField()
    granted_at = s.DateTimeField(allow_null=True)


class FlowInput(s.Serializer):
    scenario_id = s.ChoiceField(choices=[SCENARIO])
    page = s.ChoiceField(choices=["events", "event_create"])
    locale = s.ChoiceField(choices=["de", "en"])


class FlowOutput(s.Serializer):
    flow_id = s.UUIDField()
    open_operation_id = s.UUIDField()


class AckInput(s.Serializer):
    scenario_id = s.ChoiceField(choices=[SCENARIO])
    phase = s.ChoiceField(choices=["result_success"])
    flow_id = s.UUIDField()
    operation_id = s.UUIDField()


class AckOutput(s.Serializer):
    ok = s.BooleanField()


class Usage(s.Serializer):
    status = s.ChoiceField(choices=["unknown", "stale", "ok"])
    last_success_at = s.DateTimeField(allow_null=True)
    pending = s.IntegerField()
    delivered = s.IntegerField()
    expired = s.IntegerField()
    failed = s.IntegerField()
    erasures_pending = s.IntegerField()
