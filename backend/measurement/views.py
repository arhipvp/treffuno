from drf_spectacular.utils import extend_schema
from rest_framework.response import Response

from accounts.http import DomainError
from accounts.services import audit, limit
from data_rights.staff import require_staff
from events.services import mutation
from events.views import ERRORS, IDEM, BaseView, parse

from . import serializers as s
from . import services


def guard(account, event):
    if services.opted_in(account) is None:
        raise DomainError("MEASUREMENT_UNAVAILABLE", 409)


class ConsentView(BaseView):
    @extend_schema(
        operation_id="setAnalyticsConsent",
        request=s.ConsentInput,
        parameters=[IDEM],
        responses={200: s.ConsentStatus, **ERRORS},
    )
    def put(self, request):
        value = parse(s.ConsentInput, request)
        return mutation(
            request,
            "setAnalyticsConsent",
            lambda account, event: Response(services.set_consent(account, **value)),
            replay_transform=lambda account, event, old: services.preference(account),
        )


class FlowView(BaseView):
    @extend_schema(
        operation_id="createMeasurementFlow",
        request=s.FlowInput,
        parameters=[IDEM],
        responses={201: s.FlowOutput, **ERRORS},
    )
    def post(self, request):
        value = parse(s.FlowInput, request)

        def create(account, event):
            limit("measurement-flow", str(account.pk), 100, 3600)
            return Response(
                services.open_flow(services.opted_in(account), value["locale"], value["page"]), status=201
            )

        def replay(account, event, old):
            if not services.flow_for(services.opted_in(account), old["flow_id"]).exists():
                raise DomainError("MEASUREMENT_OPERATION_UNAVAILABLE", 404)
            return old

        return mutation(request, "createMeasurementFlow", create, guard=guard, replay_transform=replay)


class AckView(BaseView):
    @extend_schema(
        operation_id="ackMeasurement",
        request=s.AckInput,
        parameters=[IDEM],
        responses={202: s.AckOutput, **ERRORS},
    )
    def post(self, request):
        value = parse(s.AckInput, request)

        def acknowledge(account, event):
            return services.acknowledge(services.opted_in(account), value["flow_id"], value["operation_id"])

        return mutation(
            request,
            "ackMeasurement",
            lambda account, event: Response(acknowledge(account, event), status=202),
            guard=guard,
            replay_transform=lambda account, event, old: acknowledge(account, event),
        )


class UsageView(BaseView):
    @extend_schema(operation_id="getMeasurementSummary", responses={200: s.Usage, **ERRORS})
    def get(self, request):
        user = require_staff(request)
        audit(user, "staff.usage.viewed")
        return Response(services.summary())
