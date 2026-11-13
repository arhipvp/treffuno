from django.db.models import Q

from accounts.http import DomainError
from events import services as d
from events.models import Membership

from .models import CostItem, ExpenseGroup, ExpenseRevision, ExpenseShare, Transfer


def membership(event, user):
    member = d.member_for(event, user)
    if event.lifecycle == "deleting" or not member:
        raise DomainError("NOT_FOUND", 404)
    return member


def organizer(event, member):
    return member.state == "accepted" and d.role(event, member) in {"owner", "coorganizer"}


def workspace(event, member):
    rights = d.permissions(event, member)
    if not rights.get("event.view") or (not event.modules.get("finances") and not organizer(event, member)):
        return "none"
    return rights.get("finances.view", "none")


def require_workspace(event, member):
    scope = workspace(event, member)
    if scope == "none":
        raise DomainError("ACCESS_DENIED", 403)
    return scope


def prior_financial_fact(member):
    return (
        ExpenseRevision.objects.filter(payer=member).exists()
        or ExpenseShare.objects.filter(member=member).exists()
        or Transfer.objects.filter(Q(sender=member) | Q(receiver=member)).exclude(state="draft").exists()
    )


def personal(event, user):
    member = membership(event, user)
    if not prior_financial_fact(member) and workspace(event, member) == "none":
        raise DomainError("NOT_FOUND", 404)
    return member


def can_write(event, member, actual=False):
    if workspace(event, member) == "none" or not event.modules.get("finances"):
        return False
    if event.lifecycle == "cancelled":
        return actual and organizer(event, member)
    return event.lifecycle in {"draft", "planning", "completed"}


def writable(event, member, actual=False):
    require_workspace(event, member)
    if not can_write(event, member, actual):
        code = "MODULE_DISABLED" if not event.modules.get("finances") else "EVENT_READ_ONLY"
        raise DomainError(code, 409)


def can_create(event, member, actual=False):
    return can_write(event, member, actual) and d.permissions(event, member).get("finances.create")


def can_edit(item, member, actual=False):
    if not can_write(item.event, member, actual):
        return False
    return (
        item.author_id == member.pk
        or d.permissions(item.event, member).get("finances.edit.any")
        or (actual and item.active_expense_revision_id and item.active_expense_revision.payer_id == member.pk)
    )


def can_revise(item, member):
    return can_edit(item, member, actual=True) and (
        workspace(item.event, member) == "all"
        or not item.active_expense_revision.shares.exclude(member=member).exists()
    )


def own_costs(query, member, include_authored=True):
    related = Q(expense_revisions__payer=member) | Q(expense_revisions__shares__member=member)
    if include_authored:
        related |= Q(author=member)
    return query.filter(related).distinct()


def cost_query(event, member, scope):
    query = CostItem.objects.filter(event=event, deleted=False).select_related(
        "event", "group", "active_expense_revision__payer__account", "task"
    )
    return query if scope == "all" else own_costs(query, member)


def visible_groups(event, member, scope):
    query = ExpenseGroup.objects.filter(event=event)
    if scope == "all":
        return query
    current = CostItem.objects.filter(event=event, deleted=False).filter(
        Q(author=member)
        | Q(active_expense_revision__payer=member)
        | Q(active_expense_revision__shares__member=member)
    )
    return query.filter(Q(pk__in=current.values("group_id")) | Q(author=member))


def related_to_current_cost(item, member):
    active = item.active_expense_revision
    return item.author_id == member.pk or (
        active is not None and (active.payer_id == member.pk or active.shares.filter(member=member).exists())
    )


def read_cost(event, user, identifier, lock=False, workspace_only=False, personal_only=False):
    member = membership(event, user)
    scope = workspace(event, member)
    if workspace_only:
        require_workspace(event, member)
    if personal_only:
        scope = "none"
    query = CostItem.objects.filter(event=event, pk=identifier, deleted=False)
    if lock:
        query = query.select_for_update()
    item = query.first()
    if not item or (
        scope != "all"
        and not own_costs(
            CostItem.objects.filter(pk=item.pk, deleted=False), member, include_authored=scope != "none"
        ).exists()
    ):
        raise DomainError("NOT_FOUND", 404)
    if scope == "none" and item.state == "planned":
        raise DomainError("NOT_FOUND", 404)
    if workspace_only and scope == "own" and not related_to_current_cost(item, member):
        raise DomainError("NOT_FOUND", 404)
    return item


def settled_parties(event, identifiers, retained=()):
    rows = list(
        Membership.objects.select_for_update(of=("self",))
        .select_related("account")
        .filter(
            event=event,
            pk__in=identifiers,
            account__is_active=True,
            account__state="active",
            account__email_verified_at__isnull=False,
        )
        .order_by("id")
    )
    if len(rows) != len(set(identifiers)) or any(
        row.state != "accepted" and row.pk not in retained for row in rows
    ):
        raise DomainError("FINANCIAL_MEMBER_UNAVAILABLE", 422)
    return {row.pk: row for row in rows}


def lock_members(event, identifiers):
    list(
        Membership.objects.select_for_update()
        .filter(event=event, pk__in=identifiers)
        .order_by("id")
        .values_list("id", flat=True)
    )


def transfer_parties(event, identifiers):
    # Former parties may settle an existing financial relationship with the event.
    rows = settled_parties(event, identifiers, identifiers)
    if any(not prior_financial_fact(row) for row in rows.values()):
        raise DomainError("FINANCIAL_MEMBER_UNAVAILABLE", 422)
    return rows


def own_transfers(query, member):
    return query.filter(Q(sender=member) | Q(receiver=member))


def read_transfer(event, user, identifier, lock=False, personal_only=False):
    member = membership(event, user)
    query = Transfer.objects.filter(event=event, pk=identifier)
    if personal_only or workspace(event, member) != "all":
        query = own_transfers(query, member)
    if lock:
        query = query.select_for_update()
    value = query.first()
    if not value:
        raise DomainError("NOT_FOUND", 404)
    return value
