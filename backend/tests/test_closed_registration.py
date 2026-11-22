import pytest
from django.core.mail import EmailMessage
from django.core.mail.backends.smtp import EmailBackend as SMTPBackend
from rest_framework.test import APIClient
from test_events import call

from accounts.mail_backend import EmailBackend
from accounts.models import Account

pytestmark = pytest.mark.django_db


def test_closed_registration_allows_only_the_explicit_control_address(settings):
    settings.REGISTRATION_ENABLED = False
    settings.CLOSED_REGISTRATION_ADDRESSES = {"control@example.invalid"}
    body = {
        "email": "blocked@example.invalid",
        "nickname": "closed_control",
        "password": "River!Forest#Purple82",
        "display_name": "Synthetic control",
        "locale": "de",
        "adult_confirmed": True,
    }
    client = APIClient()
    assert call(client, "/auth/register", body).status_code == 503
    assert not Account.objects.filter(nickname=body["nickname"]).exists()
    body["email"] = "control@example.invalid"
    assert call(client, "/auth/register", body).status_code == 202
    assert Account.objects.filter(nickname=body["nickname"]).exists()


def test_closed_smtp_refuses_any_recipient_outside_the_control_list(settings, monkeypatch):
    settings.CLOSED_ACCEPTANCE = True
    settings.CLOSED_REGISTRATION_ADDRESSES = {"control@example.invalid"}
    calls = []
    monkeypatch.setattr(SMTPBackend, "send_messages", lambda self, messages: calls.extend(messages) or 1)
    backend = EmailBackend()
    message = EmailMessage("Control", "Synthetic", to=["control@example.invalid"])
    assert backend.send_messages([message]) == 1
    message.bcc = ["other@example.invalid"]
    with pytest.raises(ValueError, match="^CLOSED_RECIPIENT_NOT_ALLOWED$"):
        backend.send_messages([message])
    assert len(calls) == 1
    settings.CLOSED_ACCEPTANCE = False
    assert backend.send_messages([message]) == 1
