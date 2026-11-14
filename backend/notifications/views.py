import uuid

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response

from accounts.crypto import blind, encrypt, normalize_email, token_digest
from accounts.http import DomainError
from accounts.serializers import AckSerializer
from accounts.services import limit, request_ip, require_user
from events import services as events
from events.models import Event, GuestReplay, InvitationToken, Membership
from events.views import CURSOR, ERRORS, IDEM, MATCH, BaseView, CapabilityView, parse
from realtime.events import record_self

from . import calendar, feed, mail, policy
from . import serializers as s
from .models import GuestSubscription, MailToken, Notice, Preferences
from .tasks import sandbox

RECEIPT = OpenApiParameter("X-Guest-Receipt", str, OpenApiParameter.HEADER, required=True)
ACK = {200: AckSerializer, **ERRORS}


def visible(user):
    return mail.eligible_notices(
        user, Notice.objects.filter(recipient=user).order_by("-created_at", "-pk"), "in_app"
    )


def unread(user):
    query = Notice.objects.filter(recipient=user, read_at__isnull=True)
    return sum(1 for _ in mail.eligible_notices(user, query, "in_app"))


def notice_data(notice, path):
    return {
        "id": notice.pk,
        "type": notice.kind,
        "event_id": notice.event_id,
        "resource_id": notice.subject_id,
        "path": path,
        "created_at": notice.created_at,
        "read_at": notice.read_at,
    }


class Notices(BaseView):
    @extend_schema(
        operation_id="listNotifications", parameters=[CURSOR], responses={200: s.NoticePage, **ERRORS}
    )
    def get(self, request):
        user = require_user(request, verified=True)
        cursor = request.query_params.get("cursor")
        marker = None
        if cursor:
            try:
                signed = signing.loads(cursor, salt="notifications", max_age=3600)
                if signed[0] != str(user.pk):
                    raise ValueError
                marker = (signed[1], signed[2])
            except (signing.BadSignature, ValueError, TypeError, IndexError) as error:
                raise DomainError("CURSOR_INVALID", 422) from error
        items, count = [], 0
        for row, path in visible(user):
            key = (row.created_at.isoformat(), str(row.pk))
            if row.read_at is None:
                count += 1
            if (marker is None or key < marker) and len(items) < 31:
                items.append((row, path))
        next_cursor = None
        if len(items) > 30:
            row = items[29][0]
            next_cursor = signing.dumps(
                [str(user.pk), row.created_at.isoformat(), str(row.pk)], salt="notifications"
            )
        return Response(
            {
                "items": [notice_data(*item) for item in items[:30]],
                "next_cursor": next_cursor,
                "unread_count": count,
            }
        )


class MarkRead(CapabilityView):
    @extend_schema(
        operation_id="markNotificationsRead",
        request=s.ReadNotices,
        parameters=[IDEM],
        responses={200: s.ReadResult, **ERRORS},
    )
    def post(self, request):
        def handler(user, event):
            values = parse(s.ReadNotices, request)
            changed = Notice.objects.filter(
                recipient=user, pk__in=values["ids"], read_at__isnull=True
            ).update(read_at=timezone.now())
            if changed:
                record_self(user.pk)
            return Response({"unread_count": unread(user)})

        return events.mutation(
            request,
            "markNotificationsRead",
            handler,
            replay_transform=lambda user, event, body: {"unread_count": unread(user)},
        )


def preference_data(user):
    row = Preferences.objects.filter(account=user).first()
    ids = []
    if row:
        for event in row.muted.exclude(lifecycle="deleting"):
            if Membership.objects.filter(
                event=event,
                account=user,
                state__in=["accepted", "invited", "requested", "waitlisted", "offered"],
            ).exists():
                ids.append(event.pk)
    tag = f'"notification-preferences:{user.pk}:{row.revision if row else 0}"'
    return {"preferences": policy.channels(row), "muted_event_ids": ids, "etag": tag}


