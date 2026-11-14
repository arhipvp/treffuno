from decimal import Decimal
from types import SimpleNamespace

from django.core import signing
from django.utils import timezone

from accounts.http import DomainError
from events import services as d
from events.models import Membership

from .models import PreparationChange, ProgramOrder, TaskAssignment

EDITABLE = {"draft", "planning", "completed"}
ACTIVE_ASSIGNMENTS = {"proposed", "accepted"}


def member(event, user):
    result = d.member_for(event, user)
    if not result or result.state != "accepted" or event.lifecycle == "deleting":
        raise DomainError("NOT_FOUND", 404)
    return result


def rights(event, user):
    return d.permissions(event, member(event, user))


def organizer(event, user):
    return d.role(event, member(event, user)) in {"owner", "coorganizer"}


def can_read(event, user, module):
    r = rights(event, user)
    return bool(r.get("event.view") and (not module or event.modules.get(module) or organizer(event, user)))


def read(event, user, module):
    if not can_read(event, user, module):
        raise DomainError("ACCESS_DENIED", 403)


def write(event, user, module, permission=None):
    read(event, user, module)
    d.editable(event)
    if module and not event.modules.get(module):
        raise DomainError("MODULE_DISABLED", 409)
    if permission and not rights(event, user).get(permission):
        raise DomainError("ACCESS_DENIED", 403)


def own_action(event, user):
    # A current participant can waive an obligation without gaining workspace rights.
    result = member(event, user)
    d.editable(event)
    return result


def visible_names(event, user):
    return bool(rights(event, user).get("members.view"))


def display(member):
    return (
        member.account.display_name
        if member and member.account_id and member.account.state == "active"
        else ""
    )


def active_assignment(task):
    return task.assignments.filter(state__in=ACTIVE_ASSIGNMENTS).select_related("member__account").first()


def task_editor(task, user):
    return task.author_id == member(task.event, user).pk or rights(task.event, user).get("tasks.edit.any")


def poll_editor(poll, user):
    return poll.author_id == member(poll.event, user).pk or (
        organizer(poll.event, user) and rights(poll.event, user).get("polls.manage")
    )


def change(event, user, action, obj, reason="", **facts):
    PreparationChange.objects.create(
        event=event, actor=user, action=action, object_id=obj.pk, reason=reason, facts=facts
    )
    d.audit(event, user, action, obj.pk)


def order(event):
    return ProgramOrder.objects.filter(event=event).first() or SimpleNamespace(pk=event.pk, revision=1)


def order_tag(event):
    return d.tag(order(event), "program")


def bump_order(event):
    record, _ = ProgramOrder.objects.get_or_create(event=event)
    record.revision += 1
    record.save()


def personal_tag(kind, obj, membership, record):
    return f'"{kind}:{obj.pk}:{obj.revision}:{membership.pk}:{record.revision if record else 0}"'


def check_tag(request, value):
    if not request.headers.get("If-Match"):
        raise DomainError("PRECONDITION_REQUIRED", 428)
    if request.headers["If-Match"] != value:
        raise DomainError("REVISION_CHANGED", 409)


def decimal(value):
    return format(value if value is not None else Decimal(0), ".3f")


def integer_unit(item, value):
    if item.unit == "count" and value != value.to_integral_value():
        raise DomainError("COUNT_MUST_BE_INTEGER", 422, [{"field": "quantity", "code": "integer"}])


def page(request, rows, scope, render, ordering=None):
    # Materialized ordered keys keep collection ordering independent of UUID creation order.
    # Domain responses are bounded by a page; descriptions are not copied into the cursor.
    values = list(rows)
    values.sort(key=ordering or (lambda row: str(row.pk)))
    keys = [str(row.pk) for row in values]
    cursor = request.query_params.get("cursor")
    start = 0
    if cursor:
        try:
            data = signing.loads(cursor, salt="preparation-cursor", max_age=3600)
            if data["scope"] != scope or data["id"] not in keys:
                raise ValueError
            start = keys.index(data["id"]) + 1
        except (signing.BadSignature, KeyError, ValueError) as exc:
            raise DomainError("CURSOR_INVALID", 422) from exc
    size = 30
    selected = values[start : start + size]
    next_cursor = (
        signing.dumps({"scope": scope, "id": str(selected[-1].pk)}, salt="preparation-cursor")
        if start + size < len(values)
        else None
    )
    return {"items": [render(row) for row in selected], "next_cursor": next_cursor}


def lock_member(event, member_id):
    return Membership.objects.select_for_update().filter(event=event, pk=member_id).first()


def release_assignments(task, user=None, reason=""):
    for assignment in (
        TaskAssignment.objects.select_for_update()
        .filter(task=task, state__in=ACTIVE_ASSIGNMENTS)
        .order_by("id")
    ):
        assignment.state = "released"
        assignment.responded_at = timezone.now()
        d.save(assignment)
        change(task.event, user, "task.assignment_released", task, reason, assignment_id=str(assignment.pk))
