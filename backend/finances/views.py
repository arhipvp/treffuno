from django.db import transaction
from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response

from accounts.http import DomainError
from accounts.serializers import AckSerializer
from accounts.services import require_user
from events import services as d
from events.models import Event
from events.views import CURSOR, ERRORS, IDEM, MATCH, BaseView, parse

from . import access
from . import serializers as s
from . import services as f
from .dto import Projection
from .models import CostItem, ExpenseGroup, ExpenseShare, Transfer

SCOPE = OpenApiParameter("scope", str, enum=["own"])
COLLECTION = OpenApiParameter("collection", str, enum=["costs", "transfers"])


def read(request, event_id, workspace=True):
    user = require_user(request, verified=True)
    event = Event.objects.filter(pk=event_id).first()
    if not event:
        raise DomainError("NOT_FOUND", 404)
    member = access.membership(event, user)
    scope = access.require_workspace(event, member) if workspace else access.workspace(event, member)
    return user, event, member, scope


def projection(event, user, personal_only=False):
    member = access.membership(event, user)
    scope = access.workspace(event, member)
    return Projection(
        event,
        member,
        "own" if personal_only or scope == "none" else scope,
        personal_only=personal_only or scope == "none",
    )


def pagination(request, query, view, name, render):
    scope = f"finance:{view.member.pk}:{view.event.pk}:{view.scope}:{view.personal_only}:{name}"
    return d.page(request, query, scope, render)


def can_manage_group(event, member):
    access.writable(event, member)
    if not access.organizer(event, member) or not d.permissions(event, member).get("finances.edit.any"):
        raise DomainError("ACCESS_DENIED", 403)


def create_actions(event, member):
    actions = ["create_plan", "create_group"] if access.can_create(event, member) else []
    if access.can_create(event, member, actual=True):
        actions.append("create_paid")
    return actions


def list_costs(request, view, personal=False):
    query = access.cost_query(view.event, view.member, view.scope)
    if personal:
        query = access.own_costs(
            CostItem.objects.filter(event=view.event, deleted=False).exclude(state="planned"),
            view.member,
            include_authored=False,
        )
    page = pagination(request, query, view, "personal-costs" if personal else "costs", view.cost)
    page["allowed_actions"] = [] if personal else create_actions(view.event, view.member)
    return page


def list_transfers(request, view, personal=False):
    query = Transfer.objects.filter(event=view.event)
    if view.scope != "all" or personal:
        query = access.own_transfers(query, view.member)
    page = pagination(request, query, view, "transfers", view.transfer)
    page["allowed_actions"] = ["record_transfer"] if access.prior_financial_fact(view.member) else []
    if (
        not personal
        and view.event.modules.get("finances")
        and (access.organizer(view.event, view.member) and view.rights.get("finances.record_for_other"))
    ):
        page["allowed_actions"].append("draft_transfer")
    return page


def mutate(request, operation, event_id, handler, guard=None, replay=None):
    return d.mutation(
        request,
        operation,
        handler,
        event_id,
        permission=None,
        touch_event=False,
        guard=guard,
        replay_transform=replay,
    )


class Groups(BaseView):
    @extend_schema(
        operation_id="listExpenseGroups", parameters=[CURSOR], responses={200: s.GroupList, **ERRORS}
    )
    def get(self, request, event_id):
        _, event, member, scope = read(request, event_id)
        view = Projection(event, member, scope)
        result = pagination(request, access.visible_groups(event, member, scope), view, "groups", view.group)
        result["allowed_actions"] = ["create"] if access.can_create(event, member) else []
        return Response(result)

    @extend_schema(
        operation_id="createExpenseGroup",
        request=s.GroupCreate,
        parameters=[IDEM],
        responses={201: s.GroupDTO, **ERRORS},
    )
    def post(self, request, event_id):
        def guard(user, event):
            member = access.membership(event, user)
            access.writable(event, member)
            if not access.can_create(event, member):
                raise DomainError("ACCESS_DENIED", 403)

        def create(user, event):
            group = ExpenseGroup.objects.create(
                event=event, author=access.membership(event, user), **parse(s.GroupCreate, request)
            )
            f.change(event, user, "expense_group", "created", group, {group.author_id})
            return d.respond(projection(event, user).group(group), group, status=201)

        def replay(user, event, body):
            view = projection(event, user)
            group = access.visible_groups(event, view.member, view.scope).filter(pk=body["id"]).first()
            if not group:
                raise DomainError("NOT_FOUND", 404)
            return view.group(group)

        return mutate(request, "createExpenseGroup", event_id, create, guard, replay)


