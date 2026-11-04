from django.utils import timezone

from accounts.http import DomainError
from events import services as d

from . import core as c
from .models import Task, TaskAssignment


def override(event, user, mode):
    if mode != "inherit" and not (c.organizer(event, user) and c.rights(event, user).get("tasks.assign")):
        raise DomainError("ASSIGNMENT_OVERRIDE_DENIED", 403)


def create(event, user, values):
    override(event, user, values.get("assignment_mode", "inherit"))
    item = Task.objects.create(event=event, author=c.member(event, user), **values)
    if item.state == "done":
        item.completed_by = user
        item.completed_at = timezone.now()
        item.save()
    c.change(event, user, "task.created", item)
    return item


def update(item, user, values):
    assignment = c.active_assignment(item)
    is_responsible = assignment and assignment.member.account_id == user.pk and assignment.state == "accepted"
    editor = c.task_editor(item, user)
    if not editor and (not is_responsible or set(values) - {"state"}):
        raise DomainError("ACCESS_DENIED", 403)
    if "assignment_mode" in values:
        override(item.event, user, values["assignment_mode"])
    state = values.get("state", item.state)
    if item.state in {"done", "cancelled"} and state != item.state:
        raise DomainError("REOPEN_REASON_REQUIRED", 409)
    if not editor and state not in {"in_progress", "done"}:
        raise DomainError("ACCESS_DENIED", 403)
    for key, value in values.items():
        setattr(item, key, value)
    if state == "done" and not item.completed_at:
        item.completed_at, item.completed_by = timezone.now(), user
    if state == "cancelled":
        c.release_assignments(item, user)
    d.save(item)
    c.change(item.event, user, "task.updated", item, state=state)


def remove(item, user, reason):
    assignment = c.active_assignment(item)
    own = item.author_id == c.member(item.event, user).pk
    protected = assignment and assignment.state == "accepted" and assignment.member.account_id != user.pk
    if not c.rights(item.event, user).get("tasks.delete.any") and not (own and not protected):
        raise DomainError("ACCESS_DENIED", 403)
    c.release_assignments(item, user, reason)
    item.deleted = True
    d.save(item)
    c.change(item.event, user, "task.deleted", item, reason)


def reopen(item, user, reason):
    if not c.task_editor(item, user):
        raise DomainError("ACCESS_DENIED", 403)
    if item.state not in {"done", "cancelled"}:
        raise DomainError("TASK_STATE_CONFLICT", 409)
    item.state, item.completed_at, item.completed_by = "open", None, None
    d.save(item)
    c.change(item.event, user, "task.reopened", item, reason)


def active(item):
    if item.state not in {"open", "in_progress"}:
        raise DomainError("TASK_STATE_CONFLICT", 409)


def assign(item, user, target_id=None, self_claim=False):
    active(item)
    if c.active_assignment(item):
        raise DomainError("ASSIGNMENT_EXISTS", 409)
    target = c.lock_member(item.event, target_id if not self_claim else c.member(item.event, user).pk)
    if (
        not target
        or target.state != "accepted"
        or not target.account_id
        or not target.account.email_verified_at
    ):
        raise DomainError("ASSIGNEE_UNAVAILABLE", 422)
    if not c.can_read(item.event, target.account, "tasks"):
        raise DomainError("ASSIGNEE_UNAVAILABLE", 422)
    mode = item.event.task_assignment_default if item.assignment_mode == "inherit" else item.assignment_mode
    state = "accepted" if self_claim or mode == "direct" else "proposed"
    TaskAssignment.objects.create(
        task=item,
        member=target,
        assigned_by=user,
        state=state,
        responded_at=timezone.now() if state == "accepted" else None,
    )
    d.save(item)
    c.change(item.event, user, "task.assigned", item, mode=mode, self_claim=self_claim)


def respond(item, user, decision, reason=""):
    assignment = c.active_assignment(item)
    if not assignment or assignment.member.account_id != user.pk or assignment.state != "proposed":
        raise DomainError("ASSIGNMENT_UNAVAILABLE", 409)
    if decision == "accept":
        c.write(item.event, user, "tasks")
        active(item)
    assignment.state = "accepted" if decision == "accept" else "declined"
    assignment.responded_at = timezone.now()
    d.save(assignment)
    d.save(item)
    c.change(item.event, user, "task.assignment_responded", item, reason, decision=decision)


def release(item, user, reason):
    assignment = c.active_assignment(item)
    if not assignment:
        raise DomainError("ASSIGNMENT_UNAVAILABLE", 409)
    if assignment.member.account_id != user.pk:
        c.write(item.event, user, "tasks", "tasks.assign")
    c.release_assignments(item, user, reason)
    d.save(item)
