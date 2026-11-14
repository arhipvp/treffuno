from types import SimpleNamespace

from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response

from accounts.http import DomainError
from accounts.services import require_user
from accounts.views import ERRORS
from events import services as d
from events.models import Event
from events.views import CURSOR, IDEM, MATCH, BaseView

from . import bring, dto, lifecycle, poll, program, task
from . import core as c
from . import serializers as s
from .models import BringClaim, BringItem, Poll, PollBallot, ProgramItem, Task, TaskAssignment

RESOURCES = {
    "program": (
        ProgramItem,
        None,
        s.ProgramCreate,
        s.ProgramPatch,
        s.ProgramDTO,
        s.ProgramList,
        "event.schedule.write",
        program,
    ),
    "tasks": (Task, "tasks", s.TaskCreate, s.TaskPatch, s.TaskDTO, s.TaskList, "tasks.create", task),
    "polls": (Poll, "polls", s.PollCreate, s.PollPatch, s.PollDTO, s.PollList, "polls.manage", poll),
    "bring": (
        BringItem,
        "bring",
        s.BringCreate,
        s.BringPatch,
        s.BringDTO,
        s.BringList,
        "bring.manage",
        bring,
    ),
}
KINDS = {"program": "program", "tasks": "task", "polls": "poll", "bring": "bring"}


def parse(serializer, request, event, instance=None):
    value = serializer(data=request.data, context={"event": event, "instance": instance})
    value.is_valid(raise_exception=True)
    return value.validated_data


def item_for(event, resource, identifier, lock=False, deleted=True):
    query = RESOURCES[resource][0].objects
    if lock:
        query = query.select_for_update()
    item = query.filter(event=event, pk=identifier).first()
    if not item or (not deleted and item.deleted):
        raise DomainError("NOT_FOUND", 404)
    item.event = event
    return item


def render(item, user, resource):
    return getattr(dto, KINDS[resource])(item, user)


def read_event(request, event_id, module):
    user = require_user(request, verified=True)
    event = Event.objects.select_for_update().filter(pk=event_id).first()
    if not event:
        raise DomainError("NOT_FOUND", 404)
    c.read(event, user, module)
    lifecycle.expire_polls(event)
    return user, event


def program_page(request, event, user):
    rows = list(ProgramItem.objects.filter(event=event, deleted=False))
    body = c.page(
        request,
        rows,
        str(user.pk) + c.order_tag(event),
        lambda row: dto.program(row, user, rows),
        ordering=lambda row: (row.sort_key, str(row.pk)),
    )
    body["collection_etag"] = c.order_tag(event)
    body["allowed_actions"] = (
        ["create", "reorder"]
        if dto.editable(event, user) and c.rights(event, user).get("event.schedule.write")
        else []
    )
    return body


