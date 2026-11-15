import uuid
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.parsers import JSONParser
from rest_framework.response import Response

from accounts.crypto import token_digest, token_value
from accounts.http import DomainError
from accounts.models import Account
from accounts.serializers import AccountSummarySerializer, AckSerializer, StrictSerializer
from accounts.services import fresh, limit, request_ip, require_user
from accounts.views import ERRORS
from accounts.views import BaseView as AccountBaseView

from . import serializers as s
from . import services as d
from .models import (
    BlockRule,
    Event,
    GuestBrowser,
    Invitation,
    InvitationToken,
    Membership,
    OwnershipOffer,
    PersonalContact,
    ShareLink,
    WaitlistEntry,
)

IDEM = OpenApiParameter("Idempotency-Key", uuid.UUID, OpenApiParameter.HEADER, required=True)
MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)
CURSOR = OpenApiParameter("cursor", str)
CAP = OpenApiParameter("X-Invitation-Token", str, OpenApiParameter.HEADER, required=True)
SHARE = OpenApiParameter("X-Share-Token", str, OpenApiParameter.HEADER, required=True)


class BaseView(AccountBaseView):
    parser_classes = [JSONParser]


class CapabilityView(BaseView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.META.get("HTTP_ORIGIN") != settings.PUBLIC_ORIGIN
        ):
            raise DomainError("CSRF_FAILED", 403)


def parse(serializer, request, event=None):
    value = serializer(data=request.data, context={"event": event})
    value.is_valid(raise_exception=True)
    return value.validated_data


def find_event(request, event_id, permission="event.view", own=False):
    user = require_user(request, verified=True)
    event = Event.objects.select_related("owner").filter(pk=event_id).first()
    if not event:
        raise DomainError("NOT_FOUND", 404)
    d.authorize(event, user, permission, own)
    return user, event


class EventsView(BaseView):
    @extend_schema(operation_id="listEvents", parameters=[CURSOR], responses={200: s.EventList, **ERRORS})
    def get(self, request):
        user = require_user(request, verified=True)
        query = Event.objects.filter(memberships__account=user, memberships__state="accepted").exclude(
            lifecycle="deleting"
        )
        # Per-role event.view is evaluated before serialization, including each page.
        ids = [e.pk for e in query if d.permissions(e, d.member_for(e, user)).get("event.view")]
        return Response(
            d.page(
                request,
                Event.objects.filter(pk__in=ids),
                str(user.pk) + ":events",
                lambda e: d.event_data(e, user),
            )
        )

    @extend_schema(
        operation_id="createEvent",
        request=s.EventCreate,
        parameters=[IDEM],
        responses={201: s.EventDTO, **ERRORS},
    )
    def post(self, request):
        from measurement.services import start

        flow_id = None

        def create(user, event):
            nonlocal flow_id
            value = parse(s.EventCreate, request)
            flow_id = value.pop("measurement_flow_id", None)
            limit("event-create", str(user.pk), 50, 86400)
            event = Event.objects.create(owner=user, **value)
            Membership.objects.create(event=event, account=user, state="accepted", rsvp="yes")
            from discussions.services import initialize

            initialize(event)
            d.audit(event, user, "event.created")
            return d.respond(d.event_data(event, user), event, status=201)

        def replay(user, event, body):
            current = Event.objects.filter(pk=body["id"]).first()
            if not current:
                raise DomainError("NOT_FOUND", 404)
            return d.event_data(current, user)

        return d.mutation(
            request,
            "createEvent",
            create,
            permission=None,
            replay_transform=replay,
            on_success=lambda user, response, oid: start(user, flow_id, oid, response.data["id"]),
        )


class EventView(BaseView):
    @extend_schema(operation_id="getEvent", responses={200: s.EventDTO, **ERRORS})
    def get(self, request, event_id):
        user, event = find_event(request, event_id)
        return d.respond(d.event_data(event, user), event)

    @extend_schema(
        operation_id="updateEvent",
        request=s.EventPatch,
        parameters=[IDEM, MATCH],
        responses={200: s.EventDTO, **ERRORS},
    )
    def patch(self, request, event_id):
        def update(user, event):
            d.editable(event)
            d.match(request, event)
            value = parse(s.EventPatch, request, event)
            info = {"title", "description", "city", "venue", "online_url", "cover_attachment_id"}
            if set(value) & info:
                d.authorize(event, user, "event.info.write")
            if set(value) - info:
                d.authorize(event, user, "event.schedule.write")
            if "cover_attachment_id" in value:
                from materials.services import replace_single

                replace_single(event, user, "event_cover", event.pk, value.pop("cover_attachment_id"))
            for key, val in value.items():
                setattr(event, key, val)
            d.save(event)
            d.audit(event, user, "event.updated")
            return d.respond(d.event_data(event, user), event)

        return d.mutation(
            request,
            "updateEvent",
            update,
            event_id,
            replay_transform=lambda user, event, body: d.event_data(event, user),
        )

    @extend_schema(
        operation_id="deleteEvent",
        request=s.Reason,
        parameters=[IDEM, MATCH],
        responses={200: AckSerializer, **ERRORS},
    )
    def delete(self, request, event_id):
        def delete(user, event):
            parse(s.Reason, request)
            d.match(request, event)
            fresh(request)
            event.lifecycle = "deleting"
            event.deletion_requested_at = timezone.now()
            d.revoke_links(event)
            d.save(event)
            d.audit(event, user, "event.delete_requested")
            return Response({"ok": True})

        return d.mutation(request, "deleteEvent", delete, event_id, "event.delete", closed=True)


