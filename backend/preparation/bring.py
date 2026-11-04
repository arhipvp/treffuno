from decimal import Decimal

from django.utils import timezone

from accounts.http import DomainError
from events import services as d

from . import core as c
from .models import BringClaim, BringItem


def taken(item, excluding=None):
    rows = item.claims.filter(state__in=["committed", "fulfilled"])
    if excluding:
        rows = rows.exclude(pk=excluding)
    return sum(rows.values_list("quantity", flat=True), Decimal(0))


def create(event, user, values):
    item = BringItem(event=event, author=c.member(event, user), **values)
    c.integer_unit(item, item.required_quantity)
    item.save()
    c.change(event, user, "bring.created", item)
    return item


def update(item, user, values):
    if "unit" in values and values["unit"] != item.unit and item.claims.exists():
        raise DomainError("BRING_UNIT_FROZEN", 409)
    required = values.get("required_quantity", item.required_quantity)
    unit = values.get("unit", item.unit)
    if unit == "count" and required != required.to_integral_value():
        raise DomainError("COUNT_MUST_BE_INTEGER", 422)
    if required < taken(item):
        raise DomainError("BRING_BELOW_COMMITTED", 409)
    for key, value in values.items():
        setattr(item, key, value)
    d.save(item)
    c.change(item.event, user, "bring.updated", item)


def claim(item, user, values):
    membership = c.member(item.event, user)
    row = item.claims.select_for_update().filter(member=membership).first()
    c.lock_member(item.event, membership.pk)
    quantity, state, reason = values["quantity"], values["state"], values.get("reason", "")
    c.integer_unit(item, quantity)
    if row and row.state == "fulfilled" and (row.quantity != quantity or state != "fulfilled") and not reason:
        raise DomainError("FULFILLMENT_REASON_REQUIRED", 422)
    if taken(item, row.pk if row else None) + quantity > item.required_quantity:
        raise DomainError("BRING_REMAINDER_EXCEEDED", 409)
    if not row:
        row = BringClaim(item=item, member=membership)
    changed_fulfillment = row.state != state or row.quantity != quantity or not row.pk
    row.quantity, row.state = quantity, state
    if state == "fulfilled" and (changed_fulfillment or not row.fulfilled_at):
        row.fulfilled_by, row.fulfilled_at = user, timezone.now()
    elif state != "fulfilled":
        row.fulfilled_by, row.fulfilled_at = None, None
    if row._state.adding:
        row.save()
    else:
        d.save(row)
    c.change(
        item.event,
        user,
        "bring.claimed",
        item,
        reason,
        claim_id=str(row.pk),
        quantity=c.decimal(quantity),
        state=state,
    )


def release(item, row, user, reason):
    if row.member.account_id != user.pk:
        raise DomainError("ACCESS_DENIED", 403)
    if row.state != "committed":
        raise DomainError("BRING_CLAIM_STATE_CONFLICT", 409)
    row.state = "released"
    d.save(row)
    c.change(item.event, user, "bring.released", item, reason, claim_id=str(row.pk))


def fulfill(item, row, user, values):
    own = row.member.account_id == user.pk
    if not own and not (c.organizer(item.event, user) and c.rights(item.event, user).get("bring.manage")):
        raise DomainError("ACCESS_DENIED", 403)
    desired = values["fulfilled"]
    reason = values.get("reason", "")
    if row.state not in {"committed", "fulfilled"}:
        raise DomainError("BRING_CLAIM_STATE_CONFLICT", 409)
    if not desired and row.state == "fulfilled" and not reason:
        raise DomainError("FULFILLMENT_REASON_REQUIRED", 422)
    if desired:
        if row.state != "fulfilled":
            row.state, row.fulfilled_by, row.fulfilled_at = "fulfilled", user, timezone.now()
    else:
        row.state = "committed" if row.member.state == "accepted" else "released"
        row.fulfilled_by, row.fulfilled_at = None, None
    d.save(row)
    c.change(
        item.event, user, "bring.fulfillment_corrected", item, reason, claim_id=str(row.pk), fulfilled=desired
    )


def remove(item, user, reason):
    for row in item.claims.select_for_update().filter(state="committed").order_by("id"):
        row.state = "released"
        d.save(row)
    item.deleted = True
    d.save(item)
    c.change(item.event, user, "bring.deleted", item, reason)
