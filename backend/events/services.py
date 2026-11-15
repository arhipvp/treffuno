import hmac
import json
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import F, IntegerField, Q, Sum
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.utils.encoders import JSONEncoder

from accounts.crypto import blind, decrypt, encrypt, token_digest, token_value
from accounts.http import DomainError
from accounts.models import Account, LoginSession, RequestReplay
from accounts.services import require_user

from . import serializers as s
from .models import (
    BlockRule,
    Event,
    EventAudit,
    EventOutbox,
    GuestBrowser,
    GuestReplay,
    Invitation,
    InvitationToken,
    Membership,
    OwnershipOffer,
    ShareLink,
    WaitlistEntry,
    policy_default,
)

BROWSER_COOKIE = settings.GUEST_COOKIE_NAME


def encode(value):
    return json.dumps(value, cls=JSONEncoder, sort_keys=True, separators=(",", ":"))


def tag(obj, kind=None):
    kind = kind or obj.__class__.__name__.lower()
    version = getattr(obj, "revision", 1)
    if kind == "settings":
        version = obj.settings_revision
    if kind == "policy":
        version = obj.policy_revision
    return f'"{kind}:{obj.pk}:{version}"'


def match(request, obj, kind=None):
    value = request.headers.get("If-Match")
    if not value:
        raise DomainError("PRECONDITION_REQUIRED", 428)
    if value != tag(obj, kind):
        raise DomainError("REVISION_CHANGED", 409)


def respond(body, obj=None, kind=None, status=200):
    response = Response(body, status=status)
    if obj:
        response["ETag"] = tag(obj, kind)
    return response


def save(obj):
    obj.revision += 1
    obj.save()


def audit(event, actor, action, reference=None):
    from notifications.feed import event_change
    from realtime.events import record_event

    EventAudit.objects.create(event=event, actor=actor, action=action, reference=reference)
    record_event(event, action, reference)
    EventOutbox.objects.create(event=event, kind=action)
    event_change(event, actor, action, reference)

    def notify():
        from .tasks import maintain_events

        try:
            maintain_events.delay()
        except Exception:
            pass

    transaction.on_commit(notify)


def blocked(recipient, sender):
    return (
        BlockRule.objects.filter(account_id=recipient)
        .filter(Q(scope="global_invites") | Q(scope="organizer", organizer_id=sender))
        .exists()
    )


def hidden_between(a, b):
    return (
        BlockRule.objects.filter(scope="organizer")
        .filter(Q(account_id=a, organizer_id=b) | Q(account_id=b, organizer_id=a))
        .exists()
    )


def visible_accounts(user):
    hidden = BlockRule.objects.filter(scope="organizer").filter(Q(account=user) | Q(organizer=user))
    ids = set(hidden.values_list("account_id", flat=True)) | set(
        hidden.values_list("organizer_id", flat=True)
    )
    ids.discard(user.pk)
    return Account.objects.filter(
        is_active=True, state="active", discoverable=True, email_verified_at__isnull=False
    ).exclude(pk__in=ids)


def member_for(event, user):
    return Membership.objects.select_related("account").filter(event=event, account=user).first()


def role(event, member):
    return "owner" if member.account_id == event.owner_id else member.role


def permissions(event, member):
    if not member or member.state != "accepted" or not member.account_id:
        return {}
    if member.account_id == event.owner_id:
        return {
            **policy_default()["coorganizer"],
            **dict.fromkeys(
                ["event.roles.write", "event.visibility", "event.delete", "event.ownership"], True
            ),
        }
    if event.lifecycle == "draft" and member.role != "coorganizer":
        return {}
    return event.policy[member.role]


def authorize(event, user, permission="event.view", own=False, closed=False):
    if event.lifecycle == "deleting" and not closed:
        raise DomainError("NOT_FOUND", 404)
    member = member_for(event, user)
    if own:
        if not member:
            raise DomainError("NOT_FOUND", 404)
        return member
    if (
        not member
        or member.state != "accepted"
        or (event.lifecycle == "draft" and role(event, member) not in {"owner", "coorganizer"})
    ):
        raise DomainError("NOT_FOUND", 404)
    if not permissions(event, member).get(permission):
        raise DomainError("ACCESS_DENIED", 403)
    return member


