from django.db.models import F
from django.utils import timezone

from accounts.http import DomainError
from events import services as d
from events.models import EventAudit
from preparation import core as p
from preparation.models import Task
from realtime.events import record_finance

from . import access, arithmetic
from .models import ExpenseRevision, ExpenseShare, FinanceState, Transfer, TransferCorrection


def change(event, user, resource, action, target, members=()):
    from notifications.feed import financial

    state, _ = FinanceState.objects.get_or_create(event=event)
    FinanceState.objects.filter(pk=state.pk).update(revision=F("revision") + 1)
    EventAudit.objects.create(event=event, actor=user, action=f"{resource}.{action}", reference=target.pk)
    record_finance(event, resource, target.pk, members)
    financial(event, resource, target)


def cost_fields(event, user, values):
    fields = dict(values)
    if fields.get("group_id"):
        member = access.membership(event, user)
        groups = access.visible_groups(event, member, access.workspace(event, member)).filter(
            pk=fields["group_id"]
        )
        if not groups.exists():
            raise DomainError("NOT_FOUND", 404)
    if fields.get("task_id"):
        p.read(event, user, "tasks")
        if not Task.objects.filter(event=event, pk=fields["task_id"], deleted=False).exists():
            raise DomainError("NOT_FOUND", 404)
    return fields


def affected_members(item):
    return set(item.expense_revisions.values_list("payer_id", flat=True)) | set(
        ExpenseShare.objects.filter(expense_revision__item=item).values_list("member_id", flat=True)
    )


def active_revision(item):
    if item.state != "paid":
        raise DomainError("EXPENSE_STATE_CONFLICT", 409)
    return ExpenseRevision.objects.select_for_update().get(pk=item.active_expense_revision_id)


def set_payer_approved(revision):
    revision.payer_state = "approved"
    revision.payer_confirmed_at = timezone.now()
    d.save(revision)
    pending = revision.shares.filter(state="pending", amount_cents__gt=0)
    pending.filter(member_id=revision.payer_id).update(
        state="approved", decision_basis="payer", revision=F("revision") + 1, updated_at=timezone.now()
    )
    if revision.policy_snapshot == "immediate":
        pending.exclude(member_id=revision.payer_id).update(
            state="approved", decision_basis="policy", revision=F("revision") + 1, updated_at=timezone.now()
        )


def expense(item, user, member, values, previous=None):
    event = item.event
    payer_id = values["payer_member_id"]
    rights = d.permissions(event, member)
    if payer_id != member.pk and not rights.get("finances.record_for_other"):
        # A previous author's permission to edit their item cannot sign for another payer.
        raise DomainError("ACCESS_DENIED", 403)
    method = values["split"]["method"]
    shares = values["split"]["shares"]
    amounts = arithmetic.split_cents(values["amount_cents"], method, shares)
    retained = set()
    if previous:
        retained = set(previous.shares.filter(member_id__in=amounts).values_list("member_id", flat=True))
        if payer_id == previous.payer_id:
            retained.add(payer_id)
    parties = access.settled_parties(event, {payer_id, *amounts}, retained)
    # Retention applies to the same financial role on the previous revision.
    if parties[payer_id].state != "accepted" and (not previous or previous.payer_id != payer_id):
        raise DomainError("FINANCIAL_MEMBER_UNAVAILABLE", 422)
    if previous and previous.payer_id in amounts and parties[previous.payer_id].state != "accepted":
        if not previous.shares.filter(member_id=previous.payer_id).exists():
            raise DomainError("FINANCIAL_MEMBER_UNAVAILABLE", 422)
    title = values.get("title", item.title)
    revision = ExpenseRevision.objects.create(
        item=item,
        number=previous.number + 1 if previous else 1,
        title=title,
        payer_id=payer_id,
        amount_cents=values["amount_cents"],
        method=method,
        occurred_on=values["occurred_on"],
        policy_snapshot=event.share_policy,
        reason=values.get("reason", ""),
        created_by=user,
    )
    ExpenseShare.objects.bulk_create(
        ExpenseShare(
            expense_revision=revision,
            member_id=share["member_id"],
            amount_cents=amounts[share["member_id"]],
            input_weight=share.get("weight"),
            basis_points=share.get("basis_points"),
            state="pending" if amounts[share["member_id"]] else "approved",
            decision_basis="" if amounts[share["member_id"]] else "zero",
        )
        for share in shares
    )
    if payer_id == member.pk:
        set_payer_approved(revision)
    if previous:
        previous.superseded_at = timezone.now()
        previous.save(update_fields=["superseded_at"])
    item.title = title
    item.active_expense_revision = revision
    item.state = "paid"
    d.save(item)
    change(event, user, "cost_item", "revised" if previous else "paid", item, affected_members(item))


