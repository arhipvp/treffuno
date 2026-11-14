from collections import Counter
from decimal import Decimal

from django.utils import timezone

from events import services as d
from events.models import Membership

from . import core as c
from .models import PollBallot, ProgramItem


def base(obj, actions):
    return {k: getattr(obj, k) for k in ["id", "revision", "created_at", "updated_at", "deleted"]} | {
        "etag": d.tag(obj),
        "allowed_actions": actions,
    }


def editable(event, user, module=None):
    return (
        event.lifecycle in c.EDITABLE
        and c.can_read(event, user, module)
        and (not module or event.modules.get(module, False))
    )


def author(obj, user):
    own = bool(obj.author and obj.author.account_id == user.pk)
    module = (
        "tasks"
        if obj.__class__.__name__ == "Task"
        else "bring"
        if obj.__class__.__name__ == "BringItem"
        else "polls"
    )
    visible = own or (c.can_read(obj.event, user, module) and c.visible_names(obj.event, user))
    return {
        "author_member_id": obj.author_id if visible else None,
        "author_name": c.display(obj.author) if visible else "",
        "author_is_self": own,
    }


def program(obj, user, peers=None):
    actions = (
        ["edit", "delete", "reorder"]
        if editable(obj.event, user)
        and c.rights(obj.event, user).get("event.schedule.write")
        and not obj.deleted
        else []
    )
    body = base(obj, actions) | {
        k: getattr(obj, k)
        for k in ["title", "description", "starts_at", "ends_at", "location_label", "sort_key"]
    }
    overlaps = []
    if obj.starts_at:
        for other in (
            peers if peers is not None else ProgramItem.objects.filter(event=obj.event, deleted=False)
        ):
            if other.pk == obj.pk or not other.starts_at:
                continue
            if obj.starts_at == other.starts_at or (
                obj.starts_at < (other.ends_at or other.starts_at)
                and (obj.ends_at or obj.starts_at) > other.starts_at
            ):
                overlaps.append(other.pk)
    return {**body, "overlaps": overlaps}


def task(obj, user):
    from materials.access import refs

    event = obj.event
    membership = c.member(event, user)
    limited = not c.can_read(event, user, "tasks")
    assignment = (
        c.active_assignment(obj)
        or obj.assignments.select_related("member__account").order_by("-created_at", "-id").first()
    )
    own_assignee = bool(assignment and assignment.member_id == membership.pk)
    visible = not limited and c.visible_names(event, user)
    mutable = editable(event, user, "tasks") and not obj.deleted
    editor = c.task_editor(obj, user)
    actions = []
    if mutable:
        r = c.rights(event, user)
        if editor:
            actions.append("edit")
        if r.get("tasks.delete.any") or (
            obj.author_id == membership.pk
            and not (assignment and assignment.state == "accepted" and not own_assignee)
        ):
            actions.append("delete")
        if obj.state in {"done", "cancelled"}:
            if editor:
                actions.append("reopen")
        else:
            if r.get("tasks.assign"):
                actions.append("assign")
            if not c.active_assignment(obj) and r.get("tasks.claim"):
                actions.append("claim")
            if editor or (own_assignee and assignment.state == "accepted"):
                actions.append("complete")
            if own_assignee and assignment.state == "proposed":
                actions.append("accept")
    if (
        event.lifecycle in c.EDITABLE
        and not obj.deleted
        and assignment
        and assignment.state in c.ACTIVE_ASSIGNMENTS
    ):
        if own_assignee:
            actions.append("decline" if assignment.state == "proposed" else "release")
        elif mutable and c.rights(event, user).get("tasks.assign"):
            actions.append("release")
    completion_self = obj.completed_by_id == user.pk
    show_assignee = visible or own_assignee
    return (
        base(obj, actions)
        | author(obj, user)
        | {
            "title": obj.title,
            "description": "" if limited else obj.description,
            "attachments": [] if limited or obj.deleted else refs("task", obj.pk, user),
            "group_label": "" if limited else obj.group_label,
            "due_at": obj.due_at,
            "state": obj.state,
            "priority": obj.priority,
            "assignment_mode": obj.assignment_mode,
            "effective_assignment_mode": event.task_assignment_default
            if obj.assignment_mode == "inherit"
            else obj.assignment_mode,
            "assignee_member_id": assignment.member_id if assignment and show_assignee else None,
            "assignee_name": c.display(assignment.member) if assignment and show_assignee else "",
            "assignee_is_self": own_assignee,
            "assignment_state": assignment.state if assignment else None,
            "completed_by": obj.completed_by_id if visible or completion_self else None,
            "completed_at": obj.completed_at,
            "completion_is_self": completion_self,
            "limited": limited,
        }
    )


