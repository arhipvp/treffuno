from notifications.models import Notice
from realtime.events import record_self, record_self_many


def export_ready(job):
    Notice.objects.get_or_create(
        recipient_id=job.requester_id,
        event_id=None,
        kind="export_ready",
        subject_id=job.pk,
        subject_revision="ready",
    )
    record_self(job.requester_id)


def deletion_requested(user, row):
    recipients = set()
    for event in user.event_set.exclude(lifecycle="deleting"):
        for member in event.memberships.filter(state="accepted", account__state="active").exclude(
            account=user
        ):
            Notice.objects.get_or_create(
                recipient_id=member.account_id,
                event=event,
                kind="owner_deletion",
                subject_id=event.pk,
                subject_revision=row.requested_at.isoformat(),
            )
            recipients.add(member.account_id)
    record_self_many(recipients)
