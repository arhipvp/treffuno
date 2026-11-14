from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response

from accounts.http import DomainError
from accounts.models import Account
from accounts.services import check_fail_limit, failed_login, require_user
from events import services as events
from events.models import Event
from events.views import CURSOR, ERRORS, IDEM, BaseView, CapabilityView, parse

from . import deletion, exporting, serializers, staff, tasks
from .models import ExportJob


def jobs(user):
    return ExportJob.objects.filter(requester=user)


def get_job(user, identifier):
    job = jobs(user).filter(pk=identifier).first()
    if not job:
        raise DomainError("NOT_FOUND", 404)
    return job


def current_user(request):
    user = require_user(request, verified=True)
    if user.state != "active" and (user.state != deletion.PENDING or not deletion.available(user)):
        raise DomainError("ACCESS_DENIED", 403)
    return user


class Exports(CapabilityView):
    @extend_schema(
        operation_id="listExports", parameters=[CURSOR], responses={200: serializers.ExportPage, **ERRORS}
    )
    def get(self, request):
        user = current_user(request)
        return Response(events.page(request, jobs(user), f"exports:{user.pk}", exporting.dto_job))

    @extend_schema(
        operation_id="createExport",
        request=serializers.ExportInput,
        parameters=[IDEM],
        responses={202: serializers.ExportDTO, **ERRORS},
    )
    def post(self, request):
        value = parse(serializers.ExportInput, request)
        event_id = value.get("event_id")

        def guard(user, event):
            current_user(request)
            if event_id:
                exporting.prepare_event(user, event, value["scope"])

        def create(user, event):
            now = timezone.now()
            active = jobs(user).filter(
                state__in=("pending", "running", "ready"), created_at__gt=now - timezone.timedelta(hours=48)
            )
            if active.count() >= 3:
                raise DomainError("EXPORT_LIMIT", 429)
            row = ExportJob.objects.create(requester=user, **value)
            transaction.on_commit(tasks.wake)
            return Response(exporting.dto_job(row), 202)

        return events.mutation(
            request,
            "createExport",
            create,
            event_id,
            permission=None,
            touch_event=False,
            guard=guard,
            replay_transform=lambda user, event, body: exporting.dto_job(get_job(user, body["id"])),
        )


class ExportDetail(BaseView):
    @extend_schema(operation_id="getExport", responses={200: serializers.ExportDTO, **ERRORS})
    def get(self, request, export_id):
        user = current_user(request)
        row = get_job(user, export_id)
        if row.event_id:
            exporting.prepare_event(user, Event.objects.filter(pk=row.event_id).first(), row.scope)
        if row.state == "ready" and row.expires_at > timezone.now():
            exporting.download(row, user)
        return Response(exporting.dto_job(row))


class ExportDownload(BaseView):
    @extend_schema(
        operation_id="downloadExport",
        responses={(200, mime): bytes for mime in exporting.TYPES.values()} | ERRORS,
    )
    @transaction.atomic
    def get(self, request, export_id):
        user = current_user(request)
        row = get_job(user, export_id)
        if row.event_id:
            Event.objects.select_for_update().filter(pk=row.event_id).first()
        exporting.download(row, user)
        response = HttpResponse(content_type=exporting.TYPES[row.format])
        response["X-Accel-Redirect"] = "/_protected-export/" + row.pk.hex
        response["Content-Disposition"] = f'attachment; filename="treffuno-{row.scope}.{row.format}"'
        return response


class Deletion(CapabilityView):
    @extend_schema(operation_id="getDeletion", responses={200: serializers.DeletionDTO, **ERRORS})
    def get(self, request):
        return Response(deletion.status(current_user(request)))

    @extend_schema(
        operation_id="requestDeletion",
        request=serializers.DeletionInput,
        responses={202: serializers.DeletionDTO, **ERRORS},
    )
    @transaction.atomic
    def post(self, request):
        user = current_user(request)
        value = parse(serializers.DeletionInput, request)
        locked = Account.objects.select_for_update().filter(pk=user.pk).first()
        if not locked or locked.state not in ("active", deletion.PENDING):
            raise DomainError("AUTHENTICATION_REQUIRED", 401)
        check_fail_limit(locked.email)
        if not locked.check_password(value["password"]):
            failed_login(locked.email)
            raise DomainError("AUTH_INVALID", 401)
        deletion.request_deletion(locked, request)
        return Response(deletion.status(locked), 202)


class VerifyMfa(CapabilityView):
    @extend_schema(
        operation_id="verifyStaffMfa",
        request=serializers.MfaInput,
        responses={200: serializers.MfaDTO, **ERRORS},
    )
    def post(self, request):
        staff.identity(request)
        value = parse(serializers.MfaInput, request)
        until = staff.verify(request, **value)
        if not until:
            raise DomainError("MFA_INVALID", 403)
        return Response({"expires_at": until})


class StaffStatus(BaseView):
    @extend_schema(operation_id="getAdminStatus", responses={200: serializers.StaffStatus, **ERRORS})
    def get(self, request):
        return Response(staff.status(request))