def poll(obj, user):
    event = obj.event
    membership = c.member(event, user)
    own = PollBallot.objects.filter(poll=obj, member=membership).first()
    own_ids = list(own.votes.values_list("option_id", flat=True)) if own and own.active else []
    if obj.state == "closed":
        ballots = obj.result_snapshot.get("ballots", [])
    else:
        ballots = [
            {"member_id": str(b.member_id), "option_ids": [str(v.option_id) for v in b.votes.all()]}
            for b in obj.ballots.filter(active=True, member__state="accepted").prefetch_related("votes")
        ]
    counts = Counter(str(oid) for b in ballots for oid in b["option_ids"])
    people = {str(m.pk): m for m in Membership.objects.filter(event=event).select_related("account")}
    votes = []
    for b in ballots:
        who = people.get(str(b["member_id"]))
        is_self = str(b["member_id"]) == str(membership.pk)
        if not c.visible_names(event, user) and not is_self:
            continue
        former = not who or who.state != "accepted"
        votes.append(
            {
                "member_id": who.pk if who and not former else None,
                "display_name": c.display(who) if not former else "",
                "is_self": is_self,
                "former": former,
                "option_ids": b["option_ids"],
            }
        )
    options = [
        {k: getattr(option, k) for k in ["id", "label", "starts_at", "ends_at", "timezone", "location_label"]}
        | {"votes": counts[str(option.pk)]}
        for option in obj.options.order_by("sort_key", "id")
    ]
    open_for_vote = obj.state == "open" and (not obj.closes_at or obj.closes_at > timezone.now())
    actions = []
    if editable(event, user, "polls") and not obj.deleted:
        if c.poll_editor(obj, user):
            if obj.state in {"draft", "open"}:
                actions += ["edit", "delete"]
                actions.append("open" if obj.state == "draft" else "close")
            if obj.state == "closed" and not obj.decided_at:
                actions.append("decide")
        if open_for_vote:
            actions.append("vote")
        permission = "event.schedule.write" if obj.kind == "date" else "event.info.write"
        if (
            obj.state == "closed"
            and obj.decided_at
            and obj.selected_option_id
            and obj.kind != "custom"
            and c.rights(event, user).get(permission)
        ):
            actions.append("apply")
    return (
        base(obj, actions)
        | author(obj, user)
        | {
            "question": obj.question,
            "kind": obj.kind,
            "mode": obj.mode,
            "state": obj.state,
            "closes_at": obj.closes_at,
            "closed_at": obj.closed_at,
            "has_ever_voted": obj.has_ever_voted,
            "voting_open": open_for_vote,
            "selected_option_id": obj.selected_option_id,
            "decision_note": obj.decision_note,
            "decision_status": "decided" if obj.decided_at else "pending",
            "decided_at": obj.decided_at,
            "options": options,
            "votes": votes,
            "my_option_ids": own_ids,
            "my_vote_etag": c.personal_tag("vote", obj, membership, own),
        }
    )


