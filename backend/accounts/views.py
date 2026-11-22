import re
import secrets
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, login
from django.contrib.sessions.models import Session as DjangoSession
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.middleware.csrf import get_token as csrf_token
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from . import serializers as s
from .crypto import blind, token_digest, token_value
from .http import DomainError
from .models import Account, AuthToken, LoginSession, NicknameReservation
from .services import (
    RESERVED_NAMES,
    audit,
    check_fail_limit,
    etag,
    failed_login,
    fresh,
    get_token,
    idempotent,
    limit,
    mail_limit,
    password_valid,
    queue_mail,
    request_ip,
    require_user,
    require_version,
    revoke_sessions,
)
from .services import (
    end_session as logout,
)

ERRORS = {
    401: s.ErrorSerializer,
    403: s.ErrorSerializer,
    409: s.ErrorSerializer,
    410: s.ErrorSerializer,
    422: s.ErrorSerializer,
    428: s.ErrorSerializer,
    429: s.ErrorSerializer,
    503: s.ErrorSerializer,
}
ETAG = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)
IDEM = OpenApiParameter("Idempotency-Key", uuid.UUID, OpenApiParameter.HEADER, required=True)


def data(serializer, request):
    value = serializer(data=request.data)
    value.is_valid(raise_exception=True)
    return value.validated_data


def ack(status=200):
    return Response({"ok": True, "operation_id": str(uuid.uuid4())}, status=status)


def output(user):
    response = Response(s.AccountSerializer(user).data)
    response["ETag"] = etag(user)
    return response


def locked_token(raw, purposes):
    row = (
        AuthToken.objects.filter(digest=token_digest(raw), purpose__in=purposes).values("account_id").first()
    )
    if not row:
        raise DomainError("TOKEN_UNAVAILABLE", 410)
    user = Account.objects.select_for_update().get(pk=row["account_id"])
    return user, get_token(raw, purposes)


@method_decorator(csrf_protect, name="dispatch")
class BaseView(APIView):
    pass


class CsrfView(BaseView):
    @extend_schema(operation_id="getCsrf", auth=[], responses={200: s.CsrfSerializer})
    def get(self, request):
        return Response({"csrf_token": csrf_token(request)})


class RegisterView(BaseView):
    @extend_schema(
        operation_id="registerAccount",
        auth=[],
        request=s.RegisterSerializer,
        responses={202: s.AckSerializer, **ERRORS},
    )
    def post(self, request):
        value = data(s.RegisterSerializer, request)
        if (
            not settings.REGISTRATION_ENABLED
            and value["email"].casefold() not in settings.CLOSED_REGISTRATION_ADDRESSES
        ):
            raise DomainError("REGISTRATION_UNAVAILABLE", 503)
        mail_limit(request, value["email"])
        draft = Account(nickname=value["nickname"], display_name=value["display_name"])
        draft.set_email(value["email"])
        password_valid(value["password"], draft)
        draft.set_password(value["password"])
        proof = secrets.token_urlsafe(32)
        try:
            with transaction.atomic():
                name = value["nickname"]
                if (
                    name in RESERVED_NAMES
                    or Account.objects.filter(nickname=name).exists()
                    or NicknameReservation.objects.filter(
                        nickname=name, expires_at__gt=timezone.now()
                    ).exists()
                ):
                    raise DomainError(
                        "NICKNAME_UNAVAILABLE", 422, [{"field": "nickname", "code": "unavailable"}]
                    )
                if not Account.objects.filter(email_key=draft.email_key).exists():
                    user = draft
                    user.locale = value["locale"]
                    user.adult_confirmed_at = timezone.now()
                    user.save()
                    queue_mail(user, "verify", 1440)
                    proof = token_value(AuthToken.issue(user, "signup_proof", 1440))
                    audit(user, "account.register")
        except IntegrityError:
            if not Account.objects.filter(email_key=draft.email_key).exists():
                raise DomainError("NICKNAME_UNAVAILABLE", 422) from None
        response = ack(202)
        response.set_cookie(
            settings.SIGNUP_COOKIE_NAME,
            proof,
            max_age=86400,
            httponly=True,
            secure=not settings.LOCAL,
            samesite="Lax",
            path="/api/v1/auth/verify-email",
        )
        return response


