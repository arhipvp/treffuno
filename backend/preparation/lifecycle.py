from django.db import transaction
from django.utils import timezone

from events import services as d

from .models import BringClaim, BringItem, Poll, PollBallot, Task, TaskAssignment


def snapshot(poll):
    return {
        "ballots": [
            {"member_id": str(ballot.member_id), "option_ids": [str(v.option_id) for v in ballot.votes.all()]}
            for ballot in poll.ballots.filter(active=True, member__state="accepted")
            .prefetch_related("votes")
            .order_by("id")
        ],
        "closed_at": timezone.now().isoformat(),
    }


def close(poll, user=None):
    poll.result_snapshot = snapshot(poll)
    poll.state = "closed"
    poll.closed_at = timezone.now()
    d.save(poll)
    d.audit(poll.event, user, "poll.closed", poll.pk)


def expire_polls(event):
    for poll in (
        Poll.objects.select_for_update()
        .filter(event=event, state="open", deleted=False, closes_at__lte=timezone.now())
        .order_by("id")
    ):
        close(poll)


def participation_lost(event, membership):
    # Called under the Event lock; no identities or obligation records are restored on rejoin.
    expire_polls(event)
    for assignment in (
        TaskAssignment.objects.select_for_update()
        .filter(task__event=event, member=membership, state__in=["proposed", "accepted"])
        .order_by("id")
    ):
        assignment.state = "released"
        assignment.responded_at = timezone.now()
        d.save(assignment)
        Task.objects.filter(pk=assignment.task_id).update(revision=d.F("revision") + 1)
        d.audit(event, membership.account, "task.member_left", assignment.task_id)
    for claim in (
        BringClaim.objects.select_for_update()
        .filter(item__event=event, member=membership, state="committed")
        .order_by("id")
    ):
        claim.state = "released"
        d.save(claim)
        d.audit(event, membership.account, "bring.member_left", claim.item_id)
    for ballot in (
        PollBallot.objects.select_for_update()
        .filter(poll__event=event, poll__state__in=["draft", "open"], member=membership, active=True)
        .order_by("id")
    ):
        ballot.active = False
        d.save(ballot)
        d.audit(event, membership.account, "poll.member_left", ballot.poll_id)


@transaction.atomic
def lock_preparation(event, membership_ids):
    # Acquisition order before S02 obtains Membership row locks.
    list(
        Task.objects.select_for_update()
        .filter(event=event, assignments__member_id__in=membership_ids)
        .order_by("id")
    )
    list(
        BringItem.objects.select_for_update()
        .filter(event=event, claims__member_id__in=membership_ids)
        .order_by("id")
    )
    list(
        Poll.objects.select_for_update()
        .filter(event=event, ballots__member_id__in=membership_ids)
        .order_by("id")
    )
    list(
        TaskAssignment.objects.select_for_update()
        .filter(task__event=event, member_id__in=membership_ids)
        .order_by("id")
    )
    list(
        BringClaim.objects.select_for_update()
        .filter(item__event=event, member_id__in=membership_ids)
        .order_by("id")
    )
    list(
        PollBallot.objects.select_for_update()
        .filter(poll__event=event, member_id__in=membership_ids)
        .order_by("id")
    )