class GroupDetail(BaseView):
    def change(self, request, event_id, group_id, delete):
        def guard(user, event):
            can_manage_group(event, access.membership(event, user))

        def handler(user, event):
            member = access.membership(event, user)
            group = (
                access.visible_groups(event, member, access.workspace(event, member))
                .select_for_update()
                .filter(pk=group_id)
                .first()
            )
            if not group:
                raise DomainError("NOT_FOUND", 404)
            if access.workspace(event, member) != "all" and group.author_id != member.pk:
                raise DomainError("ACCESS_DENIED", 403)
            d.match(request, group)
            if delete:
                items = list(CostItem.objects.select_for_update().filter(group=group).order_by("id"))
                for item in items:
                    item.group = None
                    d.save(item)
                    f.change(event, user, "cost_item", "updated", item, f.affected_members(item))
                f.change(event, user, "expense_group", "deleted", group, {group.author_id})
                group.delete()
                return Response({"ok": True})
            fields = parse(s.GroupPatch, request)
            if not fields:
                raise DomainError("VALIDATION_ERROR", 422)
            for name, value in fields.items():
                setattr(group, name, value)
            d.save(group)
            f.change(event, user, "expense_group", "updated", group, {group.author_id})
            return d.respond(projection(event, user).group(group), group)

        def replay(user, event, body):
            view = projection(event, user)
            group = access.visible_groups(event, view.member, view.scope).filter(pk=group_id).first()
            if not group:
                raise DomainError("NOT_FOUND", 404)
            return view.group(group)

        return mutate(
            request,
            "deleteExpenseGroup" if delete else "updateExpenseGroup",
            event_id,
            handler,
            guard,
            None if delete else replay,
        )

    @extend_schema(
        operation_id="updateExpenseGroup",
        parameters=[IDEM, MATCH],
        request=s.GroupPatch,
        responses={200: s.GroupDTO, **ERRORS},
    )
    def patch(self, request, event_id, group_id):
        return self.change(request, event_id, group_id, False)

    @extend_schema(
        operation_id="deleteExpenseGroup",
        parameters=[IDEM, MATCH],
        request=None,
        responses={200: AckSerializer, **ERRORS},
    )
    def delete(self, request, event_id, group_id):
        return self.change(request, event_id, group_id, True)


def cost_replay(user, event, body):
    item = access.read_cost(event, user, body["id"])
    return projection(event, user).cost(item)


class Costs(BaseView):
    @extend_schema(operation_id="listCostItems", parameters=[CURSOR], responses={200: s.CostList, **ERRORS})
    def get(self, request, event_id):
        _, event, member, scope = read(request, event_id)
        return Response(list_costs(request, Projection(event, member, scope)))

    @extend_schema(
        operation_id="createCostItem",
        parameters=[IDEM],
        request=s.CostCreate,
        responses={201: s.CostDTO, **ERRORS},
    )
    def post(self, request, event_id):
        def guard(user, event):
            access.require_workspace(event, access.membership(event, user))

        def handler(user, event):
            member = access.membership(event, user)
            values = parse(s.CostCreate, request)
            if values.pop("attachment_ids", []):
                raise DomainError("INVALID_UPLOAD_CONTEXT", 422)
            expense = values.pop("expense", None)
            access.writable(event, member, actual=expense is not None)
            if not access.can_create(event, member, actual=expense is not None):
                raise DomainError("ACCESS_DENIED", 403)
            item = CostItem.objects.create(event=event, author=member, **f.cost_fields(event, user, values))
            if expense:
                f.expense(item, user, member, expense)
            else:
                f.change(event, user, "cost_item", "created", item)
            return d.respond(projection(event, user).cost(item), item, status=201)

        return mutate(request, "createCostItem", event_id, handler, guard, cost_replay)


