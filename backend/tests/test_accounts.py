import json
import time
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
import redis
from conftest import PASSWORD, headers
from django.conf import settings as django_settings
from django.contrib.sessions.models import Session
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.crypto import blind, token_value
from accounts.models import (
    Account,
    AuthToken,
    EmailDelivery,
    LoginSession,
    NicknameReservation,
    RequestReplay,
)
from accounts.services import connection, queue_mail, rate_key
from accounts.tasks import cleanup_auth, deliver_pending

pytestmark = pytest.mark.django_db


def registration(**changes):
    return {
        "email": "new@example.invalid",
        "password": PASSWORD,
        "nickname": "new_person",
        "display_name": "New Person",
        "locale": "de",
        "adult_confirmed": True,
        **changes,
    }


def test_real_postgres_and_valkey(user):
    from django.db import connection as db

    with db.cursor() as cursor:
        cursor.execute("SELECT version()")
        assert "PostgreSQL 17" in cursor.fetchone()[0]
    assert connection().ping()
    assert user.password.startswith("argon2$argon2id$")
    assert user.email not in user.email_ciphertext
    assert user.email not in user.email_key
    assert blind("PERSON@EXAMPLE.INVALID") == user.email_key


def test_nickname_validation_does_not_reveal_email(client, user):
    for email in [user.email, "unknown@example.invalid"]:
        response = client.post(
            "/api/v1/auth/register", registration(email=email, nickname=user.nickname), format="json"
        )
        assert response.status_code == 422 and response.json()["code"] == "NICKNAME_UNAVAILABLE"


def test_session_pagination_is_own_and_signed(logged, user):
    for i in range(52):
        LoginSession.objects.create(
            account=user, session_key=f"synthetic-{i}", expires_at=timezone.now() + timedelta(days=1)
        )
    first = logged.get("/api/v1/me/sessions").json()
    assert len(first["items"]) == 50 and first["next_cursor"]
    second = logged.get("/api/v1/me/sessions", {"cursor": first["next_cursor"]}).json()
    assert len(second["items"]) == 3 and second["next_cursor"] is None
    assert not ({row["id"] for row in first["items"]} & {row["id"] for row in second["items"]})
    assert logged.get("/api/v1/me/sessions?cursor=forged").status_code == 422


def test_register_duplicate_is_generic_and_does_not_overwrite(client):
    first = client.post("/api/v1/auth/register", registration(), format="json")
    assert first.status_code == 202
    user = Account.objects.get()
    second = client.post(
        "/api/v1/auth/register", registration(nickname="other", password="Other#Forest!981"), format="json"
    )
    assert second.status_code == 202
    assert set(first.json()) == set(second.json()) == {"ok", "operation_id"}
    user.refresh_from_db()
    assert user.nickname == "new_person" and user.check_password(PASSWORD)
    assert EmailDelivery.objects.count() == 1
    assert first.cookies[django_settings.SIGNUP_COOKIE_NAME]["httponly"]


@pytest.mark.parametrize(
    "change",
    [
        {"adult_confirmed": False},
        {"nickname": "UPPER"},
        {"password": "123456789012"},
        {"locale": "ru"},
        {"email": "no-email"},
        {"is_staff": True},
    ],
)
def test_register_validation(client, change):
    assert client.post("/api/v1/auth/register", registration(**change), format="json").status_code == 422
    assert not Account.objects.exists()


def test_csrf_and_origin_on_anonymous_login(settings):
    client = APIClient(enforce_csrf_checks=True)
    body = {"email": "absent@example.invalid", "password": PASSWORD}
    assert client.post("/api/v1/auth/login", body, format="json").status_code == 403
    assert client.get("/api/v1/auth/csrf").status_code == 200
    csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
    assert (
        client.post(
            "/api/v1/auth/login",
            body,
            format="json",
            HTTP_X_CSRFTOKEN=csrf,
            HTTP_ORIGIN="https://evil.invalid",
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            body,
            format="json",
            HTTP_X_CSRFTOKEN=csrf,
            HTTP_ORIGIN=settings.PUBLIC_ORIGIN,
        ).status_code
        == 401
    )


