import json
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Delivery, Erasure, Flow
from .services import SCENARIO, WINDOW


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send(kind, payload):
    request = Request(
        settings.ANALYTICS_ENDPOINT + "/internal/v1/treffuno/" + kind + "/",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": "Bearer " + settings.ANALYTICS_INGEST_KEY,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=3) as response:
            return response.status
    except HTTPError as exc:
        exc.close()
        return exc.code
    except (URLError, TimeoutError, OSError):
        return None


def retry(row, now):
    row.attempts += 1
    row.next_at = now + timedelta(seconds=min(3600, 10 * 2 ** min(row.attempts, 9)))


def erase(now):
    with transaction.atomic():
        row = (
            Erasure.objects.select_for_update(skip_locked=True)
            .filter(completed_at=None, next_at__lte=now)
            .order_by("next_at", "pk")
            .first()
        )
        if not row:
            return False
        if send("erase", {"subject_id": row.subject_id}) == 204:
            row.completed_at = now
            row.account_id = None
        else:
            retry(row, now)
        row.save(update_fields=["completed_at", "account", "attempts", "next_at"])
    return True


def payload(row):
    flow = row.flow
    return {
        "event_id": str(row.pk),
        "subject_id": flow.consent.subject_id,
        "subject_kind": "account",
        "name": row.phase,
        "occurred_at": row.occurred_at.isoformat(),
        "scenario": SCENARIO,
        "flow_id": str(flow.pk),
        "page": {
            "scenario_open": flow.page,
            "action_start": "event_create",
            "result_success": "event_overview",
        }[row.phase],
        "locale": flow.locale,
        "synthetic": row.synthetic,
    }


def deliver(now):
    with transaction.atomic():
        row = (
            Delivery.objects.select_for_update(of=("self",), skip_locked=True)
            .select_related("flow__consent__account")
            .filter(state="pending", next_at__lte=now, flow__consent__account__state="active")
            .order_by("next_at", "occurred_at", "pk")
            .first()
        )
        if not row:
            return False
        if row.occurred_at < now - WINDOW:
            row.state = "expired"
        else:
            status = send("events", payload(row))
            if status == 202:
                row.state, row.delivered_at = "delivered", now
            elif status in {400, 422}:
                row.state = "failed"
            else:
                retry(row, now)
        row.save(update_fields=["state", "delivered_at", "attempts", "next_at"])
    return True


@shared_task(queue="measurement", soft_time_limit=38, time_limit=42)
def maintain():
    now = timezone.now()
    if not settings.ANALYTICS_ENDPOINT or not settings.ANALYTICS_INGEST_KEY:
        return
    for _ in range(5):
        if not erase(now):
            break
    if settings.ANALYTICS_ENABLED:
        for _ in range(5):
            if not deliver(now):
                break
    # Operational records are short lived; reports are kept by the receiver.
    Flow.objects.filter(opened_at__lt=now - timedelta(days=30)).delete()
    Erasure.objects.filter(completed_at__lt=now - timedelta(days=35)).delete()
