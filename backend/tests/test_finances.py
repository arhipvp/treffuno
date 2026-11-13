import uuid

import pytest
from django.utils import timezone
from rest_framework.test import APIClient
from test_discussion_races import actor, parallel
from test_discussions import base, data, set_policy
from test_events import another as another
from test_events import call, configure, join
from test_events import event as event

from accounts.models import Account
from events.models import EventAudit, Membership
from finances.arithmetic import recommendations, split_cents
from finances.models import CostItem, ExpenseRevision, Transfer, TransferCorrection
from realtime.access import visible
from realtime.models import RealtimeOutbox

pytestmark = pytest.mark.django_db


def ok(response, code=200):
    assert response.status_code == code, response.content
    return response.json()


def expense(payer, members, amount=3000):
    return {
        "payer_member_id": str(payer.pk),
        "amount_cents": amount,
        "occurred_on": "2026-11-13",
        "split": {"method": "equal", "shares": [{"member_id": str(row.pk)} for row in members]},
    }


def paid(logged, event, payer, members, amount=3000, **fields):
    return ok(
        call(
            logged,
            base(event) + "/costs",
            {"title": "Meal", "expense": expense(payer, members, amount), **fields},
        ),
        201,
    )


def update(client, path, item, payload, **kwargs):
    return call(client, path, payload, HTTP_IF_MATCH=item["etag"], **kwargs)


def respond(client, event, item, member, decision="approve", **kwargs):
    revision = item["expense"]
    share = next(row for row in revision["shares"] if row["member_id"] == str(member.pk))
    return update(
        client,
        base(event) + f"/costs/{item['id']}/shares/{share['id']}/respond",
        share,
        {
            "expense_revision_id": revision["id"],
            "amount_cents": share["amount_cents"],
            "decision": decision,
            **({"reason": "Synthetic dispute"} if decision == "dispute" else {}),
        },
        **kwargs,
    )


def balances(client, event):
    return {row["member_id"]: row["balance_cents"] for row in data(client, event, "/balances")["balances"]}


def transfer(sender, receiver, amount=1000, **fields):
    return {
        "receiver_member_id": str(receiver.pk),
        "sender_member_id": str(sender.pk),
        "occurred_on": "2026-11-13",
        "amount_cents": amount,
        **fields,
    }


@pytest.fixture
def ledger(logged, event, another):
    owner = Membership.objects.get(event=event, account=event.owner)
    people = [another(), another()]
    return owner, [(join(logged, event, user, client), client) for user, client in people]


@pytest.mark.parametrize(
    "method,amount,weights,expected",
    [
        ("equal", 1000, [{}, {}, {}], [334, 333, 333]),
        ("weights", 1001, [{"weight": 2}, {"weight": 1}], [667, 334]),
        (
            "percent",
            1001,
            [{"basis_points": 5000}, {"basis_points": 3000}, {"basis_points": 2000}],
            [501, 300, 200],
        ),
    ],
)
def test_finance_rounding_examples(method, amount, weights, expected):
    identifiers = [uuid.UUID(int=i + 1) for i in range(len(weights))]
    rows = [
        {"member_id": identifier, **values} for identifier, values in zip(identifiers, weights, strict=True)
    ]
    result = split_cents(amount, method, rows[::-1])
    assert [result[identifier] for identifier in identifiers] == expected


def test_exact_and_integer_validation_is_atomic(logged, event, ledger):
    owner, [(person, _), _] = ledger
    endpoint = base(event) + "/costs"
    payload = expense(owner, [owner, person], 1001)
    payload["split"]["method"] = "exact"
    for share in payload["split"]["shares"]:
        share["amount_cents"] = 500
    result = call(logged, endpoint, {"title": "Wrong sum", "expense": payload})
    assert result.status_code == 422 and result.json()["code"] == "SPLIT_TOTAL_MISMATCH"
    assert not CostItem.objects.exists()
    for invalid in [1.0, "1001", 100_000_001, -1]:
        assert (
            call(
                logged, endpoint, {"title": "Wrong amount", "expense": {**payload, "amount_cents": invalid}}
            ).status_code
            == 422
        )
    assert not ExpenseRevision.objects.exists()