def test_verify_requires_signup_proof_or_password_and_never_get(client):
    assert client.post("/api/v1/auth/register", registration(), format="json").status_code == 202
    user = Account.objects.get()
    raw = token_value(AuthToken.objects.get(purpose="verify"))
    stranger = APIClient()
    assert stranger.get("/api/v1/auth/verify-email", {"token": raw}).status_code == 405
    assert stranger.post("/api/v1/auth/verify-email", {"token": raw}, format="json").status_code == 403
    assert (
        stranger.post(
            "/api/v1/auth/verify-email", {"token": raw, "password": PASSWORD}, format="json"
        ).status_code
        == 200
    )
    user.refresh_from_db()
    assert user.email_verified_at
    assert client.post("/api/v1/auth/verify-email", {"token": raw}, format="json").status_code == 410


def test_signup_cookie_verifies(client):
    client.post("/api/v1/auth/register", registration(), format="json")
    raw = token_value(AuthToken.objects.get(purpose="verify"))
    assert client.post("/api/v1/auth/verify-email", {"token": raw}, format="json").status_code == 200
    assert client.get("/api/v1/me").status_code == 401


@pytest.mark.parametrize("purpose,minutes", [("reset", 30), ("verify", -1)])
def test_expired_or_wrong_purpose_cannot_verify(client, user, purpose, minutes):
    token = AuthToken.issue(user, purpose, minutes)
    assert (
        client.post(
            "/api/v1/auth/verify-email", {"token": token_value(token), "password": PASSWORD}, format="json"
        ).status_code
        == 410
    )


def test_unverified_can_only_manage_auth(client, user):
    user.email_verified_at = None
    user.save()
    assert (
        client.post(
            "/api/v1/auth/login", {"email": user.email, "password": PASSWORD}, format="json"
        ).status_code
        == 200
    )
    assert client.get("/api/v1/me").status_code == 200
    assert (
        client.patch("/api/v1/me", {"display_name": "Updated"}, format="json", **headers(user)).status_code
        == 403
    )
    assert client.get("/api/v1/accounts?nickname=person").status_code == 403


def test_wrong_password_and_unknown_email_same_shape(client, user):
    responses = [
        client.post("/api/v1/auth/login", {"email": email, "password": "Wrong!Forest887"}, format="json")
        for email in [user.email, "absent@example.invalid"]
    ]
    assert all(r.status_code == 401 and r.json()["code"] == "AUTH_INVALID" for r in responses)
    assert all(user.email not in r.content.decode() for r in responses)


def test_profile_revision_and_idempotency(logged, user):
    body = {"display_name": "Updated", "locale": "en", "timezone": "Europe/London"}
    h = headers(user)
    assert (
        logged.patch("/api/v1/me", body, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4())).status_code
        == 428
    )
    result = logged.patch("/api/v1/me", body, format="json", **h)
    assert result.status_code == 200
    repeat = logged.patch("/api/v1/me", body, format="json", **h)
    assert repeat.json() == result.json() and repeat["X-Operation-Id"] == result["X-Operation-Id"]
    assert logged.patch("/api/v1/me", {"display_name": "Different"}, format="json", **h).status_code == 409
    assert logged.patch("/api/v1/me", body, format="json", **headers(user)).status_code == 409
    replay = RequestReplay.objects.get()
    assert "Updated" not in replay.response_ciphertext and user.email not in replay.response_ciphertext


@pytest.mark.parametrize(
    "body", [{"timezone": "Invalid/Zone"}, {"email": "new@example.invalid"}, {"is_staff": True}, {}]
)
def test_profile_rejects_invalid_or_privileged_fields(logged, user, body):
    assert logged.patch("/api/v1/me", body, format="json", **headers(user)).status_code == 422