class SettingsView(BaseView):
    @extend_schema(operation_id="getEventSettings", responses={200: s.SettingsDTO, **ERRORS})
    def get(self, request, event_id):
        _, event = find_event(request, event_id, "event.settings.write")
        return d.respond(s.SettingsDTO(event).data, event, "settings")

    @extend_schema(
        operation_id="updateEventSettings",
        request=s.SettingsPatch,
        parameters=[IDEM, MATCH],
        responses={200: s.SettingsDTO, **ERRORS},
    )
    def patch(self, request, event_id):
        def update(user, event):
            d.editable(event)
            d.match(request, event, "settings")
            values = parse(s.SettingsPatch, request, event)
            for key, val in values.items():
                if key == "modules":
                    event.modules = {**event.modules, **val}
                else:
                    setattr(event, key, val)
            if not event.allow_companions:
                event.max_companions = 0
            elif (
                "allow_companions" in values and "max_companions" not in values and event.max_companions == 0
            ):
                event.max_companions = 4
            if event.capacity is not None and d.occupied(event) > event.capacity:
                raise DomainError("CAPACITY_BELOW_OCCUPANCY", 409)
            if (
                event.memberships.filter(state__in=["accepted", "offered"])
                .annotate(companions=d.F("accompanying_adults") + d.F("accompanying_children"))
                .filter(companions__gt=event.max_companions)
                .exists()
            ):
                raise DomainError("COMPANIONS_BELOW_OCCUPANCY", 409)
            event.settings_revision += 1
            d.save(event)
            d.maintain_places(event)
            d.audit(event, user, "event.settings_updated")
            return d.respond(s.SettingsDTO(event).data, event, "settings")

        return d.mutation(request, "updateEventSettings", update, event_id, "event.settings.write")


class RolesView(BaseView):
    @extend_schema(operation_id="getRolePolicy", responses={200: s.PolicyDTO, **ERRORS})
    def get(self, request, event_id):
        _, event = find_event(request, event_id)
        return d.respond({**event.policy, "revision": event.policy_revision}, event, "policy")

    @extend_schema(
        operation_id="updateRolePolicy",
        request=s.RolePolicy,
        parameters=[IDEM, MATCH],
        responses={200: s.PolicyDTO, **ERRORS},
    )
    def put(self, request, event_id):
        def update(user, event):
            d.editable(event)
            d.match(request, event, "policy")
            event.policy = parse(s.RolePolicy, request)
            event.policy_revision += 1
            d.save(event)
            d.audit(event, user, "event.roles_updated")
            return d.respond({**event.policy, "revision": event.policy_revision}, event, "policy")

        return d.mutation(request, "updateRolePolicy", update, event_id, "event.roles.write")


def ownership_data(offer):
    return {
        "id": offer.pk,
        "revision": offer.revision,
        "candidate_member_id": offer.candidate_id,
        "state": offer.state,
        "expires_at": offer.expires_at,
    }


class OwnershipView(BaseView):
    @extend_schema(operation_id="getOwnershipOffer", responses={200: s.OwnershipDTO, **ERRORS})
    def get(self, request, event_id):
        user, event = find_event(request, event_id, own=True)
        offer = OwnershipOffer.objects.filter(
            event=event, state="active", expires_at__gt=timezone.now()
        ).first()
        if not offer or (event.owner_id != user.pk and offer.candidate.account_id != user.pk):
            raise DomainError("NOT_FOUND", 404)
        return d.respond(ownership_data(offer), event)


class MembersView(BaseView):
    @extend_schema(operation_id="listMembers", parameters=[CURSOR], responses={200: s.MemberList, **ERRORS})
    def get(self, request, event_id):
        user, event = find_event(request, event_id, "members.view")
        rights = d.permissions(event, d.member_for(event, user))
        query = event.memberships.select_related("account", "event")
        if not rights.get("members.manage"):
            query = query.filter(state="accepted")
        from materials.models import Attachment

        def render(member):
            result = d.member_data(member)
            if member.account_id and member.state == "accepted":
                result["avatar_id"] = (
                    Attachment.objects.filter(
                        binding_kind="account_avatar",
                        parent_id=member.account_id,
                        state="ready",
                    )
                    .values_list("pk", flat=True)
                    .first()
                )
            return result

        return Response(d.page(request, query, f"{user.pk}:{event_id}:members", render))


class ParticipationView(BaseView):
    @extend_schema(operation_id="getMyParticipation", responses={200: s.MemberDTO, **ERRORS})
    def get(self, request, event_id):
        user, event = find_event(request, event_id, own=True)
        member = d.member_for(event, user)
        return d.respond(d.member_data(member), member)


class InvitationsView(BaseView):
    @extend_schema(
        operation_id="listInvitations", parameters=[CURSOR], responses={200: s.InvitationList, **ERRORS}
    )
    def get(self, request, event_id):
        user, event = find_event(request, event_id, "members.invite")
        return Response(
            d.page(
                request,
                Invitation.objects.filter(event=event).select_related("member", "event__owner"),
                f"{user.pk}:{event_id}:invitations",
                d.invitation_data,
            )
        )


