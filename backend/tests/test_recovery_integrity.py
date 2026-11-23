from datetime import date

import pytest

from accounts.models import Account
from data_rights.integrity import financial_integrity
from events.models import Event, Membership
from finances.models import CostItem, ExpenseRevision, ExpenseShare, Transfer

pytestmark = pytest.mark.django_db


def test_recovery_fingerprint_survives_personal_erasure_but_detects_financial_changes():
    owner = Account.objects.create_user("owner@example.invalid", nickname="integrity_owner")
    other = Account.objects.create_user("other@example.invalid", nickname="integrity_other")
    event = Event.objects.create(owner=owner, title="Synthetic financial recovery")
    payer = Membership.objects.create(event=event, account=owner, state="accepted", rsvp="yes")
    member = Membership.objects.create(event=event, account=other, state="accepted", rsvp="yes")
    item = CostItem.objects.create(event=event, title="Synthetic picnic", state="paid")
    revision = ExpenseRevision.objects.create(
        item=item,
        number=1,
        title=item.title,
        payer=payer,
        amount_cents=100,
        method="equal",
        occurred_on=date(2026, 11, 23),
        policy_snapshot="confirm",
        payer_state="approved",
    )
    item.active_expense_revision = revision
    item.save()
    for person in (payer, member):
        ExpenseShare.objects.create(
            expense_revision=revision, member=person, amount_cents=50, state="approved"
        )
    transfer = Transfer.objects.create(
        event=event,
        sender=member,
        receiver=payer,
        amount_cents=20,
        occurred_on=date(2026, 11, 23),
        state="confirmed",
    )
    before = financial_integrity()
    assert before["confirmed_expenses"] == before["confirmed_transfers"] == 1
    member.account = None
    member.state = "removed"
    member.save()
    other.delete()
    item.note = "Descriptive correction"
    item.save()
    assert financial_integrity() == before
    transfer.amount_cents = 21
    transfer.save()
    assert financial_integrity()["financial_hash"] != before["financial_hash"]
    revision.amount_cents = 101
    revision.save()
    with pytest.raises(ValueError, match="does not match"):
        financial_integrity()