class CostDetail(BaseView):
    @extend_schema(operation_id="getCostItem", parameters=[SCOPE], responses={200: s.CostDTO, **ERRORS})
    def get(self, request, event_id, cost_id):
        user, event, _, _ = read(request, event_id, workspace=False)
        personal_only = request.query_params.get("scope") == "own"
        item = access.read_cost(event, user, cost_id, personal_only=personal_only)
        return d.respond(projection(event, user, personal_only).cost(item), item)

    def change(self, request, event_id, cost_id, delete):
        box = {}

        def guard(user, event):
            member = access.membership(event, user)
            if delete:
                # A tombstone permits replay with the same scope after deletion.
                item = CostItem.objects.select_for_update().filter(event=event, pk=cost_id).first()
                if not item or (access.workspace(event, member) != "all" and item.author_id != member.pk):
                    raise DomainError("NOT_FOUND", 404)
            else:
                item = access.read_cost(event, user, cost_id, lock=True, workspace_only=True)
            access.writable(event, member, actual=item.state == "paid")
            if not access.can_edit(item, member, actual=item.state == "paid"):
                raise DomainError("ACCESS_DENIED", 403)
            box["item"] = item

        def handler(user, event):
            from materials import services as media

            item = box["item"]
            d.match(request, item)
            if delete:
                if item.deleted or item.state != "planned":
                    raise DomainError("EXPENSE_STATE_CONFLICT", 409)
                item.deleted = True
                media.delete_cost(item)
            else:
                fields = f.cost_fields(event, user, parse(s.CostPatch, request))
                attachments = fields.pop("attachment_ids", [])
                if not fields and not attachments:
                    raise DomainError("VALIDATION_ERROR", 422)
                if item.state == "voided" or (item.state == "paid" and set(fields) - {"group_id", "note"}):
                    raise DomainError("EXPENSE_REVISION_REQUIRED", 409)
                for name, value in fields.items():
                    setattr(item, name, value)
                media.bind(event, user, "cost_item", item.pk, "cost_item", item.pk, attachments, 20)
            d.save(item)
            f.change(
                event, user, "cost_item", "deleted" if delete else "updated", item, f.affected_members(item)
            )
            return Response({"ok": True}) if delete else d.respond(projection(event, user).cost(item), item)

        return mutate(
            request,
            "deletePlannedCost" if delete else "updateCostItem",
            event_id,
            handler,
            guard,
            None if delete else cost_replay,
        )

    @extend_schema(
        operation_id="updateCostItem",
        parameters=[IDEM, MATCH],
        request=s.CostPatch,
        responses={200: s.CostDTO, **ERRORS},
    )
    def patch(self, request, event_id, cost_id):
        return self.change(request, event_id, cost_id, False)

    @extend_schema(
        operation_id="deletePlannedCost",
        parameters=[IDEM, MATCH],
        request=None,
        responses={200: AckSerializer, **ERRORS},
    )
    def delete(self, request, event_id, cost_id):
        return self.change(request, event_id, cost_id, True)


class Revisions(BaseView):
    @extend_schema(
        operation_id="listExpenseRevisions",
        parameters=[CURSOR, SCOPE],
        responses={200: s.RevisionList, **ERRORS},
    )
    def get(self, request, event_id, cost_id):
        user, event, _, _ = read(request, event_id, workspace=False)
        personal_only = request.query_params.get("scope") == "own"
        item = access.read_cost(event, user, cost_id, personal_only=personal_only)
        view = projection(event, user, personal_only)
        query = item.expense_revisions.select_related("item")
        if view.scope != "all" and (item.author_id != view.member.pk or view.personal_only):
            query = query.filter(Q(payer=view.member) | Q(shares__member=view.member)).distinct()
        return Response(
            pagination(
                request,
                query,
                view,
                "revisions:" + str(cost_id),
                lambda rev: view.expense(
                    rev, item.state == "paid" and rev.pk == item.active_expense_revision_id
                ),
            )
        )