class MyInvitationsView(BaseView):
    @extend_schema(
        operation_id="listMyInvitations", parameters=[CURSOR], responses={200: s.InvitationList, **ERRORS}
    )
    def get(self, request):
        user = require_user(request, verified=True)
        grants = d.claim_tokens(request)
        own = Q(member__account=user) | Q(tokens__in=grants, member__account__isnull=True)
        query = (
            Invitation.objects.filter(own)
            .exclude(event__lifecycle="deleting")
            .distinct()
            .select_related("event__owner", "member")
        )
        return Response(
            d.page(
                request,
                query,
                f"{user.pk}:my-invites",
                lambda inv: d.invitation_data(inv, inv.member.account_id is None),
            )
        )


class MyInvitationView(BaseView):
    @extend_schema(operation_id="getMyInvitation", responses={200: s.InvitationDTO, **ERRORS})
    def get(self, request, invitation_id):
        user = require_user(request, verified=True)
        query = Invitation.objects.filter(pk=invitation_id).exclude(event__lifecycle="deleting")
        invite = query.filter(
            Q(member__account=user) | Q(tokens__in=d.claim_tokens(request), member__account__isnull=True)
        ).first()
        if not invite:
            raise DomainError("NOT_FOUND", 404)
        return d.respond(d.invitation_data(invite, invite.member.account_id is None), invite)


def lifecycle_action(op, request, user, event, value):
    d.match(request, event)
    source = event.lifecycle
    transitions = {
        "openPlanning": ({"draft"}, "planning"),
        "completeEvent": ({"planning"}, "completed"),
        "archiveEvent": ({"planning", "completed"}, "archived"),
        "reopenEvent": ({"archived", "cancelled"}, "planning"),
        "cancelEvent": ({"planning", "completed", "archived"}, "cancelled"),
    }
    allowed, target = transitions[op]
    if source not in allowed:
        raise DomainError("EVENT_STATE_CONFLICT", 409)
    if source == "cancelled" and user.pk != event.owner_id:
        raise DomainError("ACCESS_DENIED", 403)
    if op == "cancelEvent":
        if not value["reason"].strip():
            raise DomainError("REASON_REQUIRED", 422)
        event.cancellation_reason = value["reason"]
        d.revoke_links(event)
        for member in event.memberships.filter(state="offered"):
            member.state = "waitlisted"
            d.save(member)
        WaitlistEntry.objects.filter(member__event=event).update(offer_expires_at=None, paused=True)
    event.lifecycle = target
    d.save(event)
    d.maintain_places(event)
    d.audit(event, user, op)
    return d.respond(d.event_data(event, user), event)