def resource_view(resource, detail=False):
    model, module, create_s, patch_s, result_s, list_s, create_permission, service = RESOURCES[resource]
    kind = KINDS[resource]
    names = {
        "program": ("Programs", "Program", "ProgramItem"),
        "tasks": ("Tasks", "Task", "Task"),
        "polls": ("Polls", "Poll", "Poll"),
        "bring": ("BringItems", "BringItem", "BringItem"),
    }[resource]

    @extend_schema(
        operation_id=("get" + names[2]) if detail else ("list" + names[0]),
        parameters=[] if detail else [CURSOR],
        responses={200: result_s if detail else list_s, **ERRORS},
    )
    @transaction.atomic
    def get(self, request, event_id, **kwargs):
        user, event = read_event(request, event_id, module)
        if detail:
            item = item_for(event, resource, next(iter(kwargs.values())))
            return d.respond(render(item, user, resource), item)
        if resource == "program":
            return Response(program_page(request, event, user), headers={"ETag": c.order_tag(event)})
        return Response(
            c.page(
                request,
                model.objects.filter(event=event, deleted=False),
                f"{user.pk}:{event.pk}:{resource}",
                lambda row: render(row, user, resource),
            )
        )

    attrs = {"get": get, "__module__": __name__}
    if not detail:

        @extend_schema(
            operation_id="create" + names[1],
            request=create_s,
            parameters=[IDEM],
            responses={201: result_s, **ERRORS},
        )
        def post(self, request, event_id):
            def guard(user, event):
                c.write(event, user, module, create_permission)

            def handler(user, event):
                item = service.create(event, user, parse(create_s, request, event))
                return d.respond(render(item, user, resource), item, status=201)

            def replay(user, event, body):
                return dto.project(body, item_for(event, resource, body["id"]), user, kind)

            return d.mutation(
                request,
                "create" + names[1],
                handler,
                event_id,
                permission=None,
                guard=guard,
                replay_transform=replay,
            )

        attrs["post"] = post
    else:

        def change(self, request, event_id, delete=False, **kwargs):
            identifier = next(iter(kwargs.values()))
            box = {}

            def guard(user, event):
                item = item_for(event, resource, identifier, lock=True)
                box["item"] = item
                c.write(event, user, module)
                if resource == "program" and not c.rights(event, user).get("event.schedule.write"):
                    raise DomainError("ACCESS_DENIED", 403)
                if resource == "polls" and not c.poll_editor(item, user):
                    raise DomainError("ACCESS_DENIED", 403)
                if resource == "bring" and not c.rights(event, user).get("bring.manage"):
                    raise DomainError("ACCESS_DENIED", 403)
                if resource == "tasks":
                    assignment = c.active_assignment(item)
                    if delete:
                        allowed = c.rights(event, user).get("tasks.delete.any") or (
                            item.author_id == c.member(event, user).pk
                            and not (
                                assignment
                                and assignment.state == "accepted"
                                and assignment.member.account_id != user.pk
                            )
                        )
                    else:
                        allowed = c.task_editor(item, user) or (
                            assignment
                            and assignment.member.account_id == user.pk
                            and assignment.state == "accepted"
                            and set(request.data) == {"state"}
                        )
                    if not allowed:
                        raise DomainError("ACCESS_DENIED", 403)

            def handler(user, event):
                item = box["item"]
                if item.deleted:
                    raise DomainError("NOT_FOUND", 404)
                d.match(request, item)
                values = parse(s.Reason if delete else patch_s, request, event, item)
                if resource == "tasks":
                    from materials import services as media

                    if delete:
                        media.delete_task(item)
                    else:
                        media.bind(
                            event,
                            user,
                            "task",
                            item.pk,
                            "task",
                            item.pk,
                            values.pop("attachment_ids", []),
                            20,
                        )
                if delete:
                    (service.delete if resource == "program" else service.remove)(
                        item, user, values["reason"]
                    )
                else:
                    service.update(item, user, values)
                return d.respond(render(item, user, resource), item)

            return d.mutation(
                request,
                ("delete" if delete else "update") + names[1],
                handler,
                event_id,
                permission=None,
                guard=guard,
                replay_transform=lambda user, event, body: dto.project(body, box["item"], user, kind),
            )

        @extend_schema(
            operation_id="update" + names[1],
            request=patch_s,
            parameters=[IDEM, MATCH],
            responses={200: result_s, **ERRORS},
        )
        def patch(self, request, event_id, **kwargs):
            return change(self, request, event_id, **kwargs)

        @extend_schema(
            operation_id="delete" + names[1],
            request=s.Reason,
            parameters=[IDEM, MATCH],
            responses={200: result_s, **ERRORS},
        )
        def delete(self, request, event_id, **kwargs):
            return change(self, request, event_id, delete=True, **kwargs)

        attrs.update(patch=patch, delete=delete)
    return type(kind.title() + ("Detail" if detail else "Collection"), (BaseView,), attrs)


