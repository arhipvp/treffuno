import secrets
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Count, Max
from django.utils import timezone

from accounts.http import DomainError

from .models import Consent, Delivery, Erasure, Flow

VERSION = "2026-11-v1"
SCENARIO = "private_event_preparation"
WINDOW = timedelta(hours=24)


def preference(account):
    row = Consent.objects.filter(account=account).first()
    return {
        "available": settings.ANALYTICS_ENABLED
        and account.state == "active"
        and bool(account.email_verified_at),
        "enabled": row is not None,
        "consent_version": VERSION,
        "granted_at": row.granted_at if row else None,
    }


def revoke(account):
    # Call in the transaction that locks the account and records revocation / deletion.
    row = Consent.objects.select_for_update().filter(account=account).first()
    if row:
        Erasure.objects.get_or_create(subject_id=row.subject_id, defaults={"account": account})
        row.delete()


def set_consent(account, enabled, consent_version):
    if enabled:
        if not settings.ANALYTICS_ENABLED or consent_version != VERSION:
            raise DomainError("MEASUREMENT_UNAVAILABLE", 409)
        if Erasure.objects.filter(account=account, completed_at=None).exists():
            raise DomainError("MEASUREMENT_ERASURE_PENDING", 409)
        Consent.objects.get_or_create(
            account=account, defaults={"subject_id": secrets.token_hex(32), "version": VERSION}
        )
    else:
        revoke(account)
    return preference(account)


def opted_in(account):
    if not settings.ANALYTICS_ENABLED or account.state != "active":
        return None
    return Consent.objects.filter(account=account, version=VERSION).first()


def enqueue(flow, phase):
    synthetic = settings.ANALYTICS_SYNTHETIC
    if phase != "scenario_open":
        synthetic = flow.delivery_set.get(phase="scenario_open").synthetic
    return Delivery.objects.get_or_create(flow=flow, phase=phase, defaults={"synthetic": synthetic})[0]


def open_flow(consent, locale, page):
    flow = Flow.objects.create(consent=consent, locale=locale, page=page)
    delivery = enqueue(flow, "scenario_open")
    return {"flow_id": flow.pk, "open_operation_id": delivery.pk}


def flow_for(consent, flow_id):
    return Flow.objects.filter(pk=flow_id, consent=consent, opened_at__gte=timezone.now() - WINDOW)


def start(account, flow_id, operation_id, event_id):
    if not flow_id or not settings.ANALYTICS_ENABLED:
        return
    try:
        with transaction.atomic():
            consent = opted_in(account)
            if not consent:
                return
            flow = flow_for(consent, flow_id).filter(operation_id=None).first()
            if flow:
                flow.operation_id = operation_id
                flow.event_id = event_id
                flow.save(update_fields=["operation_id", "event_id"])
                enqueue(flow, "action_start")
    except DatabaseError:
        # Measurements must not prevent a valid event from being created.
        return


def acknowledge(consent, flow_id, operation_id):
    from events.models import Event

    flow = flow_for(consent, flow_id).filter(operation_id=operation_id).first()
    if (
        not flow
        or not Event.objects.filter(pk=flow.event_id, owner=consent.account)
        .exclude(lifecycle="deleting")
        .exists()
    ):
        raise DomainError("MEASUREMENT_OPERATION_UNAVAILABLE", 404)
    enqueue(flow, "result_success")
    return {"ok": True}


def summary():
    rows = Delivery.objects.values("state").annotate(total=Count("pk"))
    latest = Delivery.objects.aggregate(latest=Max("delivered_at"))["latest"]
    return {
        "status": "unknown" if not latest else "stale" if latest < timezone.now() - WINDOW else "ok",
        "last_success_at": latest,
        "pending": next((row["total"] for row in rows if row["state"] == "pending"), 0),
        "delivered": next((row["total"] for row in rows if row["state"] == "delivered"), 0),
        "expired": next((row["total"] for row in rows if row["state"] == "expired"), 0),
        "failed": next((row["total"] for row in rows if row["state"] == "failed"), 0),
        "erasures_pending": Erasure.objects.filter(completed_at=None).count(),
    }


def restore_revocations(subjects):
    for subject in subjects:
        row = Consent.objects.select_related("account").filter(subject_id=subject).first()
        Erasure.objects.get_or_create(subject_id=subject, defaults={"account": row.account if row else None})
        if row:
            row.delete()