def test_nickname_change_and_reservation(logged, user):
    assert (
        logged.patch("/api/v1/me", {"nickname": "person_new"}, format="json", **headers(user)).status_code
        == 200
    )
    assert NicknameReservation.objects.get(nickname="person").account == user
    user.refresh_from_db()
    assert (
        logged.patch("/api/v1/me", {"nickname": "person_other"}, format="json", **headers(user)).status_code
        == 409
    )


def test_search_exact_and_private(logged, user):
    response = logged.get("/api/v1/accounts?nickname=person")
    assert response.status_code == 200 and len(response.json()["items"]) == 1
    assert set(response.json()["items"][0]) == {"id", "nickname", "display_name"}
    assert user.email not in response.content.decode()
    assert logged.get("/api/v1/accounts?nickname=per").json()["items"] == []
    user.discoverable = False
    user.save()
    assert logged.get("/api/v1/accounts?nickname=person").json()["items"] == []


def test_logout_and_own_session_revoke(logged, user):
    rows = logged.get("/api/v1/me/sessions").json()["items"]
    assert len(rows) == 1 and rows[0]["is_current"]
    assert "session_key" not in json.dumps(rows)
    assert logged.delete(f"/api/v1/me/sessions/{uuid.uuid4()}").status_code == 404
    assert logged.delete("/api/v1/me/sessions/" + rows[0]["id"]).status_code == 200
    assert logged.get("/api/v1/me").status_code == 401


def test_repeated_login_rotates_and_revokes_previous_session(logged, user):
    previous = logged.cookies[django_settings.SESSION_COOKIE_NAME].value
    response = logged.post("/api/v1/auth/login", {"email": user.email, "password": PASSWORD}, format="json")
    assert response.status_code == 200
    assert logged.cookies[django_settings.SESSION_COOKIE_NAME].value != previous
    assert LoginSession.objects.get(session_key=previous).revoked_at
    assert len(logged.get("/api/v1/me/sessions").json()["items"]) == 1


def test_session_cannot_revoke_another_account(logged, user):
    other = Account.objects.create_user(
        "other@example.invalid", PASSWORD, nickname="other", display_name="Other"
    )
    row = LoginSession.objects.create(
        account=other, session_key="other", expires_at=timezone.now() + timedelta(days=1)
    )
    assert logged.delete(f"/api/v1/me/sessions/{row.pk}").status_code == 404


@pytest.mark.parametrize("field,delta", [("last_seen_at", -15), ("expires_at", -1)])
def test_session_idle_and_absolute_expiry(logged, user, field, delta):
    LoginSession.objects.filter(account=user).update(**{field: timezone.now() + timedelta(days=delta)})
    assert logged.get("/api/v1/me").status_code == 401


def test_email_change_reauth_and_verification(logged, user):
    session = logged.session
    session["reauthenticated_at"] = time.time() - 301
    session.save()
    request = {"email": "changed@example.invalid"}
    assert (
        logged.post(
            "/api/v1/me/email-change", request, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4())
        ).status_code
        == 403
    )
    assert (
        logged.post("/api/v1/auth/reauthenticate", {"password": PASSWORD}, format="json").status_code == 200
    )
    assert (
        logged.post(
            "/api/v1/me/email-change", request, format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4())
        ).status_code
        == 202
    )
    user.refresh_from_db()
    assert user.email == "person@example.invalid"
    raw = token_value(AuthToken.objects.get(purpose="change"))
    assert logged.post("/api/v1/auth/verify-email", {"token": raw}, format="json").status_code == 200
    user.refresh_from_db()
    assert user.email == request["email"]
    assert logged.get("/api/v1/me").status_code == 401