def test_plans_groups_comments_and_event_revision(logged, event, ledger):
    owner, [(person, client), _] = ledger
    event.refresh_from_db()
    root = base(event)
    group = ok(call(logged, root + "/expense-groups", {"title": "Food"}), 201)
    item = ok(
        call(
            logged,
            root + "/costs",
            {"title": "Lunch", "group_id": group["id"], "estimated_amount_cents": 2500},
        ),
        201,
    )
    assert item["expense"] is None
    assert balances(logged, event) == {str(owner.pk): 0}
    comment = ok(
        call(
            client,
            root + "/comments",
            {"parent_type": "cost_item", "parent_id": item["id"], "body": "Synthetic finance comment"},
        ),
        201,
    )
    assert comment["parent_id"] == item["id"]
    assert visible(person.account, "comment", comment["id"], event.pk)
    event.policy["participant"]["finances.view"] = "own"
    set_policy(logged, event, event.policy)
    initial = event.revision
    assert client.get("/api/v1" + root + "/comments/" + comment["id"]).status_code == 404
    assert not visible(person.account, "comment", comment["id"], event.pk)
    assert not visible(person.account, "cost_item", item["id"], event.pk)
    item = ok(update(logged, root + f"/costs/{item['id']}/pay", item, expense(owner, [owner, person])))
    assert item["estimated_amount_cents"] == 2500 and item["expense"]["amount_cents"] == 3000
    assert update(logged, root + f"/costs/{item['id']}", item, {}, method="delete").status_code == 409
    ok(update(logged, root + f"/expense-groups/{group['id']}", group, {}, method="delete"))
    assert data(logged, event, f"/costs/{item['id']}")["group_id"] is None
    event.refresh_from_db()
    assert event.revision == initial
    assert "Synthetic finance comment" not in str(list(EventAudit.objects.values()))
    assert "Synthetic finance comment" not in str(list(RealtimeOutbox.objects.values()))
    event.delete()
    assert not CostItem.objects.exists()


def test_partial_approval_transfer_and_revision_f05_f07(logged, event, ledger):
    owner, [(b, second), (c, third)] = ledger
    root = base(event)
    a_id, b_id, c_id = map(lambda row: str(row.pk), (owner, b, c))
    item = paid(logged, event, owner, [owner, b, c])
    ok(respond(second, event, item, b))
    assert balances(logged, event) == {a_id: 1000, b_id: -1000, c_id: 0}
    ok(respond(third, event, item, c))
    full = {a_id: 2000, b_id: -1000, c_id: -1000}
    assert balances(logged, event) == full
    move = ok(call(second, root + "/transfers", transfer(b, owner)), 201)
    assert balances(logged, event) == full
    assert (
        update(third, root + f"/transfers/{move['id']}/respond", move, {"decision": "confirm"}).status_code
        == 403
    )
    ok(update(logged, root + f"/transfers/{move['id']}/respond", move, {"decision": "confirm"}))
    assert balances(logged, event) == {a_id: 1000, b_id: 0, c_id: -1000}
    corrected = ok(
        update(
            logged,
            root + f"/costs/{item['id']}/revisions",
            item,
            {**expense(owner, [owner, b, c], 2400), "reason": "Partial vendor refund"},
        )
    )
    assert balances(logged, event) == {a_id: -1000, b_id: 1000, c_id: 0}
    assert respond(second, event, item, b).status_code == 409
    ok(respond(second, event, corrected, b))
    ok(respond(third, event, corrected, c))
    assert balances(logged, event) == {a_id: 600, b_id: 200, c_id: -800}
    assert [
        (row["receiver_member_id"], row["amount_cents"])
        for row in data(logged, event, "/balances")["recommendations"]
    ] == [(a_id, 600), (b_id, 200)]
    history = data(logged, event, f"/costs/{item['id']}/revisions")["items"]
    assert len(history) == 2 and any(row["superseded"] and row["amount_cents"] == 3000 for row in history)
    ok(update(logged, root + f"/costs/{item['id']}/void", corrected, {"reason": "Full refund"}))
    assert balances(logged, event) == {a_id: -1000, b_id: 1000}
    assert Transfer.objects.get(pk=move["id"]).state == "confirmed"