def cost_action(operation, serializer):
    personal = operation in {"confirmExpensePayer", "approveExpenseShare"}

    @extend_schema(
        operation_id=operation,
        parameters=[IDEM, MATCH],
        request=serializer,
        responses={200: s.CostDTO, **ERRORS},
    )
    def post(self, request, event_id, cost_id, share_id=None):
        box = {}

        def guard(user, event):
            member = access.membership(event, user)
            item = access.read_cost(event, user, cost_id, lock=True, workspace_only=not personal)
            if not personal:
                access.writable(event, member, actual=True)
                if not access.can_edit(item, member, actual=True):
                    raise DomainError("ACCESS_DENIED", 403)
                if (
                    operation == "reviseExpense"
                    and item.state == "paid"
                    and not access.can_revise(item, member)
                ):
                    raise DomainError("ACCESS_DENIED", 403)
            box.update(item=item, member=member)

        def handler(user, event):
            item, member = box["item"], box["member"]
            values = parse(serializer, request)
            if personal and item.active_expense_revision_id != values["expense_revision_id"]:
                raise DomainError("REVISION_CHANGED", 409)
            if operation == "payCostItem":
                d.match(request, item)
                if item.state != "planned":
                    raise DomainError("EXPENSE_STATE_CONFLICT", 409)
                if not access.can_create(event, member, actual=True):
                    raise DomainError("ACCESS_DENIED", 403)
                f.expense(item, user, member, values)
            else:
                revision = f.active_revision(item)
                if operation == "reviseExpense":
                    d.match(request, item)
                    f.expense(item, user, member, values, revision)
                elif operation == "voidCostItem":
                    d.match(request, item)
                    f.void(item, user, revision, values["reason"])
                elif operation == "confirmExpensePayer":
                    f.match_expense(revision, values, revision.amount_cents)
                    if revision.payer_id != member.pk:
                        raise DomainError("ACCESS_DENIED", 403)
                    d.match(request, revision)
                    if revision.payer_state != "pending":
                        raise DomainError("EXPENSE_STATE_CONFLICT", 409)
                    access.lock_members(event, f.affected_members(item))
                    f.set_payer_approved(revision)
                    f.change(event, user, "cost_item", "payer_confirmed", item, f.affected_members(item))
                else:
                    share = (
                        ExpenseShare.objects.select_for_update()
                        .filter(pk=share_id, expense_revision=revision)
                        .first()
                    )
                    if not share or share.member_id != member.pk:
                        raise DomainError("NOT_FOUND", 404)
                    f.match_expense(revision, values, share.amount_cents)
                    d.match(request, share)
                    if revision.payer_state != "approved" or not share.amount_cents:
                        raise DomainError("EXPENSE_STATE_CONFLICT", 409)
                    decision = values["decision"]
                    if decision == "dispute" and not values.get("reason"):
                        raise DomainError("DISPUTE_REASON_REQUIRED", 422)
                    access.lock_members(event, {member.pk, revision.payer_id})
                    share.state = "approved" if decision == "approve" else "disputed"
                    share.decision_basis = "personal"
                    share.reason = values.get("reason", "")
                    d.save(share)
                    f.change(
                        event, user, "cost_item", "share_responded", item, {member.pk, revision.payer_id}
                    )
            return d.respond(projection(event, user).cost(item), item)

        return mutate(request, operation, event_id, handler, guard, cost_replay)

    return type(operation + "View", (BaseView,), {"post": post, "__module__": __name__})


class Transfers(BaseView):
    @extend_schema(
        operation_id="listTransfers", parameters=[CURSOR], responses={200: s.TransferList, **ERRORS}
    )
    def get(self, request, event_id):
        _, event, member, scope = read(request, event_id)
        return Response(list_transfers(request, Projection(event, member, scope)))

    @extend_schema(
        operation_id="createTransfer",
        request=s.TransferCreate,
        parameters=[IDEM],
        responses={201: s.TransferDTO, **ERRORS},
    )
    def post(self, request, event_id):
        def handler(user, event):
            member = access.personal(event, user)
            value = f.create_transfer(event, user, member, parse(s.TransferCreate, request))
            return d.respond(projection(event, user).transfer(value), value, status=201)

        return mutate(
            request,
            "createTransfer",
            event_id,
            handler,
            lambda user, event: access.personal(event, user),
            transfer_replay,
        )


def transfer_replay(user, event, body):
    value = access.read_transfer(event, user, body["id"])
    return projection(event, user).transfer(value)