def active_user(request):
    from data_rights.deletion import PENDING, available, limited_route

    user = require_user(request, verified=True)
    user = Account.objects.select_for_update().filter(pk=user.pk).first()
    if (
        not user
        or not user.is_active
        or not user.email_verified_at
        or not hmac.compare_digest(request.session.get("_auth_user_hash", ""), user.get_session_auth_hash())
        or not LoginSession.objects.filter(
            account=user,
            session_key=request.session.session_key,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
            last_seen_at__gt=timezone.now() - timedelta(days=14),
        ).exists()
    ):
        raise DomainError("AUTHENTICATION_REQUIRED", 401)
    if user.state != "active" and (
        user.state != PENDING or not limited_route(request) or not available(user)
    ):
        raise DomainError("DELETION_PENDING", 403)
    return user


def mutation(
    request,
    operation,
    handler,
    event_id=None,
    permission="event.view",
    own=False,
    closed=False,
    guard=None,
    replay_transform=None,
    touch_event=True,
    on_success=None,
):
    require_user(request, verified=True)
    try:
        key = uuid.UUID(request.headers.get("Idempotency-Key", ""))
    except ValueError as exc:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", 422) from exc
    operation = operation + ":" + blind(request.path)[:32]
    digest = blind("request:" + encode(request.data))
    with transaction.atomic():
        event = Event.objects.select_for_update().filter(pk=event_id).first() if event_id else None
        if event_id and not event:
            raise DomainError("NOT_FOUND", 404)
        user = active_user(request)
        if event:
            if event.owner.state == "deletion_pending" and operation.split(":", 1)[0] not in {
                "createExport",
                "createOwnershipOffer",
                "revokeOwnershipOffer",
                "acceptOwnership",
            }:
                raise DomainError("EVENT_READ_ONLY", 409)
            from discussions.services import accepted

            prior_members = accepted(event) if touch_event else {}
            maintain_places(event)
            from preparation.lifecycle import expire_polls

            expire_polls(event)
            if permission is not None or own:
                authorize(event, user, permission, own, closed)
        if guard:
            guard(user, event)
        previous = RequestReplay.objects.filter(
            account=user, operation=operation, key=key, expires_at__gt=timezone.now()
        ).first()
        if previous:
            if not hmac.compare_digest(previous.request_digest, digest):
                raise DomainError("IDEMPOTENCY_CONFLICT", 409)
            snapshot = json.loads(decrypt(previous.response_ciphertext))
            body = replay_transform(user, event, snapshot["body"]) if replay_transform else snapshot["body"]
            response = respond(body, status=previous.status)
            if snapshot["etag"]:
                response["ETag"] = (
                    body.get("etag", snapshot["etag"]) if isinstance(body, dict) else snapshot["etag"]
                )
            response["X-Operation-Id"] = str(previous.operation_id)
            return response
        prior_revision = event.revision if event else None
        response = handler(user, event)
        if event is None:
            from accounts.services import audit as account_audit

            account_audit(user, operation.split(":", 1)[0])
        if event and touch_event:
            from discussions.services import admission

            admission(event, prior_members)
        if event and touch_event and event.revision == prior_revision:
            save(event)
        oid = uuid.uuid4()
        if on_success:
            on_success(user, response, oid)
        RequestReplay.objects.filter(account=user, operation=operation, key=key).delete()
        RequestReplay.objects.create(
            account=user,
            operation=operation,
            key=key,
            request_digest=digest,
            response_ciphertext=encrypt(encode({"body": response.data, "etag": response.get("ETag", "")})),
            status=response.status_code,
            operation_id=oid,
            expires_at=timezone.now() + timedelta(hours=24),
        )
        response["X-Operation-Id"] = str(oid)
        return response


def page(request, query, scope, render, size=30):
    query = query.order_by("id")
    cursor = request.query_params.get("cursor")
    if cursor:
        try:
            payload = signing.loads(cursor, salt="event-cursor", max_age=3600)
            if payload["scope"] != scope:
                raise ValueError
            query = query.filter(id__gt=uuid.UUID(payload["id"]))
        except (ValueError, KeyError, TypeError, signing.BadSignature) as exc:
            raise DomainError("CURSOR_INVALID", 422) from exc
    rows = list(query[: size + 1])
    next_cursor = None
    if len(rows) > size:
        rows = rows[:size]
        next_cursor = signing.dumps({"scope": scope, "id": str(rows[-1].pk)}, salt="event-cursor")
    return {"items": [render(row) for row in rows], "next_cursor": next_cursor}


