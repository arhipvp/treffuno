import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta

import redis
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.contrib.sessions.models import Session as DjangoSession
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail
from rest_framework.response import Response

from .crypto import blind, decrypt, encrypt, token_digest
from .http import DomainError
from .models import Account, AccountAudit, AuthToken, EmailDelivery, LoginSession, RequestReplay

RESERVED_NAMES = {"admin", "staff", "support", "treffuno", "api", "auth", "account", "root", "system"}


def end_session(request):
    from django.contrib.auth import logout

    from events.models import GuestBrowser

    GuestBrowser.objects.filter(
        digest=token_digest(request.COOKIES.get(settings.GUEST_COOKIE_NAME, ""))
    ).delete()
    request.clear_guest_browser = True
    if request.user.is_authenticated:
        from realtime.events import record_self

        record_self(request.user.pk)
    logout(request)


def connection():
    return redis.Redis.from_url(settings.VALKEY_URL, socket_timeout=2, socket_connect_timeout=2)


def rate_key(scope, identity, seconds):
    key = blind(scope + ":" + identity)
    return f"rate:treffuno:{settings.APP_ENV}:{scope}:{key}:{int(time.time()) // seconds}"


def limit(scope, identity, maximum, seconds):
    key = rate_key(scope, identity, seconds)
    try:
        value = connection().eval(
            "local n=redis.call('INCR',KEYS[1]); "
            "if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end; return n",
            1,
            key,
            seconds,
        )
    except redis.RedisError as exc:
        raise DomainError("DEPENDENCY_UNAVAILABLE", 503) from exc
    if value > maximum:
        raise DomainError("RATE_LIMITED", 429, retry_after=seconds - int(time.time()) % seconds)
    return key


def request_ip(request):
    return request.META.get("HTTP_X_REAL_IP", request.META.get("REMOTE_ADDR", "local"))


def mail_limit(request, email):
    limit("mail-ip", request_ip(request), 100, 3600)
    limit("mail-address-hour", email, 3, 3600)
    limit("mail-address-day", email, 10, 86400)


def check_fail_limit(identity, scope="auth-fail"):
    try:
        n = int(connection().get(rate_key(scope, identity, 900)) or 0)
    except redis.RedisError as exc:
        raise DomainError("DEPENDENCY_UNAVAILABLE", 503) from exc
    if n >= 5:
        raise DomainError("RATE_LIMITED", 429)


def failed_login(identity):
    limit("auth-fail", identity, 100, 900)


def password_valid(password, user):
    try:
        validate_password(password, user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(
            {"password": [ErrorDetail(e.message, code=e.code) for e in exc.error_list]}
        ) from exc


def require_user(request, verified=False):
    if not request.user.is_authenticated:
        raise DomainError("AUTHENTICATION_REQUIRED", 401)
    if verified and not request.user.email_verified_at:
        raise DomainError("EMAIL_VERIFICATION_REQUIRED", 403)
    return request.user


def fresh(request):
    if time.time() - request.session.get("reauthenticated_at", 0) > 300:
        raise DomainError("REAUTHENTICATION_REQUIRED", 403)


def etag(user):
    return f'"account:{user.id}:{user.revision}"'


def require_version(request, user):
    value = request.headers.get("If-Match")
    if not value:
        raise DomainError("PRECONDITION_REQUIRED", 428)
    if value != etag(user):
        raise DomainError("REVISION_CHANGED", 409)


def audit(user, action, reference=None):
    from realtime.events import record_self

    AccountAudit.objects.create(account=user, action=action, reference=reference)
    record_self(user.pk)


def queue_mail(user, purpose, minutes, email=None):
    # Supersede same-purpose links; never retain a cleartext token or rendered email.
    AuthToken.objects.filter(account=user, purpose=purpose, used_at__isnull=True).update(
        used_at=timezone.now()
    )
    token = AuthToken.issue(user, purpose, minutes, email)
    EmailDelivery.objects.create(token=token, locale=user.locale)

    def notify():
        from .tasks import deliver_pending

        try:
            deliver_pending.delay()
        except Exception:
            # The SQL outbox survives broker failure; the scheduler retries.
            pass

    transaction.on_commit(notify)
    return token


def revoke_sessions(user):
    from realtime.events import record_self

    keys = list(
        LoginSession.objects.filter(account=user, revoked_at__isnull=True).values_list(
            "session_key", flat=True
        )
    )
    LoginSession.objects.filter(account=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
    DjangoSession.objects.filter(session_key__in=keys).delete()
    record_self(user.pk)


def get_token(raw, purposes):
    token = (
        AuthToken.objects.select_for_update().filter(digest=token_digest(raw), purpose__in=purposes).first()
    )
    if not token or token.used_at or token.expires_at <= timezone.now():
        raise DomainError("TOKEN_UNAVAILABLE", 410)
    return token


def idempotent(request, operation, handler):
    user = require_user(request, verified=True)
    try:
        key = uuid.UUID(request.headers.get("Idempotency-Key", ""))
    except ValueError as exc:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", 422) from exc
    digest = hmac.new(
        settings.EMAIL_INDEX_KEY.encode(),
        json.dumps(request.data, sort_keys=True, separators=(",", ":")).encode(),
        hashlib.sha256,
    ).hexdigest()
    with transaction.atomic():
        user = Account.objects.select_for_update().get(pk=user.pk)
        if (
            not user.is_active
            or user.state != "active"
            or not hmac.compare_digest(
                request.session.get("_auth_user_hash", ""), user.get_session_auth_hash()
            )
            or not LoginSession.objects.filter(
                account=user,
                session_key=request.session.session_key,
                revoked_at__isnull=True,
                expires_at__gt=timezone.now(),
                last_seen_at__gt=timezone.now() - timedelta(days=14),
            ).exists()
        ):
            raise DomainError("AUTHENTICATION_REQUIRED", 401)
        if not user.email_verified_at:
            raise DomainError("EMAIL_VERIFICATION_REQUIRED", 403)
        replay = RequestReplay.objects.filter(
            account=user, operation=operation, key=key, expires_at__gt=timezone.now()
        ).first()
        if replay:
            if not hmac.compare_digest(replay.request_digest, digest):
                raise DomainError("IDEMPOTENCY_CONFLICT", 409)
            response = Response(json.loads(decrypt(replay.response_ciphertext)), status=replay.status)
            if operation == "updateMe":
                from .serializers import AccountSerializer

                response.data["avatar_id"] = AccountSerializer(user).data["avatar_id"]
            response["X-Operation-Id"] = str(replay.operation_id)
            if isinstance(response.data, dict) and "revision" in response.data:
                response["ETag"] = f'"account:{user.id}:{response.data["revision"]}"'
            return response
        response = handler(user)
        oid = uuid.uuid4()
        RequestReplay.objects.filter(account=user, operation=operation, key=key).delete()
        RequestReplay.objects.create(
            account=user,
            operation=operation,
            key=key,
            request_digest=digest,
            response_ciphertext=encrypt(json.dumps(response.data)),
            status=response.status_code,
            operation_id=oid,
            expires_at=timezone.now() + timedelta(hours=24),
        )
        response["X-Operation-Id"] = str(oid)
        return response