def event_action(op, request, user, event, value, kwargs):
    if op in {"openPlanning", "completeEvent", "archiveEvent", "reopenEvent", "cancelEvent"}:
        return lifecycle_action(op, request, user, event, value)
    if op == "setVisibility":
        d.editable(event)
        d.match(request, event)
        if value["visibility"] == "unlisted":
            d.inviting(event)
        if event.visibility != value["visibility"]:
            event.visibility = value["visibility"]
            if event.visibility == "unlisted":
                d.new_link(event)
            else:
                ShareLink.objects.filter(event=event, active=True).update(active=False)
                for member in event.memberships.filter(
                    response_source="shared", state__in=["requested", "waitlisted", "offered"]
                ):
                    member.state = "declined"
                    d.save(member)
                    WaitlistEntry.objects.filter(member=member).delete()
            d.save(event)
        d.audit(event, user, op)
        return d.respond(d.event_data(event, user), event)
    if op in {"createOwnershipOffer", "revokeOwnershipOffer"}:
        d.match(request, event)
        if user.state != "deletion_pending" or event.lifecycle == "deleting":
            d.editable(event)
        if op == "createOwnershipOffer":
            from accounts.services import check_fail_limit, failed_login

            check_fail_limit(user.email)
            if not user.check_password(value["password"]):
                failed_login(user.email)
                raise DomainError("AUTH_INVALID", 401)
            # Password is checked for this action even if another fresh-auth stamp exists.
            candidate = (
                Membership.objects.filter(
                    event=event,
                    pk=value["candidate_member_id"],
                    state="accepted",
                    account__state="active",
                    account__is_active=True,
                    account__email_verified_at__isnull=False,
                )
                .exclude(account=user)
                .first()
            )
            if not candidate:
                raise DomainError("CANDIDATE_UNAVAILABLE", 422)
            OwnershipOffer.objects.filter(event=event, state="active").update(state="revoked")
            offer = OwnershipOffer.objects.create(
                event=event,
                offered_by=user,
                candidate=candidate,
                expires_at=timezone.now() + timedelta(hours=24),
            )
            d.save(event)
            d.audit(event, user, op, offer.pk)
            return d.respond(ownership_data(offer), event, status=201)
        OwnershipOffer.objects.filter(event=event, state="active").update(state="revoked")
        d.save(event)
        d.audit(event, user, op)
        return Response({"ok": True})
    if op == "acceptOwnership":
        d.match(request, event)
        if event.owner.state == "deletion_pending":
            from data_rights.deletion import available

            if not available(event.owner) or event.lifecycle == "deleting":
                raise DomainError("OWNERSHIP_UNAVAILABLE", 410)
        else:
            d.editable(event)
        offer = (
            OwnershipOffer.objects.select_for_update()
            .filter(
                pk=value["offer_id"],
                event=event,
                state="active",
                expires_at__gt=timezone.now(),
                offered_by_id=event.owner_id,
                candidate__account=user,
                candidate__state="accepted",
            )
            .first()
        )
        if not offer:
            raise DomainError("OWNERSHIP_UNAVAILABLE", 410)
        old = d.member_for(event, event.owner)
        old.role = "coorganizer"
        d.save(old)
        event.owner = user
        d.save(event)
        offer.state = "accepted"
        d.save(offer)
        d.audit(event, user, op, offer.pk)
        return d.respond(d.event_data(event, user), event)
    if op in {"updateMemberRole", "removeMember", "approveApplication", "rejectApplication", "offerWaitlist"}:
        from preparation.lifecycle import lock_preparation, participation_lost

        lock_preparation(event, [kwargs["member_id"]])
        member = Membership.objects.select_for_update().filter(event=event, pk=kwargs["member_id"]).first()
        if not member:
            raise DomainError("NOT_FOUND", 404)
        d.match(request, member)
        if member.account_id == event.owner_id or (
            member.role == "coorganizer" and user.pk != event.owner_id
        ):
            raise DomainError("OWNER_ONLY", 403)
        if op == "updateMemberRole":
            d.editable(event)
            if member.state != "accepted" or not member.account_id:
                raise DomainError("MEMBER_UNAVAILABLE", 409)
            member.role = value["role"]
            d.save(member)
        elif op == "removeMember":
            if not value["reason"].strip():
                raise DomainError("REASON_REQUIRED", 422)
            if member.state == "accepted":
                participation_lost(event, member)
            member.state = "removed"
            member.reason = value["reason"]
            d.save(member)
            WaitlistEntry.objects.filter(member=member).delete()
            for inv in member.invitations.filter(state="active"):
                d.revoke_invitation(inv)
        elif op in {"approveApplication", "rejectApplication"}:
            d.inviting(event)
            if member.state != "requested":
                raise DomainError("MEMBER_STATE_CONFLICT", 409)
            if op == "approveApplication":
                d.change_rsvp(
                    event,
                    member,
                    {
                        "response": "yes",
                        "accompanying_adults": member.accompanying_adults,
                        "accompanying_children": member.accompanying_children,
                    },
                )
            else:
                if not value["reason"].strip():
                    raise DomainError("REASON_REQUIRED", 422)
                member.state = "declined"
                member.reason = value["reason"]
                d.save(member)
        else:
            d.inviting(event)
            head = (
                WaitlistEntry.objects.filter(member__event=event, member__state="waitlisted", paused=False)
                .order_by("queued_at", "member_id")
                .first()
            )
            if not head or head.member_id != member.pk:
                raise DomainError("WAITLIST_CHANGED", 409)
            if member.state != "waitlisted" or (
                event.capacity is not None and d.occupied(event) + member.seats > event.capacity
            ):
                raise DomainError("CAPACITY_CHANGED", 409)
            inv = d.make_seat_offer(event, member)
            token = inv.tokens.filter(purpose="guest_offer").first()
            return Response(
                {"invitation": d.invitation_data(inv), "link": d.link_data(token) if token else None}
            )
        d.maintain_places(event)
        d.audit(event, user, op, member.pk)
        return d.respond(d.member_data(member), member)
    if op in {"respondRsvp", "leaveEvent", "acceptSeatOffer", "resumeWaitlist"}:
        member = d.member_for(event, user)
        d.match(request, member)
        if op == "respondRsvp":
            if (
                member.response_source == "shared"
                and member.state != "accepted"
                and (
                    event.visibility != "unlisted"
                    or not ShareLink.objects.filter(event=event, active=True).exists()
                )
            ):
                raise DomainError("INVITE_UNAVAILABLE", 410)
            invitation = (
                member.invitations.filter(state__in=["active", "responded"], expires_at__gt=timezone.now())
                .exclude(purpose="seat_offer")
                .order_by("-created_at")
                .first()
            )
            if (
                not invitation
                and not (member.response_source == "shared" and event.visibility == "unlisted")
                and member.state != "accepted"
            ):
                raise DomainError("INVITE_UNAVAILABLE", 410)
            source = (
                "management"
                if invitation and invitation.purpose == "management"
                else member.response_source or "personal"
            )
            d.change_rsvp(event, member, value, source)
            member.invitations.filter(state="active").exclude(purpose="seat_offer").update(state="responded")
        elif op == "leaveEvent":
            if member.account_id == event.owner_id:
                raise DomainError("OWNER_CANNOT_LEAVE", 409)
            from preparation.lifecycle import lock_preparation, participation_lost

            lock_preparation(event, [member.pk])
            if member.state == "accepted":
                participation_lost(event, member)
            member.state, member.rsvp = "left", "no"
            member.accompanying_adults = member.accompanying_children = 0
            d.save(member)
            WaitlistEntry.objects.filter(member=member).delete()
        elif op == "acceptSeatOffer":
            d.accept_offer(event, member)
        else:
            d.inviting(event)
            entry = WaitlistEntry.objects.filter(
                member=member, paused=True, member__state="waitlisted"
            ).first()
            if not entry:
                raise DomainError("MEMBER_STATE_CONFLICT", 409)
            entry.paused = False
            entry.save()
        d.maintain_places(event)
        d.audit(event, user, op, member.pk)
        return d.respond(d.member_data(member), member)
    if op == "reorderWaitlist":
        d.inviting(event)
        d.match(request, event)
        current = set(
            WaitlistEntry.objects.filter(member__event=event, member__state="waitlisted").values_list(
                "member_id", flat=True
            )
        )
        if len(value["ids"]) != len(set(value["ids"])) or set(value["ids"]) != current:
            raise DomainError("WAITLIST_CHANGED", 409)
        now = timezone.now()
        for i, mid in enumerate(value["ids"]):
            WaitlistEntry.objects.filter(member_id=mid).update(queued_at=now + timedelta(microseconds=i))
        d.save(event)
        d.maintain_places(event)
        d.audit(event, user, op)
        return Response({"ok": True})
    if op == "createInvitation":
        management = value["purpose"] == "management"
        d.inviting(event, management)
        if (management or value["requested_role"] == "coorganizer") and user.pk != event.owner_id:
            raise DomainError("OWNER_ONLY", 403)
        target = None
        if value.get("target_account_id"):
            target = d.visible_accounts(user).filter(pk=value["target_account_id"]).first()
            if (
                not target
                or target.pk == event.owner_id
                or d.blocked(target.pk, user.pk)
                or d.blocked(target.pk, event.owner_id)
            ):
                raise DomainError("INVITATION_UNAVAILABLE", 409)
        else:
            limit("manual-invites", str(user.pk), 50, 86400)
        if target:
            member, _ = Membership.objects.get_or_create(event=event, account=target)
            if member.state == "accepted":
                raise DomainError("ALREADY_PARTICIPATING", 409)
            for inv in member.invitations.filter(state="active"):
                d.revoke_invitation(inv)
            WaitlistEntry.objects.filter(member=member).delete()
        else:
            member = Membership(event=event, guest_label=value.get("guest_label") or "")
        member.state, member.rsvp = "invited", "none"
        member.role = value["requested_role"]
        member.response_source = "management" if management else "personal"
        member.accompanying_adults = member.accompanying_children = 0
        member.save()
        inv = Invitation.objects.create(
            event=event,
            member=member,
            invited_by=user,
            purpose=value["purpose"],
            expires_at=timezone.now() + timedelta(days=14),
        )
        token = InvitationToken.issue(inv, "guest_response", 336) if not target else None
        d.audit(event, user, op, inv.pk)
        return Response(
            {"invitation": d.invitation_data(inv), "link": d.link_data(token) if token else None}, status=201
        )
    if op in {"revokeInvitation", "rotateInvitation"}:
        inv = Invitation.objects.select_for_update().filter(event=event, pk=kwargs["invitation_id"]).first()
        if not inv:
            raise DomainError("NOT_FOUND", 404)
        d.match(request, inv)
        if inv.purpose == "management" and user.pk != event.owner_id:
            raise DomainError("OWNER_ONLY", 403)
        if op == "revokeInvitation":
            d.revoke_invitation(inv)
            if inv.member.state == "offered" and inv.purpose == "seat_offer":
                inv.member.state = "waitlisted"
                d.save(inv.member)
                WaitlistEntry.objects.filter(member=inv.member).update(paused=True, offer_expires_at=None)
            result = Response({"ok": True})
        else:
            d.inviting(event)
            if (
                inv.member.account_id
                or inv.member.state in {"removed", "accepted", "left"}
                or inv.state != "active"
            ):
                raise DomainError("INVITE_UNAVAILABLE", 410)
            inv.tokens.filter(purpose__in=["guest_response", "guest_offer"], used_at__isnull=True).update(
                used_at=timezone.now()
            )
            if inv.purpose == "seat_offer":
                entry = WaitlistEntry.objects.filter(
                    member=inv.member, offer_expires_at__gt=timezone.now()
                ).first()
                if not entry:
                    raise DomainError("OFFER_UNAVAILABLE", 410)
                hours = (entry.offer_expires_at - timezone.now()).total_seconds() / 3600
            else:
                hours = 336
                inv.expires_at = timezone.now() + timedelta(days=14)
            token = InvitationToken.issue(
                inv, "guest_offer" if inv.purpose == "seat_offer" else "guest_response", hours
            )
            d.save(inv)
            result = Response(d.link_data(token))
        d.maintain_places(event)
        d.audit(event, user, op, inv.pk)
        return result
    if op in {"createShareLink", "rotateShareLink"}:
        d.inviting(event)
        if event.visibility != "unlisted":
            raise DomainError("SHARE_DISABLED", 409)
        link = d.new_link(event)
        d.audit(event, user, op, link.pk)
        return Response(d.link_data(link), status=201)
    raise DomainError("NOT_FOUND", 404)