def occupied(event, exclude=None):
    now = timezone.now()
    query = event.memberships.filter(
        Q(state="accepted") | Q(state="offered", waitlist__offer_expires_at__gt=now)
    )
    if exclude:
        query = query.exclude(pk=exclude.pk)
    return (
        query.aggregate(
            total=Sum(1 + F("accompanying_adults") + F("accompanying_children"), output_field=IntegerField())
        )["total"]
        or 0
    )


def member_data(member):
    entry = WaitlistEntry.objects.filter(member=member).first()
    identity = member.account if member.account_id and member.account.state == "active" else None
    return {
        "id": member.pk,
        "etag": tag(member),
        "revision": member.revision,
        "account_id": identity.pk if identity else None,
        "display_name": identity.display_name if identity else member.guest_label,
        "role": role(member.event, member),
        "state": member.state,
        "rsvp": member.rsvp,
        "accompanying_adults": member.accompanying_adults,
        "accompanying_children": member.accompanying_children,
        "offer_expires_at": entry.offer_expires_at if entry else None,
        "queued_at": entry.queued_at if entry else None,
        "paused": entry.paused if entry else False,
    }


def event_data(event, user):
    from materials.access import refs

    member = authorize(event, user)
    event.my_membership = member_data(member)
    rights = permissions(event, member)
    event.allowed_actions = [k for k, v in rights.items() if v not in {False, "none"}]
    event.finance_scope = rights.get("finances.view", "none")
    covers = refs("event_cover", event.pk, user)
    event.cover_attachment_id = covers[0]["id"] if covers else None
    event.occupied_seats = occupied(event)
    event.ownership_candidate = OwnershipOffer.objects.filter(
        event=event, candidate=member, state="active", expires_at__gt=timezone.now()
    ).exists()
    return s.EventDTO(event).data


def preview(event, personal=False):
    exact = personal and event.invitation_preview_exact_location
    return {
        "title": event.title,
        "description": event.description,
        "organizer_name": event.owner.display_name if event.owner.state == "active" else "",
        "timezone": event.timezone,
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
        "city": event.city,
        "venue": event.venue if exact else "",
        "online_url": event.online_url if exact else "",
        "allow_companions": event.allow_companions,
        "max_companions": event.max_companions,
        "join_policy": event.join_policy,
    }


def invitation_data(invite, claimable=False):
    return {
        "id": invite.pk,
        "etag": tag(invite),
        "revision": invite.revision,
        "event_id": invite.event_id,
        "membership_id": invite.member_id,
        "target_name": invite.member.account.display_name
        if invite.member.account_id and invite.member.account.state == "active"
        else invite.member.guest_label,
        "can_rotate": invite.member.account_id is None
        and invite.state == "active"
        and invite.member.state not in {"removed", "accepted", "left"},
        "purpose": invite.purpose,
        "state": invite.state,
        "expires_at": invite.expires_at,
        "participation_etag": tag(invite.member),
        "preview": preview(invite.event, True),
        "claimable": claimable,
    }


def editable(event):
    if event.lifecycle not in {"draft", "planning", "completed"}:
        raise DomainError("EVENT_READ_ONLY", 409)


def inviting(event, management=False):
    if event.owner.state == "deletion_pending":
        raise DomainError("EVENT_READ_ONLY", 409)
    if event.lifecycle != "planning" and not (management and event.lifecycle == "draft"):
        raise DomainError("EVENT_READ_ONLY", 409)


def revoke_invitation(invite):
    invite.state = "revoked"
    save(invite)
    invite.tokens.filter(used_at__isnull=True).update(used_at=timezone.now())


def revoke_links(event):
    ShareLink.objects.filter(event=event, active=True).update(active=False)
    for inv in Invitation.objects.filter(event=event, state="active"):
        revoke_invitation(inv)
    OwnershipOffer.objects.filter(event=event, state="active").update(state="revoked")


def new_link(event):
    ShareLink.objects.filter(event=event, active=True).update(active=False)
    link = ShareLink(event=event)
    link.digest = token_digest(token_value(link))
    link.save()
    return link


def link_data(link):
    return {
        "id": getattr(link, "invitation_id", link.pk),
        "revision": getattr(link, "revision", 1),
        "token": token_value(link),
        "expires_at": getattr(link, "expires_at", None),
    }