class PreferenceView(CapabilityView):
    @extend_schema(operation_id="getNotificationPreferences", responses={200: s.PreferencesDTO, **ERRORS})
    def get(self, request):
        user = require_user(request, verified=True)
        result = preference_data(user)
        return Response(result, headers={"ETag": result["etag"]})

    @extend_schema(
        operation_id="updateNotificationPreferences",
        request=s.PreferencesPatch,
        parameters=[IDEM, MATCH],
        responses={200: s.PreferencesDTO, **ERRORS},
    )
    def patch(self, request):
        def handler(user, event):
            current = preference_data(user)
            if not request.headers.get("If-Match"):
                raise DomainError("PRECONDITION_REQUIRED", 428)
            if request.headers["If-Match"] != current["etag"]:
                raise DomainError("REVISION_CHANGED", 409)
            values = parse(s.PreferencesPatch, request)
            row, _ = Preferences.objects.get_or_create(account=user)
            for value in values.get("preferences", []):
                if value["type_group"] == "calendar" and value["email"]:
                    row.calendar_sync_pending = True
                row.channels[value["type_group"]] = {"in_app": value["in_app"], "email": value["email"]}
            if "event" in values:
                change = values["event"]
                target = (
                    Event.objects.filter(
                        pk=change["event_id"],
                        memberships__account=user,
                        memberships__state__in=["accepted", "invited", "requested", "waitlisted", "offered"],
                    )
                    .exclude(lifecycle="deleting")
                    .first()
                )
                if not target:
                    raise DomainError("NOT_FOUND", 404)
                if change["muted"]:
                    row.muted.add(target)
                else:
                    row.muted.remove(target)
                    row.calendar_sync_pending = True
            row.revision += 1
            row.save()
            record_self(user.pk)
            result = preference_data(user)
            return Response(result, headers={"ETag": result["etag"]})

        return events.mutation(
            request,
            "updateNotificationPreferences",
            handler,
            replay_transform=lambda user, event, body: preference_data(user),
        )


def calendar_response(payload):
    return HttpResponse(
        payload,
        content_type="text/calendar; charset=utf-8; method=PUBLISH",
        headers={
            "Content-Disposition": 'attachment; filename="treffuno.ics"',
            "Cache-Control": "private, no-store",
        },
    )


class CalendarFile(BaseView):
    @extend_schema(operation_id="getCalendarFile", responses={(200, "text/calendar"): str, **ERRORS})
    def get(self, request, event_id):
        user = require_user(request, verified=True)
        event = Event.objects.filter(pk=event_id).exclude(lifecycle="deleting").first()
        if not event:
            raise DomainError("NOT_FOUND", 404)
        member = events.authorize(event, user)
        return calendar_response(calendar.download(event, member, user))


class CalendarRequest(CapabilityView):
    @extend_schema(
        operation_id="requestCalendar",
        parameters=[IDEM],
        request=None,
        responses={202: AckSerializer, **ERRORS},
    )
    def post(self, request, event_id):
        def guard(user, event):
            calendar.assert_participation(event, events.authorize(event, user), user)
            if (
                not sandbox()
                or not event.calendar_enabled
                or not policy.enabled(user.pk, "calendar", "email", event.pk)
                or policy.suppressed(user.email_key, "calendar", event.pk, event.owner_id)
            ):
                raise DomainError("CALENDAR_EMAIL_DISABLED", 409)

        def handler(user, event):
            member = events.authorize(event, user)
            calendar.queue_recipient(event, member, calendar.revision(event)[0])
            return Response({"ok": True}, status=202)

        return events.mutation(request, "requestCalendar", handler, event_id, guard=guard, touch_event=False)


def receipt(request, invitation_id):
    raw = request.headers.get("X-Guest-Receipt", "")
    if len(raw) != 43:
        raise DomainError("INVITE_UNAVAILABLE", 410)
    result = (
        InvitationToken.objects.filter(
            invitation_id=invitation_id,
            purpose="guest_receipt",
            digest=token_digest(raw),
            expires_at__gt=timezone.now(),
            used_at__isnull=True,
            invitation__state="responded",
            invitation__member__account=None,
            invitation__member__state__in=["accepted", "waitlisted", "offered"],
        )
        .exclude(invitation__event__lifecycle="deleting")
        .select_related("invitation__event", "invitation__member")
        .first()
    )
    if not result:
        raise DomainError("INVITE_UNAVAILABLE", 410)
    return result


class GuestCalendar(BaseView):
    @extend_schema(
        operation_id="downloadGuestCalendar",
        auth=[],
        parameters=[RECEIPT],
        responses={(200, "text/calendar"): str, **ERRORS},
    )
    def get(self, request, invitation_id):
        invite = receipt(request, invitation_id).invitation
        return calendar_response(calendar.download(invite.event, invite.member, guest=True))