def claim(record, user):
    own = record.member.account_id == user.pk
    names = c.can_read(record.item.event, user, "bring") and c.visible_names(record.item.event, user)
    former = record.member.state != "accepted"
    actual_self = record.fulfilled_by_id == user.pk
    return {
        "id": record.pk,
        "revision": record.revision,
        "etag": d.tag(record),
        "member_id": record.member_id if own or (names and not former) else None,
        "display_name": c.display(record.member) if (own or names) and not former else "",
        "is_self": own,
        "former": former,
        "quantity": c.decimal(record.quantity),
        "state": record.state,
        "fulfilled_by": record.fulfilled_by_id if names or actual_self else None,
        "fulfilled_at": record.fulfilled_at,
        "fulfillment_is_self": actual_self,
    }


def bring(obj, user):
    event = obj.event
    membership = c.member(event, user)
    records = list(obj.claims.select_related("member__account", "item__event").order_by("id"))
    own = next((r for r in records if r.member_id == membership.pk), None)
    active = [r for r in records if r.state in {"committed", "fulfilled"}]
    total = sum((r.quantity for r in active), Decimal(0))
    delivered = sum((r.quantity for r in active if r.state == "fulfilled"), Decimal(0))
    limited = not c.can_read(event, user, "bring")
    if limited:
        total = own.quantity if own and own.state in {"committed", "fulfilled"} else Decimal(0)
        delivered = own.quantity if own and own.state == "fulfilled" else Decimal(0)
    actions = []
    if editable(event, user, "bring") and not obj.deleted:
        actions.append("claim")
        if c.rights(event, user).get("bring.manage"):
            actions += ["edit", "delete"]
            if c.organizer(event, user):
                actions.append("fulfill_others")
    if event.lifecycle in c.EDITABLE and own and own.state == "committed" and not obj.deleted:
        actions.append("release")
    shown = [
        r for r in active if (not limited and c.visible_names(event, user)) or r.member_id == membership.pk
    ]
    return (
        base(obj, actions)
        | author(obj, user)
        | {
            "title": obj.title,
            "group_label": "" if limited else obj.group_label,
            "unit": obj.unit,
            "required_quantity": c.decimal(total if limited else obj.required_quantity),
            "note": "" if limited else obj.note,
            "claimed_quantity": c.decimal(total),
            "fulfilled_quantity": c.decimal(delivered),
            "remaining_quantity": c.decimal(0 if limited else obj.required_quantity - total),
            "claims": [claim(r, user) for r in shown],
            "my_claim": claim(own, user) if own else None,
            "my_claim_etag": c.personal_tag("bring", obj, membership, own),
            "limited": limited,
        }
    )


def project(body, obj, user, kind):
    # Preserve the historic safe result, while removing identities/content no longer authorized.
    result = dict(body)
    current = {"task": task, "poll": poll, "bring": bring, "program": program}[kind](obj, user)
    result["allowed_actions"] = current["allowed_actions"]
    if kind == "task":
        result["attachments"] = current["attachments"]
    if not c.visible_names(obj.event, user):
        for prefix in (
            ["author", "assignee"] if kind == "task" else ["author"] if kind in {"poll", "bring"} else []
        ):
            if not result.get(prefix + "_is_self"):
                result[prefix + "_member_id"] = None
                result[prefix + "_name"] = ""
        if kind == "task" and not result.get("completion_is_self"):
            result["completed_by"] = None
        if kind == "poll":
            result["votes"] = [v for v in result["votes"] if v["is_self"]]
        if kind == "bring":
            result["claims"] = [v for v in result["claims"] if v["is_self"]]
            for value in result["claims"]:
                if not value.get("fulfillment_is_self"):
                    value["fulfilled_by"] = None
            if result.get("my_claim") and not result["my_claim"].get("fulfillment_is_self"):
                result["my_claim"]["fulfilled_by"] = None
    if kind in {"task", "bring"} and current["limited"]:
        # Limited waivers return only the current personal projection, never stale shared content.
        return current
    return result