def make_seat_offer(event, member):
    entry, _ = WaitlistEntry.objects.get_or_create(member=member)
    entry.offer_expires_at = timezone.now() + timedelta(hours=24)
    entry.paused = False
    entry.save()
    member.state = "offered"
    save(member)
    for previous in Invitation.objects.filter(member=member, purpose="seat_offer", state="active"):
        revoke_invitation(previous)
    inv = Invitation.objects.create(
        event=event,
        member=member,
        invited_by_id=event.owner_id,
        purpose="seat_offer",
        expires_at=entry.offer_expires_at,
    )
    if member.account_id is None:
        InvitationToken.issue(inv, "guest_offer", 24)
    save(event)
    audit(event, None, "seat.offered", member.pk)
    return inv


def maintain_places(event):
    now = timezone.now()
    OwnershipOffer.objects.filter(event=event, state="active", expires_at__lte=now).update(state="expired")
    expired = Membership.objects.filter(
        event=event, state="offered", waitlist__offer_expires_at__lte=now
    ).order_by("id")
    for member in expired:
        member.state = "waitlisted"
        save(member)
        WaitlistEntry.objects.filter(member=member).update(paused=True, offer_expires_at=None)
        for inv in Invitation.objects.filter(member=member, purpose="seat_offer", state="active"):
            inv.state = "expired"
            save(inv)
        audit(event, None, "seat.expired", member.pk)
        save(event)
    if event.lifecycle != "planning" or not event.waitlist_enabled or event.owner.state == "deletion_pending":
        return
    for entry in (
        WaitlistEntry.objects.filter(member__event=event, member__state="waitlisted", paused=False)
        .select_related("member")
        .order_by("queued_at", "member_id")
    ):
        if event.capacity is not None and occupied(event) + entry.member.seats > event.capacity:
            break
        make_seat_offer(event, entry.member)


def change_rsvp(event, member, value, source="personal"):
    from preparation.lifecycle import lock_preparation, participation_lost

    lock_preparation(event, [member.pk])
    management = source == "management"
    inviting(event, management)
    if member.state == "removed":
        raise DomainError("INVITE_UNAVAILABLE", 410)
    adults, children = value.get("accompanying_adults", 0), value.get("accompanying_children", 0)
    if adults + children > (event.max_companions if event.allow_companions else 0):
        raise DomainError("COMPANIONS_LIMIT", 422)
    if value["response"] == "no":
        if member.account_id == event.owner_id:
            raise DomainError("OWNER_CANNOT_LEAVE", 409)
        if member.state == "accepted":
            participation_lost(event, member)
        member.state, member.rsvp = "declined", "no"
        member.accompanying_adults = member.accompanying_children = 0
        WaitlistEntry.objects.filter(member=member).delete()
    else:
        if member.state == "offered":
            raise DomainError("USE_SEAT_OFFER", 409)
        seats = 1 + adults + children
        fits = event.capacity is None or occupied(event, member) + seats <= event.capacity
        queued = (
            WaitlistEntry.objects.filter(member__event=event, member__state="waitlisted", paused=False)
            .exclude(member=member)
            .exists()
        )
        if member.state == "accepted" and not fits:
            raise DomainError("CAPACITY_CHANGED", 409)
        if (
            source == "shared"
            and event.join_policy == "request"
            and member.state not in {"accepted", "waitlisted"}
        ):
            member.state = "requested"
        elif member.state == "accepted" or (fits and not queued):
            member.state = "accepted"
            WaitlistEntry.objects.filter(member=member).delete()
        else:
            if not event.waitlist_enabled and member.state != "waitlisted":
                raise DomainError("CAPACITY_CHANGED", 409)
            member.state = "waitlisted"
            WaitlistEntry.objects.get_or_create(member=member)
        member.rsvp = "yes"
        member.accompanying_adults, member.accompanying_children = adults, children
    member.responded_at = timezone.now()
    member.response_source = source
    save(member)
    maintain_places(event)
    member.refresh_from_db()