def test_other_payer_policy_and_revoked_visibility(logged, event, ledger):
    owner, [(b, second), (c, third)] = ledger
    root = base(event)
    ok(configure(logged, event, share_policy="immediate"))
    key = str(uuid.uuid4())
    payload = {"title": "Payer confirmation", "expense": expense(b, [owner, b, c])}
    item = ok(call(logged, root + "/costs", payload, key=key), 201)
    revision = item["expense"]
    body = {"expense_revision_id": revision["id"], "amount_cents": revision["amount_cents"]}
    assert revision["payer_state"] == "pending" and sum(balances(logged, event).values()) == 0
    path = root + f"/costs/{item['id']}/payer-confirm"
    assert update(logged, path, revision, body).status_code == 403
    ok(configure(logged, event, share_policy="confirm"))
    value = ok(update(second, path, revision, body))["expense"]
    assert value["policy_snapshot"] == "immediate"
    assert {row["decision_basis"] for row in value["shares"]} == {"policy", "payer"}
    ok(respond(third, event, item | {"expense": value}, c, "dispute"))
    assert data(logged, event, "/balances")["incomplete"]
    event.policy["participant"]["finances.view"] = "none"
    event.policy["participant"]["finances.create"] = False
    set_policy(logged, event, event.policy)
    assert second.get("/api/v1" + root + "/costs").status_code == 403
    own = data(second, event, f"/costs/{item['id']}")["expense"]
    assert [row["member_id"] for row in own["shares"]] == [str(b.pk)]
    assert not visible(b.account, "cost_item", item["id"], event.pk)
    assert call(logged, root + "/costs", payload, key=key).status_code == 201
    statement = ok(second.get(f"/api/v1/me/finances/{event.pk}"))
    assert "finance_revision" not in statement["balances"] and len(statement["balances"]["balances"]) == 1


def test_personal_payer_review_ends_on_confirmation(logged, event, ledger):
    owner, [(payer, second), (other, third)] = ledger
    root = base(event)
    item = paid(logged, event, payer, [owner, payer, other])
    cost = root + f"/costs/{item['id']}"
    event.policy["participant"]["finances.view"] = "own"
    event.policy["participant"]["members.view"] = False
    event.policy["participant"]["tasks.assign"] = False
    set_policy(logged, event, event.policy)
    personal = data(second, event, f"/costs/{item['id']}")["expense"]
    assert len(personal["shares"]) == 3
    assert not any(row["member"]["name"] for row in personal["shares"] if not row["member"]["is_self"])
    assert len(data(third, event, f"/costs/{item['id']}")["expense"]["shares"]) == 1
    ok(call(second, root + "/leave", {}, obj=payer))
    statement = ok(second.get(f"/api/v1/me/finances/{event.pk}"))
    assert len(statement["costs"]["items"][0]["expense"]["shares"]) == 3
    decision = {"expense_revision_id": personal["id"], "amount_cents": personal["amount_cents"]}
    key = str(uuid.uuid4())
    assert (
        update(second, cost + "/payer-confirm", personal, decision | {"amount_cents": 1}).status_code == 409
    )
    for _ in range(2):
        result = ok(update(second, cost + "/payer-confirm", personal, decision, key=key))
        assert [share["member_id"] for share in result["expense"]["shares"]] == [str(payer.pk)]
    assert EventAudit.objects.filter(action="cost_item.payer_confirmed").count() == 1


def test_revision_requires_visible_distribution(logged, event, ledger):
    owner, [(payer, second), _] = ledger
    root = base(event)
    item = paid(second, event, payer, [owner, payer])
    event.policy["participant"]["finances.view"] = "own"
    set_policy(logged, event, event.policy)
    current = data(second, event, f"/costs/{item['id']}")
    assert "revise" not in current["allowed_actions"]
    assert (
        update(
            second,
            root + f"/costs/{item['id']}/revisions",
            current,
            {
                **expense(payer, [payer], 1500),
                "reason": "Incomplete projection",
            },
        ).status_code
        == 403
    )
    assert ExpenseRevision.objects.count() == 1


