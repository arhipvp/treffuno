import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from test_events import PASSWORD, call
from test_events import another as another

from measurement import services, tasks
from measurement.models import Consent, Delivery, Erasure, Flow

pytestmark = pytest.mark.django_db
SCENARIO = services.SCENARIO


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ANALYTICS_ENABLED = True
    settings.ANALYTICS_SYNTHETIC = True
    settings.ANALYTICS_ENDPOINT = "http://isolated.invalid"
    settings.ANALYTICS_INGEST_KEY = "synthetic-test-key"


def consent(client, value):
    return call(
        client, "/me/analytics-consent", {"enabled": value, "consent_version": services.VERSION}, method="put"
    )


def open_flow(client, **kwargs):
    return call(
        client, "/measurement/flows", {"scenario_id": SCENARIO, "locale": "de", "page": "events"}, **kwargs
    )


def create(client, flow_id, **kwargs):
    return call(
        client,
        "/events",
        {"title": "Private synthetic title", "timezone": "Europe/Berlin", "measurement_flow_id": flow_id},
        **kwargs,
    )


def ack(client, flow, operation):
    return call(
        client,
        "/measurement/ack",
        {
            "scenario_id": SCENARIO,
            "phase": "result_success",
            "flow_id": flow,
            "operation_id": operation,
        },
    )


def test_result_requires_opt_in_verified_operation_and_visible_client_ack(logged, user, another, settings):
    assert logged.get("/api/v1/me").json()["analytics_consent"]["enabled"] is False
    assert open_flow(logged).status_code == 409
    assert consent(logged, True).status_code == 200
    key = str(uuid.uuid4())
    opened = open_flow(logged, key=key)
    assert opened.status_code == 201
    flow = opened.json()["flow_id"]
    assert open_flow(logged, key=key).json()["flow_id"] == flow
    settings.ANALYTICS_SYNTHETIC = False
    _, foreign_client = another()
    assert consent(foreign_client, True).status_code == 200
    assert create(foreign_client, flow).status_code == 201
    assert Delivery.objects.count() == 1

    key = str(uuid.uuid4())
    event = create(logged, flow, key=key)
    assert event.status_code == 201
    assert create(logged, flow, key=key)["X-Operation-Id"] == event["X-Operation-Id"]
    assert set(Delivery.objects.values_list("phase", flat=True)) == {"scenario_open", "action_start"}
    assert ack(logged, flow, str(uuid.uuid4())).status_code == 404
    assert ack(foreign_client, flow, event["X-Operation-Id"]).status_code == 404
    assert ack(logged, flow, event["X-Operation-Id"]).status_code == 202
    assert ack(logged, flow, event["X-Operation-Id"]).status_code == 202
    assert Delivery.objects.count() == 3
    assert not Delivery.objects.filter(synthetic=False).exists()
    assert ack(logged, flow, event["X-Operation-Id"]).status_code == 202
    assert "subject_id" not in logged.get("/api/v1/me").json()["analytics_consent"]
    assert logged.get("/api/v1/staff/usage").status_code == 404


def test_retries_use_exact_payload_and_erase_blocks_old_consent(logged, user, monkeypatch):
    assert consent(logged, True).status_code == 200
    first_subject = Consent.objects.get(account=user).subject_id
    open_flow(logged)
    received = []

    def receiver_without_response(kind, data):
        received.append((kind, data))
        return None

    monkeypatch.setattr(tasks, "send", receiver_without_response)
    tasks.maintain()
    row = Delivery.objects.get()
    assert row.state == "pending" and row.attempts == 1
    assert received[0][1]["subject_id"] == first_subject
    assert set(received[0][1]) == {
        "event_id",
        "subject_id",
        "subject_kind",
        "name",
        "occurred_at",
        "scenario",
        "flow_id",
        "page",
        "locale",
        "synthetic",
    }
    assert received[0][1]["synthetic"]

    def responding_receiver(kind, data):
        received.append((kind, data))
        return 202 if kind == "events" else 204

    monkeypatch.setattr(tasks, "send", responding_receiver)
    Delivery.objects.update(next_at=timezone.now())
    tasks.maintain()
    assert received[0] == received[1]
    assert Delivery.objects.get().state == "delivered"

    assert consent(logged, False).status_code == 200
    assert not Consent.objects.filter(account=user).exists()
    assert not Flow.objects.exists()
    assert consent(logged, True).json()["code"] == "MEASUREMENT_ERASURE_PENDING"
    tasks.maintain()
    assert received[-1] == ("erase", {"subject_id": first_subject})
    assert Erasure.objects.get().completed_at
    assert consent(logged, True).status_code == 200
    assert Consent.objects.get(account=user).subject_id != first_subject


def test_expiration_unavailable_measurement_and_account_erasure(logged, user, settings, monkeypatch):
    assert consent(logged, True).status_code == 200
    open_flow(logged)
    Delivery.objects.update(occurred_at=timezone.now() - timedelta(hours=25))
    monkeypatch.setattr(tasks, "send", lambda *_: pytest.fail("expired delivery attempted"))
    tasks.maintain()
    assert Delivery.objects.get().state == "expired"
    settings.ANALYTICS_ENABLED = False
    assert open_flow(logged).status_code == 409
    assert create(logged, str(uuid.uuid4())).status_code == 201
    assert Delivery.objects.count() == 1
    assert call(logged, "/me/deletion", {"scope": "account", "password": PASSWORD}).status_code == 202
    assert Erasure.objects.filter(completed_at=None).exists()
    assert not Consent.objects.exists() and not Delivery.objects.exists()


def test_restore_revocation_drops_restored_consent_and_queue(logged, user):
    assert consent(logged, True).status_code == 200
    open_flow(logged)
    subject = Consent.objects.get(account=user).subject_id
    services.restore_revocations([subject])
    services.restore_revocations([subject])
    assert Erasure.objects.filter(subject_id=subject).count() == 1
    assert not Consent.objects.exists() and not Delivery.objects.exists()
