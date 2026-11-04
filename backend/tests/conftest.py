import uuid

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account
from accounts.services import connection

PASSWORD = "River!Forest#Purple82"


@pytest.fixture(autouse=True)
def isolated_event_outbox(monkeypatch):
    # Domain tests use SQL assertions; actual queue delivery is checked by smoke_events/E2E.
    monkeypatch.setattr("events.tasks.maintain_events.delay", lambda: None)
    monkeypatch.setattr("realtime.tasks.publish_pending.delay", lambda: None)


@pytest.fixture(autouse=True)
def isolated_limits(settings):
    settings.APP_ENV = "test"
    client = connection()
    keys = list(client.scan_iter("rate:treffuno:test:*"))
    if keys:
        client.delete(*keys)
    keys = list(client.scan_iter("ws:treffuno:test:*"))
    if keys:
        client.delete(*keys)
    yield


@pytest.fixture
def client():
    return APIClient()


@pytest.fixture
def user(db):
    return Account.objects.create_user(
        "person@example.invalid",
        PASSWORD,
        nickname="person",
        display_name="Person",
        email_verified_at=timezone.now(),
    )


@pytest.fixture
def logged(client, user):
    response = client.post("/api/v1/auth/login", {"email": user.email, "password": PASSWORD}, format="json")
    assert response.status_code == 200
    return client


def headers(user):
    return {
        "HTTP_IF_MATCH": f'"account:{user.pk}:{user.revision}"',
        "HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4()),
    }
