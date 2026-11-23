import hashlib
import json

from finances.models import CostItem, Transfer


def financial_integrity():
    records = []
    costs = CostItem.objects.filter(
        state="paid", active_expense_revision__payer_state="approved"
    ).select_related("active_expense_revision")
    expenses = 0
    for item in costs.order_by("pk"):
        revision = item.active_expense_revision
        shares = list(revision.shares.order_by("pk"))
        if sum(share.amount_cents for share in shares) != revision.amount_cents:
            raise ValueError("A restored expense allocation does not match its amount")
        records.append(
            [
                "expense",
                str(item.event_id),
                str(item.pk),
                str(revision.pk),
                str(revision.payer_id),
                revision.amount_cents,
                [
                    [str(share.pk), str(share.member_id), share.amount_cents]
                    for share in shares
                    if share.state == "approved"
                ],
            ]
        )
        expenses += 1
    transfers = 0
    for row in Transfer.objects.filter(state="confirmed").order_by("pk"):
        records.append(
            [
                "transfer",
                str(row.event_id),
                str(row.pk),
                str(row.sender_id),
                str(row.receiver_id),
                row.amount_cents,
            ]
        )
        transfers += 1
    return {
        "confirmed_expenses": expenses,
        "confirmed_transfers": transfers,
        "financial_hash": hashlib.sha256(json.dumps(records, separators=(",", ":")).encode()).hexdigest(),
    }