class Subscribe(CapabilityView):
    @extend_schema(
        operation_id="requestGuestNotifications",
        auth=[],
        parameters=[RECEIPT, IDEM],
        request=s.GuestSubscribe,
        responses={202: AckSerializer, **ERRORS},
    )
    @transaction.atomic
    def post(self, request, invitation_id):
        first = receipt(request, invitation_id)
        event = Event.objects.select_for_update().filter(pk=first.invitation.event_id).first()
        if not event:
            raise DomainError("INVITE_UNAVAILABLE", 410)
        token = receipt(request, invitation_id)
        if not sandbox() or event.lifecycle != "planning":
            raise DomainError("FEATURE_GATED", 409)
        try:
            idem = uuid.UUID(request.headers.get("Idempotency-Key", ""))
        except ValueError as error:
            raise DomainError("IDEMPOTENCY_KEY_REQUIRED", 422) from error
        values = parse(s.GuestSubscribe, request)
        digest = blind("guest-subscribe:" + events.encode(values))
        operation = "guestNotifications:" + str(invitation_id)
        previous = GuestReplay.objects.filter(capability=token.digest, operation=operation, key=idem).first()
        if previous:
            if previous.request_digest != digest:
                raise DomainError("IDEMPOTENCY_CONFLICT", 409)
            return Response({"ok": True}, status=202, headers={"X-Operation-Id": str(previous.operation_id)})
        try:
            address = normalize_email(values["email"])
        except ValidationError as error:
            raise DomainError("VALIDATION_ERROR", 422) from error
        if not address.lower().endswith("@example.invalid"):
            raise DomainError("SYNTHETIC_ADDRESS_REQUIRED", 422)
        limit("guest-opt-in-ip", request_ip(request), 30, 3600)
        limit("guest-opt-in-recipient", blind(address), 3, 3600)
        member = token.invitation.member
        row, _ = GuestSubscription.objects.get_or_create(
            member_id=member.pk, defaults={"event_id": event.pk, "locale": values["locale"]}
        )
        if row.verified_at and row.revoked_at is None:
            raise DomainError("SUBSCRIPTION_EXISTS", 409)
        row.email_key, row.email_ciphertext = blind(address), encrypt(address)
        row.locale = values["locale"]
        row.calendar, row.important_changes = values["calendar"], values["important_changes"]
        row.verified_at = row.revoked_at = None
        row.save()
        MailToken.objects.filter(guest=row, purpose="guest_verify", used_at__isnull=True).update(
            used_at=timezone.now()
        )
        delivery = feed.enqueue(
            "guest-verify:" + str(uuid.uuid4()),
            "verify",
            guest=row,
            event_id=event.pk,
            email_key=row.email_key,
        )
        mail.issue(delivery, "guest_verify", row.email_key, 24)
        cached = GuestReplay.objects.create(
            capability=token.digest,
            operation=operation,
            key=idem,
            request_digest=digest,
            response_ciphertext=encrypt('{"ok":true}'),
            status=202,
            expires_at=token.expires_at,
        )
        return Response({"ok": True}, status=202, headers={"X-Operation-Id": str(cached.operation_id)})


def locked_token(raw, purpose):
    key = token_digest(raw)
    first = MailToken.objects.filter(digest=key, purpose=purpose).values("delivery__event_id").first()
    if not first:
        raise DomainError("TOKEN_UNAVAILABLE", 410)
    event = Event.objects.select_for_update().filter(pk=first["delivery__event_id"]).first()
    token = (
        MailToken.objects.select_for_update()
        .filter(digest=key, purpose=purpose, expires_at__gt=timezone.now())
        .first()
    )
    if not token:
        raise DomainError("TOKEN_UNAVAILABLE", 410)
    return token, event


class Verify(CapabilityView):
    @extend_schema(operation_id="verifyGuestNotifications", auth=[], request=s.Token, responses=ACK)
    @transaction.atomic
    def post(self, request):
        limit("guest-verify", request_ip(request), 30, 3600)
        token, event = locked_token(parse(s.Token, request)["token"], "guest_verify")
        guest = token.guest
        if (
            token.used_at
            or not sandbox()
            or not event
            or event.lifecycle != "planning"
            or not guest
            or guest.email_key != token.email_key
            or guest.revoked_at
        ):
            raise DomainError("TOKEN_UNAVAILABLE", 410)
        member = Membership.objects.filter(
            pk=guest.member_id, event=event, account=None, state__in=["accepted", "waitlisted", "offered"]
        ).first()
        if not member:
            raise DomainError("TOKEN_UNAVAILABLE", 410)
        token.used_at = guest.verified_at = timezone.now()
        token.save(update_fields=["used_at"])
        guest.save()
        calendar.queue_recipient(event, member, calendar.revision(event)[0], guest)
        return Response({"ok": True})


class Unsubscribe(CapabilityView):
    @extend_schema(operation_id="unsubscribeNotifications", auth=[], request=s.Unsubscribe, responses=ACK)
    @transaction.atomic
    def post(self, request):
        limit("unsubscribe", request_ip(request), 60, 3600)
        data = parse(s.Unsubscribe, request)
        token, _ = locked_token(data["token"], "unsubscribe")
        if token.used_at:
            return Response({"ok": True})
        row, scope = token.delivery, data["scope"]
        target = row.event_id if scope == "event" else row.organizer_id if scope == "organizer" else None
        if scope in {"event", "organizer"} and not target:
            raise DomainError("VALIDATION_ERROR", 422)
        policy.lock_email(token.email_key)
        policy.apply_suppression(token.email_key, scope, target, "user_optout")
        if token.guest and token.guest.email_key == token.email_key and scope in {"event", "global_optional"}:
            guest = token.guest
            guest.revoked_at = timezone.now()
            guest.email_ciphertext = guest.email_key = ""
            guest.save()
        token.used_at = timezone.now()
        token.save(update_fields=["used_at"])
        return Response({"ok": True})