def action_view(operation, serializer, result, permission, method="post", own=False, etag=True):
    def action(self, request, event_id, **kwargs):
        def execute(user, event):
            return event_action(operation, request, user, event, parse(serializer, request, event), kwargs)

        return d.mutation(request, operation, execute, event_id, permission, own)

    action = extend_schema(
        operation_id=operation,
        request=serializer,
        parameters=[IDEM] + ([MATCH] if etag else []),
        responses={200: result, 201: result, **ERRORS},
    )(action)
    return type(operation + "View", (BaseView,), {method: action, "__module__": __name__})


class GuestPreviewView(CapabilityView):
    @extend_schema(
        operation_id="previewGuestInvitation",
        auth=[],
        request=StrictSerializer,
        parameters=[CAP],
        responses={200: s.PreviewDTO, **ERRORS},
    )
    def post(self, request, invitation_id):
        parse(StrictSerializer, request)
        limit("guest-preview", request_ip(request), 100, 60)
        token = (
            InvitationToken.objects.select_related("invitation__event__owner")
            .filter(
                invitation_id=invitation_id,
                digest=token_digest(request.headers.get("X-Invitation-Token", "")),
                purpose__in=["guest_response", "guest_offer"],
                used_at__isnull=True,
                expires_at__gt=timezone.now(),
                invitation__state="active",
                invitation__event__lifecycle="planning",
            )
            .first()
        )
        if not token:
            raise DomainError("INVITE_UNAVAILABLE", 410)
        body = d.preview(token.invitation.event, True)
        if token.purpose == "guest_offer":
            member = token.invitation.member
            body.update(
                is_seat_offer=True,
                offer_expires_at=token.expires_at,
                display_name=member.guest_label,
                accompanying_adults=member.accompanying_adults,
                accompanying_children=member.accompanying_children,
            )
        return d.set_browser(Response(body), d.browser_raw(request))