def test_reset_revokes_all_sessions_and_tokens(logged, user):
    other = APIClient()
    other.post("/api/v1/auth/login", {"email": user.email, "password": PASSWORD}, format="json")
    proof = AuthToken.issue(user, "signup_proof", 1440)
    assert logged.post("/api/v1/auth/password-reset", {"email": user.email}, format="json").status_code == 202
    raw = token_value(AuthToken.objects.get(purpose="reset"))
    new_password = "New!Copper#Mountain49"
    assert (
        logged.post(
            "/api/v1/auth/password-reset/complete", {"token": raw, "password": new_password}, format="json"
        ).status_code
        == 200
    )
    assert other.get("/api/v1/me").status_code == 401
    assert not Session.objects.exists()
    proof.refresh_from_db()
    assert proof.used_at
    assert (
        other.post(
            "/api/v1/auth/password-reset/complete", {"token": raw, "password": new_password}, format="json"
        ).status_code
        == 410
    )
    assert (
        other.post(
            "/api/v1/auth/login", {"email": user.email, "password": new_password}, format="json"
        ).status_code
        == 200
    )


def test_public_reset_does_not_disclose_existence(client, user):
    for email in [user.email, "unknown@example.invalid"]:
        response = client.post("/api/v1/auth/password-reset", {"email": email}, format="json")
        assert response.status_code == 202 and set(response.json()) == {"ok", "operation_id"}
        assert email not in response.content.decode()


def test_rate_limit_and_dependency_failure(client, user):
    connection().set(rate_key("auth-fail", user.email, 900), "5", ex=900)
    response = client.post("/api/v1/auth/login", {"email": user.email, "password": PASSWORD}, format="json")
    assert response.status_code == 429 and response["Retry-After"]
    with patch("accounts.services.connection", side_effect=redis.ConnectionError):
        response = client.post(
            "/api/v1/auth/login", {"email": user.email, "password": PASSWORD}, format="json"
        )
    assert response.status_code == 503 and response.json()["code"] == "DEPENDENCY_UNAVAILABLE"


def test_outbox_survives_broker_failure(user, django_capture_on_commit_callbacks):
    with (
        patch(
            "accounts.tasks.deliver_pending.delay", side_effect=RuntimeError("broker unavailable")
        ) as enqueue,
        django_capture_on_commit_callbacks(execute=True),
    ):
        token = queue_mail(user, "verify", 30)
    enqueue.assert_called_once()
    assert EmailDelivery.objects.get(token=token).state == "pending"


def test_mail_delivery_retry_and_expired(user, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    token = queue_mail(user, "verify", 30)
    expired = AuthToken.issue(user, "reset", -1)
    EmailDelivery.objects.create(token=expired)
    assert deliver_pending()["completed"] == 1
    from django.core import mail

    assert token_value(token) in mail.outbox[0].body
    assert "#token=" in mail.outbox[0].body
    assert mail.outbox[0].to == [user.email]
    assert deliver_pending()["completed"] == 0
    assert EmailDelivery.objects.get(token=expired).state == "expired"


def test_mail_failure_retries_same_token(user):
    token = queue_mail(user, "verify", 30)
    raw = token_value(token)
    with patch("accounts.tasks.EmailMultiAlternatives.send", side_effect=RuntimeError):
        deliver_pending()
    delivery = EmailDelivery.objects.get(token=token)
    assert delivery.state == "pending" and delivery.attempts == 1 and delivery.lease_until is None
    token.refresh_from_db()
    assert token_value(token) == raw


def test_cleanup_does_not_delete_live_token(user):
    live = AuthToken.issue(user, "verify", 30)
    old = AuthToken.issue(user, "reset", -1)
    cleanup_auth()
    assert AuthToken.objects.filter(pk=live.pk).exists()
    assert not AuthToken.objects.filter(pk=old.pk).exists()


def test_cleanup_deletes_idle_django_session(logged, user):
    LoginSession.objects.filter(account=user).update(last_seen_at=timezone.now() - timedelta(days=15))
    cleanup_auth()
    assert not Session.objects.exists()
    assert LoginSession.objects.get(account=user).revoked_at


def test_health_and_no_future_api(client):
    assert client.get("/health/live/").status_code == 200
    assert client.get("/health/ready/").status_code == 200
    response = client.get("/api/v1/series")
    assert response.status_code == 404
    assert response["Cache-Control"] == "private, no-store"