def test_exit_archival_and_transfer_corrections(logged, event, ledger):
    owner, [(b, second), (c, third)] = ledger
    root = base(event)
    ok(configure(logged, event, share_policy="immediate"))
    item = paid(logged, event, owner, [owner, b, c])
    ok(call(second, root + "/leave", {}, obj=b))
    assert second.get("/api/v1" + root).status_code == 404
    assert second.get("/api/v1" + root + "/costs").status_code in {403, 404}
    assert ok(second.get(f"/api/v1/me/finances/{event.pk}"))["costs"]["items"][0]["id"] == item["id"]
    assert call(logged, root + "/costs", {"title": "New", "expense": expense(owner, [b])}).status_code == 422
    revision = ok(
        update(
            logged,
            root + f"/costs/{item['id']}/revisions",
            item,
            {**expense(owner, [owner, b, c], 2400), "reason": "Same existing parties"},
        )
    )
    assert all(share["state"] == "approved" for share in revision["expense"]["shares"])
    assert call(logged, root + "/archive", {}, obj=event).status_code == 200
    assert (
        update(logged, root + f"/costs/{item['id']}/void", revision, {"reason": "Closed"}).status_code == 409
    )
    draft = ok(call(logged, root + "/transfers", transfer(b, owner, 850)), 201)
    path = root + f"/transfers/{draft['id']}"
    assert draft["state"] == "draft"
    assert update(logged, path + "/submit", draft, {}).status_code == 403
    assert update(second, path + "/submit", draft, {}).json()["code"] == "OVERPAYMENT_CONFIRMATION_REQUIRED"
    pending = ok(update(second, path + "/submit", draft, {"confirm_overpayment": True}))
    value = ok(update(logged, path + "/respond", pending, {"decision": "confirm"}))
    assert balances(logged, event)[str(b.pk)] == 50
    correction = ok(update(second, path + "/correction", value, {"reason": "Wrong transfer"}))
    assert (
        update(second, path + "/correction/respond", correction, {"decision": "confirm"}).status_code == 403
    )
    assert balances(logged, event)[str(b.pk)] == 50
    removed = ok(update(logged, path + "/correction/respond", correction, {"decision": "confirm"}))
    assert removed["state"] == "voided_by_correction" and balances(logged, event)[str(b.pk)] == -800
    assert TransferCorrection.objects.get().state == "confirmed"
    assert third.get("/api/v1" + path + "?scope=own").status_code == 404


def test_200_shares_on_1000_accounts(logged, event):
    owner = Membership.objects.get(event=event, account=event.owner)
    accounts = []
    for index in range(999):
        row = Account(
            nickname=f"ledger_{index}", display_name=f"Person {index}", email_verified_at=timezone.now()
        )
        row.set_email(f"ledger-{index}@example.invalid")
        row.set_unusable_password()
        accounts.append(row)
    Account.objects.bulk_create(accounts)
    members = Membership.objects.bulk_create(
        [Membership(event=event, account=row, state="accepted", rsvp="yes") for row in accounts[:199]]
    )
    assert Account.objects.count() == 1000 and len(members) == 199
    value = paid(logged, event, owner, [owner, *members], 100_000_000)
    assert len(value["expense"]["shares"]) == 200
    assert sum(share["amount_cents"] for share in value["expense"]["shares"]) == 100_000_000
    assert "@example.invalid" not in str(value)
    assert sum(balances(logged, event).values()) == 0


@pytest.mark.django_db(transaction=True)
def test_twenty_concurrent_confirmations_and_replay(logged, event, ledger):
    owner, [(b, second), (c, _)] = ledger
    item = paid(logged, event, owner, [owner, b, c])
    key = str(uuid.uuid4())
    responses = parallel(
        [lambda: respond(actor(second.cookies), event, item, b, key=key).status_code for _ in range(20)]
    )
    assert responses == [200] * 20
    assert balances(logged, event)[str(b.pk)] == -1000
    assert EventAudit.objects.filter(action="cost_item.share_responded").count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_revision_and_approval(logged, event, ledger):
    owner, [(b, second), (c, _)] = ledger
    item = paid(logged, event, owner, [owner, b, c])
    approval, revision = parallel(
        [
            lambda: respond(actor(second.cookies), event, item, b).status_code,
            lambda: (
                update(
                    actor(logged.cookies),
                    base(event) + f"/costs/{item['id']}/revisions",
                    item,
                    {**expense(owner, [owner, b, c], 2400), "reason": "Synthetic correction"},
                ).status_code
            ),
        ]
    )
    assert approval in {200, 409} and revision == 200
    current = data(logged, event, f"/costs/{item['id']}")
    assert (
        next(share for share in current["expense"]["shares"] if share["member_id"] == str(b.pk))["state"]
        == "pending"
    )
    assert sum(balances(logged, event).values()) == 0


def test_deterministic_recommendations_are_balanced():
    values = {uuid.UUID(int=i): value for i, value in enumerate([3, 3, -4, -2], 1)}
    result = recommendations(values)
    for row in result:
        values[row["sender_member_id"]] += row["amount_cents"]
        values[row["receiver_member_id"]] -= row["amount_cents"]
    assert not any(values.values())