class GuestRespondView(CapabilityView):
    @extend_schema(
        operation_id="respondGuestInvitation",
        auth=[],
        request=s.GuestRsvp,
        parameters=[CAP, IDEM],
        responses={200: s.GuestResponseDTO, **ERRORS},
    )
    def post(self, request, invitation_id):
        value = parse(s.GuestRsvp, request)
        limit("guest-response", request_ip(request), 100, 3600)

        def execute(event, token):
            member = Membership.objects.select_for_update().get(pk=token.invitation.member_id)
            if member.account_id:
                raise DomainError("INVITE_UNAVAILABLE", 410)
            if "display_name" in value:
                member.guest_label = value["display_name"]
            if token.purpose == "guest_offer" and value["response"] == "yes":
                d.accept_offer(event, member)
            else:
                d.change_rsvp(event, member, value, "guest")
            token.invitation.state = "responded"
            d.save(token.invitation)
            # Previous claim/receipt from the same invitation is superseded.
            token.invitation.tokens.filter(
                purpose__in=["guest_claim", "guest_receipt"], used_at__isnull=True
            ).update(used_at=timezone.now())
            claim = InvitationToken.issue(token.invitation, "guest_claim", 24)
            receipt = InvitationToken.issue(token.invitation, "guest_receipt", 24)
            d.audit(event, None, "guest.responded", member.pk)
            return Response(
                {
                    "state": member.state,
                    "guest_receipt": token_value(receipt),
                    "claim_grant": token_value(claim),
                    "receipt_expires_at": receipt.expires_at,
                }
            )

        return d.guest_mutation(request, invitation_id, execute)


class GuestClaimView(BaseView):
    @extend_schema(
        operation_id="claimGuestInvitation",
        request=s.GuestClaim,
        parameters=[IDEM],
        responses={200: s.MemberDTO, **ERRORS},
    )
    def post(self, request, invitation_id):
        value = parse(s.GuestClaim, request)
        invite = Invitation.objects.filter(pk=invitation_id).first()
        if not invite:
            raise DomainError("INVITE_UNAVAILABLE", 410)

        def claim(user, event):
            if event.lifecycle != "planning":
                raise DomainError("INVITE_UNAVAILABLE", 410)
            invitation = Invitation.objects.select_for_update().get(pk=invitation_id)
            token_query = InvitationToken.objects.filter(
                invitation=invitation,
                purpose="guest_claim",
                used_at__isnull=True,
                expires_at__gt=timezone.now(),
            )
            if value.get("claim_grant"):
                token = token_query.filter(digest=token_digest(value["claim_grant"])).first()
            else:
                token = token_query.filter(pk__in=d.claim_tokens(request).values("pk")).first()
            if not token or invitation.state != "responded":
                raise DomainError("INVITE_UNAVAILABLE", 410)
            from preparation.lifecycle import lock_preparation, participation_lost

            lock_preparation(
                event,
                list(
                    Membership.objects.filter(event=event)
                    .filter(Q(pk=invitation.member_id) | Q(account=user))
                    .values_list("pk", flat=True)
                ),
            )
            rows = list(
                Membership.objects.select_for_update()
                .filter(event=event)
                .filter(Q(pk=invitation.member_id) | Q(account=user))
                .order_by("id")
            )
            guest = next(m for m in rows if m.pk == invitation.member_id)
            existing = next((m for m in rows if m.account_id == user.pk), None)
            if (
                guest.state == "removed"
                or (existing and existing.state == "removed")
                or (guest.account_id and guest.account_id != user.pk)
            ):
                raise DomainError("INVITE_UNAVAILABLE", 410)
            guest_member_id = guest.pk
            canonical = guest
            if existing and existing.pk != guest.pk:
                canonical = existing
                account_wins = existing.account_id == event.owner_id or (
                    existing.responded_at
                    and guest.responded_at
                    and existing.responded_at > guest.responded_at
                    and existing.response_source != "guest"
                )
                if not account_wins:
                    if existing.state == "accepted" and guest.state != "accepted":
                        participation_lost(event, existing)
                    for key in [
                        "state",
                        "rsvp",
                        "accompanying_adults",
                        "accompanying_children",
                        "responded_at",
                        "response_source",
                    ]:
                        setattr(existing, key, getattr(guest, key))
                    # Guest proof can never grant coorganizer authority.
                    existing.role = "participant"
                    old_entry = WaitlistEntry.objects.filter(member=guest).first()
                    WaitlistEntry.objects.filter(member=existing).delete()
                    if old_entry:
                        WaitlistEntry.objects.create(
                            member=existing,
                            queued_at=old_entry.queued_at,
                            paused=old_entry.paused,
                            offer_expires_at=old_entry.offer_expires_at,
                        )
                Invitation.objects.filter(member=guest).update(member=existing)
                guest.delete()
            else:
                guest.account = user
                guest.role = "participant"
            d.save(canonical)
            token.used_at = timezone.now()
            token.save()
            for browser in GuestBrowser.objects.filter(grants=token):
                browser.grants.remove(token)
            d.maintain_places(event)
            from notifications.calendar import revoke_guest

            revoke_guest(guest_member_id)
            d.audit(event, user, "guest.claimed", canonical.pk)
            return d.respond(d.member_data(canonical), canonical)

        return d.mutation(request, "claimGuestInvitation", claim, invite.event_id, permission=None)