class VerifyView(BaseView):
    @extend_schema(
        operation_id="verifyEmail",
        auth=[],
        request=s.VerifySerializer,
        responses={200: s.AckSerializer, **ERRORS},
    )
    def post(self, request):
        value = data(s.VerifySerializer, request)
        limit("verify-ip", request_ip(request), 30, 900)
        with transaction.atomic():
            user, token = locked_token(value["token"], ["verify", "change"])
            proof = AuthToken.objects.filter(
                account=user,
                purpose="signup_proof",
                digest=token_digest(request.COOKIES.get(settings.SIGNUP_COOKIE_NAME, "")),
                used_at__isnull=True,
                expires_at__gt=timezone.now(),
            ).first()
            authenticated = request.user.is_authenticated and request.user.pk == user.pk
            has_password = bool(value.get("password")) and user.check_password(value["password"])
            if not (authenticated or has_password or (proof and token.purpose == "verify")):
                raise DomainError("VERIFICATION_PROOF_REQUIRED", 403)
            if token.purpose == "change":
                if Account.objects.filter(email_key=token.email_key).exclude(pk=user.pk).exists():
                    raise DomainError("EMAIL_UNAVAILABLE", 409)
                user.email_ciphertext, user.email_key = token.email_ciphertext, token.email_key
                revoke_sessions(user)
                if authenticated:
                    logout(request)
            user.email_verified_at = timezone.now()
            user.revision += 1
            try:
                with transaction.atomic():
                    user.save()
            except IntegrityError as exc:
                raise DomainError("EMAIL_UNAVAILABLE", 409) from exc
            token.used_at = timezone.now()
            token.save(update_fields=["used_at"])
            if proof:
                proof.used_at = timezone.now()
                proof.save(update_fields=["used_at"])
            audit(user, "account.email_verified", token.id)
        response = ack()
        response.delete_cookie(settings.SIGNUP_COOKIE_NAME, path="/api/v1/auth/verify-email", samesite="Lax")
        return response


class ResendView(BaseView):
    @extend_schema(
        operation_id="resendVerification",
        auth=[],
        request=s.EmailSerializer,
        responses={202: s.AckSerializer, **ERRORS},
    )
    def post(self, request):
        value = data(s.EmailSerializer, request)
        mail_limit(request, value["email"])
        with transaction.atomic():
            user = (
                Account.objects.select_for_update()
                .filter(email_key=blind(value["email"]), is_active=True)
                .first()
            )
            if user and not user.email_verified_at:
                queue_mail(user, "verify", 1440)
        return ack(202)


class LoginView(BaseView):
    @extend_schema(
        operation_id="loginAccount",
        auth=[],
        request=s.LoginSerializer,
        responses={200: s.AccountSerializer, **ERRORS},
    )
    def post(self, request):
        value = data(s.LoginSerializer, request)
        limit("login-ip", request_ip(request), 30, 900)
        check_fail_limit(value["email"])
        user = authenticate(request, email=value["email"], password=value["password"])
        if user is None:
            failed_login(value["email"])
            raise DomainError("AUTH_INVALID", 401)
        with transaction.atomic():
            locked = Account.objects.select_for_update().get(pk=user.pk)
            if locked.password != user.password or not locked.is_active:
                raise DomainError("AUTH_INVALID", 401)
            user = locked
            if user.state != "active":
                from data_rights.deletion import PENDING, available

                if user.state != PENDING or not available(user):
                    raise DomainError("AUTH_INVALID", 401)
            old_key = request.session.session_key
            login(request, user, backend="accounts.auth.EmailBackend")
            request.session.cycle_key()
            if old_key:
                LoginSession.objects.filter(session_key=old_key).update(revoked_at=timezone.now())
            request.session["reauthenticated_at"] = time.time()
            request.session.save()
            LoginSession.objects.create(
                account=user,
                session_key=request.session.session_key,
                expires_at=timezone.now() + timedelta(days=30),
            )
            audit(user, "account.login")
        return output(user)


