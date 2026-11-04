from types import SimpleNamespace

from django.db.models import Max

from accounts.http import DomainError
from events import services as d

from . import core as c
from . import serializers as s
from .models import ProgramItem


def create(event, user, values):
    if ProgramItem.objects.filter(event=event, deleted=False).count() >= 1000:
        raise DomainError("PROGRAM_LIMIT", 409)
    key = ProgramItem.objects.filter(event=event).aggregate(value=Max("sort_key"))["value"]
    item = ProgramItem.objects.create(event=event, sort_key=0 if key is None else key + 1, **values)
    c.bump_order(event)
    c.change(event, user, "program.created", item)
    return item


def update(item, user, values):
    for key, value in values.items():
        setattr(item, key, value)
    d.save(item)
    c.bump_order(item.event)
    c.change(item.event, user, "program.updated", item)


def delete(item, user, reason):
    item.deleted = True
    d.save(item)
    c.bump_order(item.event)
    c.change(item.event, user, "program.deleted", item, reason)


def reorder(event, user, ids, expected):
    if expected != c.order_tag(event):
        raise DomainError("REVISION_CHANGED", 409)
    rows = list(ProgramItem.objects.select_for_update().filter(event=event, deleted=False).order_by("id"))
    if len(ids) != len(set(ids)) or set(ids) != {p.pk for p in rows}:
        raise DomainError("PROGRAM_CHANGED", 409)
    mapping = {identifier: pos for pos, identifier in enumerate(ids)}
    for item in rows:
        item.sort_key = mapping[item.pk]
        d.save(item)
    c.bump_order(event)
    c.change(event, user, "program.reordered", event)


def reschedule(event, user, event_values, program_items=None, program_etag=None):
    """Both direct rescheduling and poll application use this all-or-nothing command."""
    if program_items is not None:
        if program_etag != c.order_tag(event):
            raise DomainError("REVISION_CHANGED", 409)
        rows = list(ProgramItem.objects.select_for_update().filter(event=event, deleted=False).order_by("id"))
        ids = [row["id"] for row in program_items]
        if len(ids) != len(set(ids)) or set(ids) != {row.pk for row in rows}:
            raise DomainError("PROGRAM_CHANGED", 409)
        inputs = {row["id"]: row for row in program_items}
        proposed = []
        context_event = SimpleNamespace(timezone=event_values.get("timezone", event.timezone))
        for item in rows:
            data = dict(inputs[item.pk])
            if data.pop("revision") != item.revision:
                raise DomainError("PROGRAM_CHANGED", 409)
            data.pop("id")
            proposed.append((item, s.times(data, {"event": context_event, "instance": item})))
        # Validation above completes before any row is changed.
        for item, values in proposed:
            for key, value in values.items():
                setattr(item, key, value)
            d.save(item)
        c.bump_order(event)
    for key, value in event_values.items():
        setattr(event, key, value)
    d.save(event)
    c.change(event, user, "event.rescheduled", event, shifted=program_items is not None)