class TransferDetail(BaseView):
    @extend_schema(operation_id="getTransfer", parameters=[SCOPE], responses={200: s.TransferDTO, **ERRORS})
    def get(self, request, event_id, transfer_id):
        user, event, _, _ = read(request, event_id, workspace=False)
        personal_only = request.query_params.get("scope") == "own"
        value = access.read_transfer(event, user, transfer_id, personal_only=personal_only)
        return d.respond(projection(event, user, personal_only).transfer(value), value)


def transfer_action(operation, serializer):
    @extend_schema(
        operation_id=operation,
        parameters=[IDEM, MATCH],
        request=serializer,
        responses={200: s.TransferDTO, **ERRORS},
    )
    def post(self, request, event_id, transfer_id):
        box = {}

        def guard(user, event):
            member = access.membership(event, user)
            value = access.read_transfer(event, user, transfer_id, lock=True)
            parties = (
                {value.sender_id}
                if operation in {"submitTransfer", "cancelTransfer"}
                else {value.receiver_id}
                if operation == "respondTransfer"
                else {value.sender_id, value.receiver_id}
            )
            if member.pk not in parties:
                raise DomainError("ACCESS_DENIED", 403)
            box.update(value=value, member=member)

        def handler(user, event):
            value, member = box["value"], box["member"]
            d.match(request, value)
            f.transfer_action(value, user, member, operation, parse(serializer, request))
            return d.respond(projection(event, user).transfer(value), value)

        return mutate(request, operation, event_id, handler, guard, transfer_replay)

    return type(operation + "View", (BaseView,), {"post": post, "__module__": __name__})


def snapshot_event(event_id):
    # Use the same Event lock as writers. The context exits before serialization
    # to the HTTP stream and includes policy, balances and pending operations.
    event = Event.objects.select_for_update().filter(pk=event_id).first()
    if not event:
        raise DomainError("NOT_FOUND", 404)
    return event


class Balances(BaseView):
    @extend_schema(operation_id="getBalances", responses={200: s.BalancesDTO, **ERRORS})
    def get(self, request, event_id):
        user = require_user(request, verified=True)
        with transaction.atomic():
            event = snapshot_event(event_id)
            member = access.membership(event, user)
            scope = access.require_workspace(event, member)
            return Response(Projection(event, member, scope).balances())


class Statements(BaseView):
    @extend_schema(
        operation_id="listMyFinanceStatements",
        parameters=[CURSOR],
        responses={200: s.StatementList, **ERRORS},
    )
    def get(self, request):
        user = require_user(request, verified=True)
        query = (
            Event.objects.exclude(lifecycle="deleting")
            .filter(
                Q(costitem__expense_revisions__payer__account=user)
                | Q(costitem__expense_revisions__shares__member__account=user)
                | Q(transfer__sender__account=user)
                | Q(transfer__receiver__account=user)
            )
            .distinct()
        )
        return Response(d.page(request, query, f"finance-statements:{user.pk}", statement_event))


def statement_event(event):
    return {"id": event.pk, "title": event.title}


class StatementDetail(BaseView):
    @extend_schema(
        operation_id="getMyFinanceStatement",
        parameters=[CURSOR, COLLECTION],
        responses={200: s.StatementDTO, **ERRORS},
    )
    def get(self, request, event_id):
        user = require_user(request, verified=True)
        with transaction.atomic():
            event = snapshot_event(event_id)
            member = access.membership(event, user)
            if (
                not access.prior_financial_fact(member)
                and not access.own_transfers(Transfer.objects.filter(event=event), member).exists()
            ):
                raise DomainError("NOT_FOUND", 404)
            view = Projection(event, member, "own", personal_only=True)
            # The same endpoint can page one collection while preserving its scope.
            page = request.query_params.get("collection", "costs")
            if page not in {"costs", "transfers"}:
                raise DomainError("VALIDATION_ERROR", 422)
            costs = (
                list_costs(request, view, personal=True)
                if page == "costs" or not request.query_params.get("cursor")
                else {"items": [], "next_cursor": None, "allowed_actions": []}
            )
            transfers = (
                list_transfers(request, view, personal=True)
                if page == "transfers" or not request.query_params.get("cursor")
                else {"items": [], "next_cursor": None, "allowed_actions": []}
            )
            return Response(
                {
                    "event": statement_event(event),
                    "balances": view.balances(),
                    "costs": costs,
                    "transfers": transfers,
                }
            )