class LogoutView(BaseView):
    @extend_schema(operation_id="logoutAccount", request=s.StrictSerializer, responses={200: s.AckSerializer})
    def post(self, request):
        data(s.StrictSerializer, request)
        if request.user.is_authenticated:
            LoginSession.objects.filter(account=request.user, session_key=request.session.session_key).update(
                revoked_at=timezone.now()
            )
        logout(request)
        return ack()


class ResetRequestView(BaseView):
    @extend_schema(
        operation_id="requestPasswordReset",
        auth=[],
        request=s.EmailSerializer,
        responses={202: s.AckSerializer, **ERRORS},
    )
    def post(self, request):
        value = data(s.EmailSerializer, request)
        mail_limit(request, value["email"])
        with transaction.atomic():
            user = (
                Account.objects.select_for_update()
                .filter(email_key=blind(value["email"]), is_active=True, state="active")
                .first()
            )
            if user:
                queue_mail(user, "reset", 30)
        return ack(202)


class ResetCompleteView(BaseView):
    @extend_schema(
        operation_id="resetPassword",
        auth=[],
        request=s.ResetSerializer,
        responses={200: s.AckSerializer, **ERRORS},
    )
    def post(self, request):
        value = data(s.ResetSerializer, request)
        limit("reset-ip", request_ip(request), 30, 900)
        with transaction.atomic():
            user, token = locked_token(value["token"], ["reset"])
            password_valid(value["password"], user)
            user.set_password(value["password"])
            user.revision += 1
            user.save()
            AuthToken.objects.filter(account=user, used_at__isnull=True).update(used_at=timezone.now())
            revoke_sessions(user)
            audit(user, "account.password_reset", token.id)
        logout(request)
        return ack()


class MeView(BaseView):
    @extend_schema(operation_id="getMe", responses={200: s.AccountSerializer, **ERRORS})
    def get(self, request):
        return output(require_user(request))

    @extend_schema(
        operation_id="updateMe",
        request=s.ProfilePatchSerializer,
        parameters=[ETAG, IDEM],
        responses={200: s.AccountSerializer, **ERRORS},
    )
    def patch(self, request):
        value = data(s.ProfilePatchSerializer, request)

        def update(user):
            require_version(request, user)
            if "avatar_id" in value:
                from materials.services import replace_single

                replace_single(None, user, "account_avatar", user.pk, value["avatar_id"])
            nickname = value.get("nickname", user.nickname)
            if nickname != user.nickname:
                if user.nickname_changed_at and user.nickname_changed_at > timezone.now() - timedelta(
                    days=30
                ):
                    raise DomainError("NICKNAME_CHANGE_LIMIT", 409)
                held = (
                    NicknameReservation.objects.filter(nickname=nickname, expires_at__gt=timezone.now())
                    .exclude(account=user)
                    .exists()
                )
                if (
                    nickname in RESERVED_NAMES
                    or held
                    or Account.objects.filter(nickname=nickname).exclude(pk=user.pk).exists()
                ):
                    raise DomainError(
                        "NICKNAME_UNAVAILABLE", 422, [{"field": "nickname", "code": "unavailable"}]
                    )
                NicknameReservation.objects.update_or_create(
                    nickname=user.nickname,
                    defaults={"account": user, "expires_at": timezone.now() + timedelta(days=90)},
                )
                user.nickname_changed_at = timezone.now()
            for key, val in value.items():
                if key != "avatar_id":
                    setattr(user, key, val)
            user.revision += 1
            try:
                with transaction.atomic():
                    user.save()
            except IntegrityError as exc:
                raise DomainError("NICKNAME_UNAVAILABLE", 422) from exc
            audit(user, "account.profile_updated")
            return output(user)

        return idempotent(request, "updateMe", update)


class EmailChangeView(BaseView):
    @extend_schema(
        operation_id="requestEmailChange",
        request=s.EmailSerializer,
        parameters=[IDEM],
        responses={202: s.AckSerializer, **ERRORS},
    )
    def post(self, request):
        value = data(s.EmailSerializer, request)

        def change(user):
            fresh(request)
            mail_limit(request, value["email"])
            key = blind(value["email"])
            if key != user.email_key and not Account.objects.filter(email_key=key).exists():
                queue_mail(user, "change", 1440, value["email"])
                audit(user, "account.email_change_requested")
            return ack(202)

        return idempotent(request, "requestEmailChange", change)


