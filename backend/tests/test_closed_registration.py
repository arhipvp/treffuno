import pytest
from rest_framework.test import APIClient
from test_events import call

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
