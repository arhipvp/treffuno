from django.db import transaction

from .models import RealtimeOutbox, SyncState


def wake():
    def notify():
        try:
            from django.conf import settings

            from accounts.services import connection

            from .tasks import publish_pending

            if connection().set(f"realtime:{settings.APP_ENV}:wake", "1", nx=True, ex=1):
                publish_pending.delay()
        except Exception:
            pass  # SQL remains pending; beat also schedules recovery.

    transaction.on_commit(notify)


def clock(scope, identifier):
    value, _ = SyncState.objects.select_for_update().get_or_create(scope=scope, resource_id=identifier)
    value.revision += 1
    value.save(update_fields=["revision"])
    return value.revision


@transaction.atomic
def record_event(event, action, reference=None):
    kind = action.split(".", 1)[0]
    kind = {"program": "program_item", "bring": "bring_item"}.get(kind, kind)
    if (
        kind not in {"program_item", "task", "poll", "bring_item", "channel", "message", "comment"}
        or not reference
        or reference == event.pk
    ):
        kind, reference = "event", event.pk
    recipients = []
    if kind not in {"channel", "message", "comment"}:
        recipients = [
            str(identifier)
            for identifier in event.memberships.exclude(account_id=None).values_list("account_id", flat=True)
        ]
    RealtimeOutbox.objects.create(
        event_id=event.pk,
        resource_type=kind,
        resource_id=reference,
        revision=clock("event", event.pk),
        recipient_ids=recipients,
    )
    wake()


@transaction.atomic
def record_self(account_id):
    RealtimeOutbox.objects.create(
        resource_type="self",
        resource_id=account_id,
        recipient_ids=[str(account_id)],
        revision=clock("self", account_id),
    )
    wake()


@transaction.atomic
def record_finance(event, resource_type, resource_id, members):
    from events.models import Membership

    recipients = Membership.objects.filter(event=event, pk__in=members).exclude(account_id=None)
    RealtimeOutbox.objects.create(
        event_id=event.pk,
        resource_type=resource_type,
        resource_id=resource_id,
        revision=clock("event", event.pk),
        recipient_ids=[str(identifier) for identifier in recipients.values_list("account_id", flat=True)],
    )
    wake()


@transaction.atomic
def record_self_many(account_ids):
    # Cross-account discovery changes take clocks in one order, so two mutual
    # block operations cannot deadlock while holding their own Account locks.
    for identifier in sorted({str(value) for value in account_ids if value}):
        record_self(identifier)
