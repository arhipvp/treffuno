from django.utils import timezone

from accounts.http import DomainError
from events import services as d

from . import core as c
from . import lifecycle, program
from .models import Poll, PollBallot, PollOption, Vote


def future(value):
    if value and value <= timezone.now():
        raise DomainError("POLL_DEADLINE_PAST", 422)


def options(item, values):
    for index, value in enumerate(values):
        PollOption.objects.create(poll=item, sort_key=index, **value)


def create(event, user, values):
    future(values.get("closes_at"))
    rows = values.pop("options")
    item = Poll.objects.create(event=event, author=c.member(event, user), **values)
    options(item, rows)
    c.change(event, user, "poll.created", item)
    return item


def update(item, user, values):
    if item.state not in {"draft", "open"}:
        raise DomainError("POLL_CLOSED", 409)
    if item.has_ever_voted and set(values) - {"closes_at"}:
        raise DomainError("POLL_DEFINITION_FROZEN", 409)
    if "closes_at" in values:
        future(values["closes_at"])
    if "kind" in values and values["kind"] != item.kind and "options" not in values:
        raise DomainError("POLL_OPTIONS_REQUIRED", 422)
    rows = values.pop("options", None)
    if rows is not None:
        item.options.all().delete()
        options(item, rows)
    for key, value in values.items():
        setattr(item, key, value)
    d.save(item)
    c.change(item.event, user, "poll.updated", item)


def open_poll(item, user):
    if item.state != "draft":
        raise DomainError("POLL_STATE_CONFLICT", 409)
    future(item.closes_at)
    item.state = "open"
    d.save(item)
    c.change(item.event, user, "poll.opened", item)


def vote(item, user, ids):
    if item.state != "open" or (item.closes_at and item.closes_at <= timezone.now()):
        raise DomainError("POLL_CLOSED", 409)
    if len(ids) != len(set(ids)) or (item.mode == "single" and len(ids) > 1):
        raise DomainError("POLL_SELECTION_INVALID", 422)
    if set(ids) - set(item.options.values_list("id", flat=True)):
        raise DomainError("POLL_OPTION_INVALID", 422)
    membership = c.member(item.event, user)
    ballot = PollBallot.objects.select_for_update().filter(poll=item, member=membership).first()
    c.lock_member(item.event, membership.pk)
    created = ballot is None
    if created:
        ballot = PollBallot.objects.create(poll=item, member=membership)
    ballot.votes.all().delete()
    Vote.objects.bulk_create([Vote(ballot=ballot, option_id=identifier) for identifier in ids])
    ballot.active = True
    if not created:
        d.save(ballot)
    else:
        ballot.save()
    if ids and not item.has_ever_voted:
        # A vote changes its own ballot revision, never another voter's precondition.
        item.has_ever_voted = True
        item.save(update_fields=["has_ever_voted"])
    c.change(item.event, user, "poll.voted", item)


def decide(item, user, values):
    if item.state != "closed" or item.decided_at:
        raise DomainError("POLL_DECISION_IMMUTABLE", 409)
    identifier = values.get("selected_option_id")
    note = values.get("decision_note", "")
    if identifier and not item.options.filter(pk=identifier).exists():
        raise DomainError("POLL_OPTION_INVALID", 422)
    if not identifier and not note:
        raise DomainError("POLL_DECISION_REASON_REQUIRED", 422)
    item.selected_option_id, item.decision_note = identifier, note
    item.decided_at, item.decided_by = timezone.now(), user
    d.save(item)
    c.change(item.event, user, "poll.decided", item, decision_note=note)


def close(item, user, values):
    if item.state != "open":
        raise DomainError("POLL_STATE_CONFLICT", 409)
    lifecycle.close(item, user)
    if values.get("selected_option_id") or values.get("decision_note"):
        decide(item, user, values)


def apply(item, user, values):
    event = item.event
    if values["event_etag"] != d.tag(event):
        raise DomainError("REVISION_CHANGED", 409)
    if item.state != "closed" or not item.decided_at or not item.selected_option_id or item.kind == "custom":
        raise DomainError("POLL_NOT_APPLICABLE", 409)
    selected = item.selected_option
    permission = "event.schedule.write" if item.kind == "date" else "event.info.write"
    c.write(event, user, "polls", permission)
    if item.kind == "date":
        program.reschedule(
            event,
            user,
            {"starts_at": selected.starts_at, "ends_at": selected.ends_at, "timezone": selected.timezone},
            values.get("program_items"),
            values.get("program_etag"),
        )
    else:
        if "program_items" in values:
            raise DomainError("POLL_NOT_APPLICABLE", 422)
        event.venue = selected.location_label
        d.save(event)
    c.change(event, user, "poll.applied", item)


def remove(item, user, reason):
    if item.state == "closed":
        raise DomainError("POLL_CLOSED", 409)
    item.deleted = True
    d.save(item)
    c.change(item.event, user, "poll.deleted", item, reason)