def get_share(request, share_id):
    link = (
        ShareLink.objects.select_related("event__owner")
        .filter(
            pk=share_id,
            active=True,
            digest=token_digest(request.headers.get("X-Share-Token", "")),
            event__visibility="unlisted",
            event__lifecycle="planning",
        )
        .first()
    )
    if not link:
        raise DomainError("INVITE_UNAVAILABLE", 410)
    return link


class SharePreviewView(CapabilityView):
    @extend_schema(
        operation_id="previewShareLink",
        auth=[],
        request=StrictSerializer,
        parameters=[SHARE],
        responses={200: s.PreviewDTO, **ERRORS},
    )
    def post(self, request, share_id):
        parse(StrictSerializer, request)
        limit("share-preview", request_ip(request), 100, 60)
        return Response(d.preview(get_share(request, share_id).event))


class ShareJoinView(CapabilityView):
    @extend_schema(
        operation_id="joinSharedEvent",
        request=s.Rsvp,
        parameters=[SHARE, IDEM],
        responses={200: s.MemberDTO, **ERRORS},
    )
    def post(self, request, share_id):
        require_user(request, verified=True)
        link = get_share(request, share_id)

        def join(user, event):
            get_share(request, share_id)
            value = parse(s.Rsvp, request)
            member, _ = Membership.objects.get_or_create(event=event, account=user)
            if member.state != "accepted" and (
                d.blocked(user.pk, event.owner_id) or d.hidden_between(user.pk, event.owner_id)
            ):
                raise DomainError("INVITE_UNAVAILABLE", 410)
            # An existing personal invitation keeps its direct acceptance semantics.
            personal = member.invitations.filter(
                state__in=["active", "responded"], purpose="participation", expires_at__gt=timezone.now()
            ).exists()
            source = "personal" if personal else "shared"
            d.change_rsvp(event, member, value, source)
            if not personal:
                inv = member.invitations.filter(purpose="shared_join").first()
                if not inv:
                    inv = Invitation(
                        event=event, member=member, invited_by_id=event.owner_id, purpose="shared_join"
                    )
                inv.state = "responded"
                inv.expires_at = timezone.now() + timedelta(days=14)
                inv.save()
            d.audit(event, user, "share.joined", member.pk)
            return d.respond(d.member_data(member), member)

        return d.mutation(request, "joinSharedEvent", join, link.event_id, permission=None)


def contact_data(contact, user):
    target = d.visible_accounts(user).filter(pk=contact.target_id).first()
    return {
        "id": contact.pk,
        "revision": contact.revision,
        "target_account_id": contact.target_id,
        "etag": d.tag(contact),
        "label": contact.label,
        "note": contact.note,
        "profile": AccountSummarySerializer(target).data if target else None,
    }


def contact_replay(user, event, body):
    current = PersonalContact.objects.filter(pk=body["id"], owner=user).first()
    if not current:
        raise DomainError("NOT_FOUND", 404)
    return contact_data(current, user)


class ContactsView(BaseView):
    @extend_schema(operation_id="listContacts", parameters=[CURSOR], responses={200: s.ContactList, **ERRORS})
    def get(self, request):
        user = require_user(request, verified=True)
        return Response(
            d.page(
                request,
                PersonalContact.objects.filter(owner=user),
                f"{user.pk}:contacts",
                lambda c: contact_data(c, user),
            )
        )

    @extend_schema(
        operation_id="createContact",
        request=s.ContactCreate,
        parameters=[IDEM],
        responses={201: s.ContactDTO, **ERRORS},
    )
    def post(self, request):
        def create(user, event):
            value = parse(s.ContactCreate, request)
            target = (
                d.visible_accounts(user).filter(pk=value["target_account_id"]).exclude(pk=user.pk).first()
            )
            if not target:
                raise DomainError("CONTACT_UNAVAILABLE", 404)
            if PersonalContact.objects.filter(owner=user, target=target).exists():
                raise DomainError("CONTACT_EXISTS", 409)
            contact = PersonalContact.objects.create(
                owner=user, target=target, label=value["label"], note=value["note"]
            )
            return d.respond(contact_data(contact, user), contact, status=201)

        return d.mutation(request, "createContact", create, permission=None, replay_transform=contact_replay)