def test_overpayment_uses_pair_balances_and_preserves_distinct_transfers(logged, event, ledger, another):
    owner, [(b, second), (c, _)] = ledger
    user, fourth = another()
    d = join(logged, event, user, fourth)
    root = base(event)
    ok(configure(logged, event, share_policy="immediate"))
    paid(logged, event, owner, [b], 800)
    paid(fourth, event, d, [c], 800)
    recommendation = next(
        row
        for row in data(second, event, "/balances")["recommendations"]
        if row["sender_member_id"] == str(b.pk)
    )
    receiver = d if recommendation["receiver_member_id"] == str(owner.pk) else owner
    result = call(second, root + "/transfers", transfer(b, receiver, 801))
    assert result.status_code == 422 and result.json()["code"] == "OVERPAYMENT_CONFIRMATION_REQUIRED"
    payload = transfer(b, receiver, 800)
    first = ok(call(second, root + "/transfers", payload), 201)
    duplicate = ok(call(second, root + "/transfers", payload), 201)
    assert first["id"] != duplicate["id"] and duplicate["has_pending_duplicate"]
    assert balances(logged, event)[str(b.pk)] == -800


def test_guest_cancelled_event_and_private_replay(logged, event, ledger):
    owner, [(b, second), (c, _)] = ledger
    root = base(event)
    guest = Membership.objects.create(event=event, state="accepted", guest_label="Guest")
    assert APIClient().get("/api/v1" + root + "/balances").status_code == 401
    assert (
        call(
            logged, root + "/costs", {"title": "Guest share", "expense": expense(owner, [guest])}
        ).status_code
        == 422
    )
    payload = {"title": "Own expense", "expense": expense(b, [b, c])}
    key = str(uuid.uuid4())
    value = ok(call(second, root + "/costs", payload, key=key), 201)
    assert len(value["expense"]["shares"]) == 2
    event.policy["participant"]["finances.view"] = "own"
    set_policy(logged, event, event.policy)
    replayed = ok(call(second, root + "/costs", payload, key=key), 201)
    assert [row["member_id"] for row in replayed["expense"]["shares"]] == [str(b.pk)]
    assert CostItem.objects.count() == 1
    ok(call(logged, root + "/cancel", {"reason": "Synthetic cancellation"}, obj=event))
    assert call(logged, root + "/costs", {"title": "New plan"}).status_code == 409
    assert call(second, root + "/costs", payload).status_code == 409
    incurred = paid(logged, event, owner, [owner, b])
    assert incurred["state"] == "paid"
    assert client_comments(second, event, incurred["id"]).status_code == 409


def client_comments(client, event, item_id):
    return call(
        client,
        base(event) + "/comments",
        {"parent_type": "cost_item", "parent_id": item_id, "body": "Closed discussion"},
    )


@pytest.mark.django_db(transaction=True)
def test_transfer_submission_and_correction_races(logged, event, ledger):
    owner, [(b, second), (c, _)] = ledger
    root = base(event)
    ok(configure(logged, event, share_policy="immediate"))
    paid(logged, event, owner, [owner, b, c])
    draft = ok(call(logged, root + "/transfers", transfer(b, owner)), 201)
    path = root + f"/transfers/{draft['id']}"
    key = str(uuid.uuid4())
    submitted = parallel(
        [
            lambda: update(actor(second.cookies), path + "/submit", draft, {}, key=key).status_code
            for _ in range(20)
        ]
    )
    assert submitted == [200] * 20 and Transfer.objects.count() == 1
    pending = data(logged, event, f"/transfers/{draft['id']}")
    confirmed = ok(update(logged, path + "/respond", pending, {"decision": "confirm"}))
    correction = ok(update(second, path + "/correction", confirmed, {"reason": "Duplicate record"}))
    results = parallel(
        [
            lambda: (
                update(
                    actor(logged.cookies),
                    path + "/correction/respond",
                    correction,
                    {
                        "decision": "confirm",
                    },
                ).status_code
            )
            for _ in range(8)
        ]
    )
    assert results.count(200) == 1 and results.count(409) == 7
    assert TransferCorrection.objects.get().state == "confirmed"
    assert balances(logged, event)[str(b.pk)] == -1000