def action_view(operation, resource, serializer, result=s.TaskDTO, method="post"):
    module = RESOURCES[resource][1] if resource else None

    @extend_schema(
        operation_id=operation,
        request=serializer,
        parameters=[IDEM, MATCH],
        responses={200: result, **ERRORS},
    )
    def post(self, request, event_id, **kwargs):
        box = {}

        def guard(user, event):
            c.member(event, user)
            item = (
                item_for(
                    event,
                    resource,
                    kwargs.get("task_id") or kwargs.get("poll_id") or kwargs.get("bring_item_id"),
                    lock=True,
                )
                if kwargs
                else None
            )
            box["item"] = item
            own_waiver = False
            if operation in {"respondAssignment", "releaseAssignment"}:
                own_waiver = item.assignments.filter(member__account=user).exists()
            if operation == "releaseBringClaim":
                own_waiver = item.claims.filter(member__account=user).exists()
            if own_waiver:
                c.own_action(event, user)
            else:
                permission = {
                    "assignTask": "tasks.assign",
                    "claimTask": "tasks.claim",
                    "reorderProgram": "event.schedule.write",
                    "rescheduleEvent": "event.schedule.write",
                }.get(operation)
                c.write(event, user, module, permission)
            if (
                resource == "polls"
                and operation not in {"votePoll", "applyPollResult"}
                and not c.poll_editor(item, user)
            ):
                raise DomainError("ACCESS_DENIED", 403)
            if operation == "reopenTask" and not c.task_editor(item, user):
                raise DomainError("ACCESS_DENIED", 403)
            if operation == "applyPollResult":
                c.write(
                    event, user, module, "event.schedule.write" if item.kind == "date" else "event.info.write"
                )
            if operation == "setBringFulfillment":
                row = (
                    BringClaim.objects.select_for_update(of=("self",))
                    .filter(item=item, pk=kwargs["claim_id"])
                    .select_related("member__account")
                    .first()
                )
                if not row:
                    raise DomainError("NOT_FOUND", 404)
                if row.member.account_id != user.pk and not (
                    c.organizer(event, user) and c.rights(event, user).get("bring.manage")
                ):
                    raise DomainError("ACCESS_DENIED", 403)
                box["claim"] = row

        def handler(user, event):
            item = box["item"]
            if item and item.deleted and operation != "setBringFulfillment":
                raise DomainError("NOT_FOUND", 404)
            values = parse(serializer, request, event, event if operation == "rescheduleEvent" else item)
            membership = c.member(event, user)
            if operation == "reorderProgram":
                c.check_tag(request, c.order_tag(event))
            elif operation == "votePoll":
                ballot = PollBallot.objects.filter(poll=item, member=membership).first()
                c.check_tag(request, c.personal_tag("vote", item, membership, ballot))
            elif operation == "claimBringItem":
                record = item.claims.filter(member=membership).first()
                c.check_tag(request, c.personal_tag("bring", item, membership, record))
            elif operation in {"releaseBringClaim", "setBringFulfillment"}:
                record = (
                    box.get("claim")
                    or item.claims.select_for_update(of=("self",))
                    .filter(member__account=user)
                    .select_related("member__account")
                    .first()
                )
                if not record:
                    raise DomainError("NOT_FOUND", 404)
                d.match(request, record)
            else:
                d.match(request, item or event)
            if operation == "reorderProgram":
                program.reorder(event, user, values["ids"], request.headers["If-Match"])
                return Response(program_page(request, event, user), headers={"ETag": c.order_tag(event)})
            if operation == "rescheduleEvent":
                if ("program_items" in values) != ("program_etag" in values):
                    raise DomainError("PROGRAM_CHANGED", 422)
                program.reschedule(
                    event, user, values["event"], values.get("program_items"), values.get("program_etag")
                )
                return d.respond(d.event_data(event, user), event)
            if operation == "assignTask":
                task.assign(item, user, values["member_id"])
            elif operation == "claimTask":
                task.assign(item, user, self_claim=True)
            elif operation == "respondAssignment":
                task.respond(item, user, **values)
            elif operation == "releaseAssignment":
                task.release(item, user, values["reason"])
            elif operation == "reopenTask":
                task.reopen(item, user, values["reason"])
            elif operation == "openPoll":
                poll.open_poll(item, user)
            elif operation == "votePoll":
                poll.vote(item, user, values["option_ids"])
            elif operation == "closePoll":
                poll.close(item, user, values)
            elif operation == "setPollDecision":
                poll.decide(item, user, values)
            elif operation == "applyPollResult":
                poll.apply(item, user, values)
                return d.respond(d.event_data(event, user), event)
            elif operation == "claimBringItem":
                bring.claim(item, user, values)
            elif operation == "releaseBringClaim":
                bring.release(item, record, user, values["reason"])
            elif operation == "setBringFulfillment":
                bring.fulfill(item, record, user, values)
            return d.respond(render(item, user, resource), item)

        def replay(user, event, body):
            if operation in {"rescheduleEvent", "applyPollResult"}:
                # Event projection is always rebuilt after current field-level authorization.
                return d.event_data(event, user)
            if operation == "reorderProgram":
                return program_page(request, event, user)
            return dto.project(body, box["item"], user, KINDS[resource])

        return d.mutation(
            request, operation, handler, event_id, permission=None, guard=guard, replay_transform=replay
        )

    return type(operation + "View", (BaseView,), {method: post, "__module__": __name__})


class MyPreparationView(BaseView):
    @extend_schema(
        operation_id="getMyPreparation", parameters=[CURSOR], responses={200: s.DutyList, **ERRORS}
    )
    def get(self, request):
        user = require_user(request, verified=True)
        rows = []
        assignments = TaskAssignment.objects.filter(
            member__account=user,
            member__state="accepted",
            state__in=c.ACTIVE_ASSIGNMENTS,
            task__deleted=False,
            task__event__lifecycle__in=c.EDITABLE,
        ).select_related("task__event")
        for assignment in assignments:
            item = assignment.task
            body = dto.task(item, user)
            rows.append(
                SimpleNamespace(
                    pk=assignment.pk,
                    body={
                        "id": assignment.pk,
                        "kind": "task",
                        "event_id": item.event_id,
                        "event_title": item.event.title,
                        "timezone": item.event.timezone,
                        "resource_id": item.pk,
                        "title": item.title,
                        "state": assignment.state,
                        "due_at": item.due_at,
                        "quantity": None,
                        "unit": "",
                        "etag": body["etag"],
                        "can_read": c.can_read(item.event, user, "tasks"),
                        "allowed_actions": body["allowed_actions"],
                    },
                )
            )
        claims = BringClaim.objects.filter(
            member__account=user,
            member__state="accepted",
            state__in=["committed", "fulfilled"],
            item__deleted=False,
            item__event__lifecycle__in=c.EDITABLE,
        ).select_related("item__event", "member")
        for claim in claims:
            item = claim.item
            rows.append(
                SimpleNamespace(
                    pk=claim.pk,
                    body={
                        "id": claim.pk,
                        "kind": "bring",
                        "event_id": item.event_id,
                        "event_title": item.event.title,
                        "timezone": item.event.timezone,
                        "resource_id": item.pk,
                        "title": item.title,
                        "state": claim.state,
                        "due_at": None,
                        "quantity": c.decimal(claim.quantity),
                        "unit": item.unit,
                        "etag": d.tag(claim),
                        "can_read": c.can_read(item.event, user, "bring"),
                        "allowed_actions": ["release"] if claim.state == "committed" else [],
                    },
                )
            )
        return Response(c.page(request, rows, str(user.pk) + ":preparation", lambda row: row.body))