def void(item, user, previous, reason):
    access.lock_members(item.event, affected_members(item))
    previous.superseded_at = timezone.now()
    previous.save(update_fields=["superseded_at"])
    item.active_expense_revision = ExpenseRevision.objects.create(
        item=item,
        number=previous.number + 1,
        title=item.title,
        payer_id=previous.payer_id,
        amount_cents=0,
        method=previous.method,
        occurred_on=previous.occurred_on,
        policy_snapshot=previous.policy_snapshot,
        payer_state="approved",
        reason=reason,
        created_by=user,
        is_void=True,
    )
    item.state = "voided"
    d.save(item)
    change(item.event, user, "cost_item", "voided", item, affected_members(item))


def match_expense(revision, values, amount):
    if revision.pk != values["expense_revision_id"] or amount != values["amount_cents"]:
        raise DomainError("REVISION_CHANGED", 409)


def snapshot(event):
    shares = ExpenseShare.objects.filter(
        expense_revision__item__event=event,
        expense_revision_id=F("expense_revision__item__active_expense_revision_id"),
        expense_revision__item__state="paid",
    ).values_list(
        "expense_revision__payer_id", "member_id", "amount_cents", "state", "expense_revision__payer_state"
    )
    transfers = Transfer.objects.filter(event=event, state="confirmed").values_list(
        "sender_id", "receiver_id", "amount_cents"
    )
    return arithmetic.compute(shares, transfers)


def check_overpayment(transfer, confirmed):
    balances, _ = snapshot(transfer.event)
    limit = max(0, min(-balances[transfer.sender_id], balances[transfer.receiver_id]))
    if transfer.amount_cents > limit and not confirmed:
        raise DomainError("OVERPAYMENT_CONFIRMATION_REQUIRED", 422)
    transfer.confirm_overpayment = confirmed
    transfer.has_pending_duplicate = (
        Transfer.objects.filter(
            event=transfer.event,
            sender_id=transfer.sender_id,
            receiver_id=transfer.receiver_id,
            state="pending",
        )
        .exclude(pk=transfer.pk)
        .exists()
    )


def create_transfer(event, user, member, values):
    sender_id = values.get("sender_member_id", member.pk)
    receiver_id = values["receiver_member_id"]
    if sender_id == receiver_id:
        raise DomainError("TRANSFER_PARTIES_MUST_DIFFER", 422)
    for_other = sender_id != member.pk
    if for_other and not (
        access.organizer(event, member)
        and event.modules.get("finances")
        and access.workspace(event, member) != "none"
        and d.permissions(event, member).get("finances.record_for_other")
    ):
        raise DomainError("ACCESS_DENIED", 403)
    access.transfer_parties(event, {sender_id, receiver_id})
    value = Transfer(
        event=event,
        sender_id=sender_id,
        receiver_id=receiver_id,
        amount_cents=values["amount_cents"],
        occurred_on=values["occurred_on"],
        note=values["note"],
        state="draft" if for_other else "pending",
    )
    if not for_other:
        check_overpayment(value, values["confirm_overpayment"])
    value.save()
    change(event, user, "transfer", "created", value, {sender_id, receiver_id})
    return value


def transfer_action(transfer, user, member, operation, values):
    event = transfer.event
    sender = member.pk == transfer.sender_id
    receiver = member.pk == transfer.receiver_id
    parties = {transfer.sender_id, transfer.receiver_id}
    if operation == "submitTransfer" and sender and transfer.state == "draft":
        access.transfer_parties(event, parties)
        check_overpayment(transfer, values["confirm_overpayment"])
        transfer.state = "pending"
    elif operation == "respondTransfer" and receiver and transfer.state == "pending":
        access.lock_members(event, parties)
        transfer.state = "confirmed" if values["decision"] == "confirm" else "rejected"
        transfer.response_reason = values["reason"]
    elif operation == "cancelTransfer" and sender and transfer.state in {"draft", "pending"}:
        access.lock_members(event, parties)
        transfer.state = "cancelled"
    elif (
        operation == "requestTransferCorrection"
        and (sender or receiver)
        and transfer.state == "confirmed"
        and transfer.sender.account_id
        and transfer.receiver.account_id
    ):
        if transfer.corrections.filter(state="pending").exists():
            raise DomainError("CORRECTION_ALREADY_PENDING", 409)
        access.lock_members(event, parties)
        TransferCorrection.objects.create(transfer=transfer, requested_by=member, reason=values["reason"])
    elif operation == "respondTransferCorrection" and (sender or receiver) and transfer.state == "confirmed":
        correction = transfer.corrections.select_for_update().filter(state="pending").first()
        if not correction:
            raise DomainError("TRANSFER_STATE_CONFLICT", 409)
        if correction.requested_by_id == member.pk:
            raise DomainError("ACCESS_DENIED", 403)
        access.lock_members(event, parties)
        correction.responded_by = member
        correction.response_reason = values["reason"]
        correction.state = "confirmed" if values["decision"] == "confirm" else "rejected"
        d.save(correction)
        if correction.state == "confirmed":
            transfer.state = "voided_by_correction"
    else:
        raise DomainError("TRANSFER_STATE_CONFLICT", 409)
    d.save(transfer)
    change(event, user, "transfer", operation, transfer, parties)