def accept_offer(event, member):
    inviting(event)
    entry = WaitlistEntry.objects.filter(member=member).first()
    if (
        member.state != "offered"
        or not entry
        or not entry.offer_expires_at
        or entry.offer_expires_at <= timezone.now()
    ):
        raise DomainError("OFFER_UNAVAILABLE", 410)
    member.state = "accepted"
    member.responded_at = timezone.now()
    save(member)
    entry.delete()
    Invitation.objects.filter(member=member, purpose="seat_offer", state="active").update(state="responded")


def browser_raw(request):
    raw = request.COOKIES.get(BROWSER_COOKIE, "")
    return raw if len(raw) == 43 and raw.isascii() else secrets.token_urlsafe(32)


def set_browser(response, raw):
    response.set_cookie(
        BROWSER_COOKIE,
        raw,
        max_age=86400,
        httponly=True,
        secure=not settings.LOCAL,
        samesite="Lax",
        path="/api/v1/",
    )
    return response


def grant_browser(request, response, raw_grant):
    raw = browser_raw(request)
    token = InvitationToken.objects.filter(
        digest=token_digest(raw_grant),
        purpose="guest_claim",
        used_at__isnull=True,
        expires_at__gt=timezone.now(),
    ).first()
    if token:
        browser, _ = GuestBrowser.objects.get_or_create(
            digest=token_digest(raw), defaults={"expires_at": timezone.now() + timedelta(hours=24)}
        )
        browser.expires_at = timezone.now() + timedelta(hours=24)
        browser.save()
        browser.grants.add(token)
    return set_browser(response, raw)


def claim_tokens(request):
    browser = GuestBrowser.objects.filter(
        digest=token_digest(request.COOKIES.get(BROWSER_COOKIE, "")), expires_at__gt=timezone.now()
    ).first()
    return (
        browser.grants.filter(purpose="guest_claim", used_at__isnull=True, expires_at__gt=timezone.now())
        if browser
        else InvitationToken.objects.none()
    )


def guest_mutation(request, invitation_id, handler):
    raw = request.headers.get("X-Invitation-Token", "")
    row = (
        InvitationToken.objects.filter(
            digest=token_digest(raw),
            invitation_id=invitation_id,
            purpose__in=["guest_response", "guest_offer"],
        )
        .values("invitation__event_id")
        .first()
    )
    if not row:
        raise DomainError("INVITE_UNAVAILABLE", 410)
    try:
        key = uuid.UUID(request.headers.get("Idempotency-Key", ""))
    except ValueError as exc:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", 422) from exc
    digest = blind("request:" + encode(request.data))
    operation = "respondGuestInvitation:" + str(invitation_id)
    with transaction.atomic():
        event = Event.objects.select_for_update().filter(pk=row["invitation__event_id"]).first()
        if not event:
            raise DomainError("INVITE_UNAVAILABLE", 410)
        owner = Account.objects.select_for_update().only("state").get(pk=event.owner_id)
        if owner.state == "deletion_pending":
            raise DomainError("EVENT_READ_ONLY", 409)
        maintain_places(event)
        token = (
            InvitationToken.objects.select_for_update()
            .select_related("invitation__member")
            .filter(digest=token_digest(raw))
            .first()
        )
        if (
            not token
            or token.expires_at <= timezone.now()
            or token.invitation.state not in {"active", "responded"}
            or event.lifecycle != "planning"
        ):
            raise DomainError("INVITE_UNAVAILABLE", 410)
        replay = GuestReplay.objects.filter(
            capability=token.digest, operation=operation, key=key, expires_at__gt=timezone.now()
        ).first()
        if replay:
            if not hmac.compare_digest(replay.request_digest, digest):
                raise DomainError("IDEMPOTENCY_CONFLICT", 409)
            response = Response(json.loads(decrypt(replay.response_ciphertext)), status=replay.status)
            response["X-Operation-Id"] = str(replay.operation_id)
            return grant_browser(request, response, response.data["claim_grant"])
        if token.used_at:
            raise DomainError("INVITE_UNAVAILABLE", 410)
        response = handler(event, token)
        save(event)
        token.used_at = timezone.now()
        token.save()
        replay = GuestReplay.objects.create(
            capability=token.digest,
            operation=operation,
            key=key,
            request_digest=digest,
            response_ciphertext=encrypt(encode(response.data)),
            status=response.status_code,
            expires_at=timezone.now() + timedelta(hours=24),
        )
        response["X-Operation-Id"] = str(replay.operation_id)
        return grant_browser(request, response, response.data["claim_grant"])