class ContactView(BaseView):
    @extend_schema(
        operation_id="updateContact",
        request=s.ContactPatch,
        parameters=[IDEM, MATCH],
        responses={200: s.ContactDTO, **ERRORS},
    )
    def patch(self, request, contact_id):
        return self.change(request, contact_id, False)

    @extend_schema(
        operation_id="deleteContact",
        request=StrictSerializer,
        parameters=[IDEM, MATCH],
        responses={200: AckSerializer, **ERRORS},
    )
    def delete(self, request, contact_id):
        return self.change(request, contact_id, True)

    def change(self, request, contact_id, delete):
        def action(user, event):
            contact = PersonalContact.objects.select_for_update().filter(owner=user, pk=contact_id).first()
            if not contact:
                raise DomainError("NOT_FOUND", 404)
            d.match(request, contact)
            if delete:
                parse(StrictSerializer, request)
                contact.delete()
                return Response({"ok": True})
            value = parse(s.ContactPatch, request)
            if not value:
                raise DomainError("VALIDATION_ERROR", 422)
            for key, val in value.items():
                setattr(contact, key, val)
            d.save(contact)
            return d.respond(contact_data(contact, user), contact)

        return d.mutation(
            request,
            "deleteContact" if delete else "updateContact",
            action,
            permission=None,
            replay_transform=None if delete else contact_replay,
        )


class SuggestionsView(BaseView):
    @extend_schema(
        operation_id="listContactSuggestions",
        parameters=[CURSOR],
        responses={200: s.SuggestionList, **ERRORS},
    )
    def get(self, request):
        user = require_user(request, verified=True)
        common = Event.objects.filter(
            memberships__account=user, memberships__state="accepted", lifecycle__in=["completed", "archived"]
        )
        # Recompute from current access, never cache/copy a private address book.
        ids = [
            e.pk
            for e in common
            if d.permissions(e, d.member_for(e, user)).get("members.view")
            and d.permissions(e, d.member_for(e, user)).get("event.view")
        ]
        known = Membership.objects.filter(event_id__in=ids, state="accepted", account__isnull=False).values(
            "account_id"
        )
        accessible = [
            e.pk
            for e in Event.objects.filter(memberships__account=user, memberships__state="accepted").exclude(
                lifecycle="deleting"
            )
            if d.permissions(e, d.member_for(e, user)).get("members.view")
            and d.permissions(e, d.member_for(e, user)).get("event.view")
        ]
        prior = Invitation.objects.filter(
            invited_by=user,
            member__account__isnull=False,
            event_id__in=accessible,
        ).values("member__account_id")
        query = d.visible_accounts(user).filter(Q(pk__in=known) | Q(pk__in=prior)).exclude(pk=user.pk)
        return Response(
            d.page(request, query, f"{user.pk}:suggestions", lambda a: AccountSummarySerializer(a).data)
        )


class BlocksView(BaseView):
    @extend_schema(operation_id="listBlocks", parameters=[CURSOR], responses={200: s.BlockList, **ERRORS})
    def get(self, request):
        user = require_user(request, verified=True)
        return Response(
            d.page(
                request,
                BlockRule.objects.filter(account=user),
                f"{user.pk}:blocks",
                lambda b: s.BlockDTO(b).data,
            )
        )

    @extend_schema(
        operation_id="blockOrganizer",
        request=s.BlockCreate,
        parameters=[IDEM],
        responses={201: s.BlockDTO, **ERRORS},
    )
    def post(self, request):
        def create(user, event):
            value = parse(s.BlockCreate, request)
            organizer = value.get("organizer_id")
            if organizer and (
                organizer == user.pk or not Account.objects.filter(pk=organizer, is_active=True).exists()
            ):
                raise DomainError("NOT_FOUND", 404)
            block, _ = BlockRule.objects.get_or_create(
                account=user, organizer_id=organizer, scope=value["scope"]
            )
            if organizer:
                from realtime.events import record_self_many

                record_self_many([user.pk, organizer])
            return d.respond(s.BlockDTO(block).data, block, status=201)

        def replay(user, event, body):
            current = BlockRule.objects.filter(pk=body["id"], account=user).first()
            if not current:
                raise DomainError("NOT_FOUND", 404)
            return s.BlockDTO(current).data

        return d.mutation(request, "blockOrganizer", create, permission=None, replay_transform=replay)


class BlockView(BaseView):
    @extend_schema(
        operation_id="unblockOrganizer",
        request=StrictSerializer,
        parameters=[IDEM, MATCH],
        responses={200: AckSerializer, **ERRORS},
    )
    def delete(self, request, block_id):
        def delete(user, event):
            parse(StrictSerializer, request)
            block = BlockRule.objects.filter(pk=block_id, account=user).first()
            if not block:
                raise DomainError("NOT_FOUND", 404)
            d.match(request, block)
            if block.organizer_id:
                from realtime.events import record_self_many

                record_self_many([user.pk, block.organizer_id])
            block.delete()
            return Response({"ok": True})

        return d.mutation(request, "unblockOrganizer", delete, permission=None)