class SessionsView(BaseView):
    @extend_schema(
        operation_id="listSessions",
        parameters=[OpenApiParameter("cursor", str)],
        responses={200: s.SessionListSerializer, **ERRORS},
    )
    def get(self, request):
        user = require_user(request)
        now = timezone.now()
        query = LoginSession.objects.filter(
            account=user,
            revoked_at__isnull=True,
            expires_at__gt=now,
            last_seen_at__gt=now - timedelta(days=14),
        )
        cursor = request.query_params.get("cursor")
        if cursor:
            try:
                value = signing.loads(cursor, salt="sessions", max_age=3600)
                if value["account"] != str(user.pk):
                    raise ValueError
                query = query.filter(
                    Q(issued_at__lt=value["at"]) | Q(issued_at=value["at"], id__lt=value["id"])
                )
            except (signing.BadSignature, ValueError, KeyError, TypeError) as exc:
                raise DomainError("CURSOR_INVALID", 422) from exc
        rows = list(query.order_by("-issued_at", "-id")[:51])
        next_cursor = None
        if len(rows) > 50:
            rows = rows[:50]
            next_cursor = signing.dumps(
                {"account": str(user.pk), "at": rows[-1].issued_at.isoformat(), "id": str(rows[-1].pk)},
                salt="sessions",
            )
        return Response(
            {
                "items": [
                    {
                        "id": str(row.id),
                        "issued_at": row.issued_at,
                        "last_seen_at": row.last_seen_at,
                        "expires_at": row.expires_at,
                        "is_current": row.session_key == request.session.session_key,
                    }
                    for row in rows
                ],
                "next_cursor": next_cursor,
            }
        )


class RevokeSessionView(BaseView):
    @extend_schema(operation_id="revokeSession", request=None, responses={200: s.AckSerializer, **ERRORS})
    def delete(self, request, session_id):
        user = require_user(request)
        with transaction.atomic():
            Account.objects.select_for_update().get(pk=user.pk)
            row = LoginSession.objects.select_for_update().filter(pk=session_id, account=user).first()
            if not row:
                raise DomainError("NOT_FOUND", 404)
            row.revoked_at = timezone.now()
            row.save(update_fields=["revoked_at"])
            DjangoSession.objects.filter(session_key=row.session_key).delete()
            audit(user, "account.session_revoked", row.id)
            if row.session_key == request.session.session_key:
                logout(request)
        return ack()


class ReauthenticateView(BaseView):
    @extend_schema(
        operation_id="reauthenticate",
        request=s.PasswordSerializer,
        responses={200: s.AckSerializer, **ERRORS},
    )
    def post(self, request):
        user = require_user(request)
        value = data(s.PasswordSerializer, request)
        check_fail_limit(user.email)
        if not user.check_password(value["password"]):
            failed_login(user.email)
            raise DomainError("AUTH_INVALID", 401)
        request.session["reauthenticated_at"] = time.time()
        return ack()


class SearchView(BaseView):
    @extend_schema(
        operation_id="searchAccounts",
        parameters=[OpenApiParameter("nickname", str, required=True)],
        responses={200: s.AccountListSerializer, **ERRORS},
    )
    def get(self, request):
        user = require_user(request, verified=True)
        limit("nickname", str(user.pk), 30, 60)
        nickname = request.query_params.get("nickname", "").casefold()
        if not re.fullmatch(r"[a-z0-9_]{3,30}", nickname):
            raise DomainError("VALIDATION_ERROR", 422, [{"field": "nickname", "code": "invalid"}])
        from events.services import visible_accounts

        rows = visible_accounts(user).filter(
            nickname=nickname,
            discoverable=True,
            email_verified_at__isnull=False,
            is_active=True,
            state="active",
        )
        return Response({"items": s.AccountSummarySerializer(rows, many=True).data, "next_cursor": None})
