import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.db import close_old_connections
from django.utils import timezone
from rest_framework.test import APIClient
from test_events import another as another
from test_events import call, configure, join
from test_events import event as event

from accounts.models import Account
from events import services as d
from events.models import Event, EventOutbox, Membership
from events.tasks import maintain_events
from preparation import core as c
from preparation.models import BringClaim, BringItem, Poll, PollBallot, ProgramItem, Task, TaskAssignment

pytestmark = pytest.mark.django_db


def path(event, resource, item=None, action=""):
    return f"/events/{event.pk}/{resource}" + (f"/{item.pk}" if item else "") + action


def make(logged, event, resource, **values):
    response = call(logged, path(event, resource), values)
    assert response.status_code == 201, response.content
    model = {"program": ProgramItem, "tasks": Task, "polls": Poll, "bring": BringItem}[resource]
    return model.objects.get(pk=response.json()["id"])


def make_poll(logged, event, **values):
    return make(
        logged,
        event,
        "polls",
        question="Choose",
        kind="custom",
        mode="single",
        options=[{"label": "One"}, {"label": "Two"}],
        **values,
    )


def get(client, event, resource, item):
    response = client.get("/api/v1" + path(event, resource, item))
    assert response.status_code == 200, response.content
    return response.json()


def vote(client, event, item, ids):
    body = get(client, event, "polls", item)
    return call(
        client,
        path(event, "polls", item, "/vote"),
        {"option_ids": ids},
        method="put",
        HTTP_IF_MATCH=body["my_vote_etag"],
    )


def claim(client, event, item, quantity="1.000", state="committed", **extra):
    body = get(client, event, "bring", item)
    return call(
        client,
        path(event, "bring", item, "/claim"),
        {"quantity": quantity, "state": state, **extra},
        method="put",
        HTTP_IF_MATCH=body["my_claim_etag"],
    )


def test_program_crud_order_and_overlap(logged, event):
    a = make(
        logged,
        event,
        "program",
        title="First",
        starts_local="2027-05-02T13:00",
        ends_local="2027-05-02T14:00",
    )
    b = make(logged, event, "program", title="Second", starts_local="2027-05-02T13:30")
    assert str(b.pk) in get(logged, event, "program", a)["overlaps"]
    collection = logged.get("/api/v1" + path(event, "program")).json()
    response = call(
        logged,
        path(event, "program") + "/reorder",
        {"ids": [str(b.pk), str(a.pk)]},
        HTTP_IF_MATCH=collection["collection_etag"],
    )
    assert response.status_code == 200 and response.json()["items"][0]["id"] == str(b.pk)
    assert (
        call(logged, path(event, "program", a), {"description": "Revised"}, method="patch", obj=a).status_code
        == 200
    )
    assert (
        call(logged, path(event, "program", b), {"reason": "Removed"}, method="delete", obj=b).status_code
        == 200
    )
    assert get(logged, event, "program", b)["deleted"]


@pytest.mark.parametrize(
    "local,code", [("2027-03-28T02:30", "LOCAL_TIME_INVALID"), ("2027-10-31T02:30", "LOCAL_TIME_AMBIGUOUS")]
)
def test_preparation_dst(logged, event, local, code):
    assert (
        call(logged, path(event, "program"), {"title": "DST", "starts_local": local}).json()["code"] == code
    )
    assert call(logged, path(event, "tasks"), {"title": "DST", "due_local": local}).json()["code"] == code
    if code == "LOCAL_TIME_AMBIGUOUS":
        first = make(logged, event, "program", title="Earlier", starts_local=local, starts_fold=0)
        second = make(logged, event, "program", title="Later", starts_local=local, starts_fold=1)
        assert second.starts_at - first.starts_at == timedelta(hours=1)


def test_atomic_reschedule_and_default_keeps_program(logged, event):
    item = make(logged, event, "program", title="Unmoved", starts_local="2027-03-27T02:30")
    before = item.starts_at
    assert (
        call(
            logged,
            path(event, "").rstrip("/"),
            {"starts_local": "2027-03-28T12:00"},
            method="patch",
            obj=event,
        ).status_code
        == 200
    )
    item.refresh_from_db()
    assert item.starts_at == before
    body = {
        "event": {"starts_local": "2027-03-29T12:00"},
        "program_etag": c.order_tag(event),
        "program_items": [
            {
                "id": str(item.pk),
                "revision": item.revision,
                "starts_local": "2027-03-28T02:30",
                "ends_local": None,
            }
        ],
    }
    response = call(logged, path(event, "reschedule"), body, obj=event)
    assert response.status_code == 422
    event.refresh_from_db()
    assert event.starts_at.astimezone(timezone.get_fixed_timezone(120)).day == 28
    body["program_items"][0]["starts_local"] = "2027-03-29T02:30"
    assert call(logged, path(event, "reschedule"), body, obj=event).status_code == 200
    item.refresh_from_db()
    assert item.starts_at != before


def test_task_proposal_accept_direct_decline_and_reopen(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    item = make(logged, event, "tasks", title="Set the table", group_label="Food", priority="high")
    assert (
        call(
            logged, path(event, "tasks", item, "/assignment"), {"member_id": str(member.pk)}, obj=item
        ).json()["assignment_state"]
        == "proposed"
    )
    assert (
        call(
            client, path(event, "tasks", item, "/assignment/respond"), {"decision": "accept"}, obj=item
        ).status_code
        == 200
    )
    assert call(client, path(event, "tasks", item), {"state": "done"}, method="patch", obj=item).json()[
        "completed_by"
    ] == str(other.pk)
    assert (
        call(logged, path(event, "tasks", item), {"state": "open"}, method="patch", obj=item).status_code
        == 409
    )
    assert (
        call(logged, path(event, "tasks", item, "/reopen"), {"reason": "Correction"}, obj=item).json()[
            "state"
        ]
        == "open"
    )
    assert (
        call(
            client, path(event, "tasks", item, "/assignment/release"), {"reason": "Cannot help"}, obj=item
        ).status_code
        == 200
    )
    assert (
        call(
            logged, path(event, "tasks", item), {"assignment_mode": "direct"}, method="patch", obj=item
        ).status_code
        == 200
    )
    assert (
        call(
            logged, path(event, "tasks", item, "/assignment"), {"member_id": str(member.pk)}, obj=item
        ).json()["assignment_state"]
        == "accepted"
    )
    assert (
        call(
            client, path(event, "tasks", item, "/assignment/release"), {"reason": "Decline direct"}, obj=item
        ).status_code
        == 200
    )
    assert call(client, path(event, "tasks", item, "/claim"), obj=item).status_code == 200
    assert call(
        logged, path(event, "tasks", item), {"reason": "Cancelled"}, method="delete", obj=item
    ).json()["deleted"]
    assert not item.assignments.filter(state__in=c.ACTIVE_ASSIGNMENTS).exists()


def test_task_author_and_responsible_have_distinct_rights(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    event.policy["participant"].update({"tasks.edit.any": False, "tasks.assign": False})
    event.save()
    item = make(logged, event, "tasks", title="Owner task")
    assert (
        call(client, path(event, "tasks", item), {"title": "Denied"}, method="patch", obj=item).status_code
        == 403
    )
    assert (
        call(
            logged, path(event, "tasks", item, "/assignment"), {"member_id": str(member.pk)}, obj=item
        ).status_code
        == 200
    )
    assert (
        call(
            client, path(event, "tasks", item, "/assignment/respond"), {"decision": "accept"}, obj=item
        ).status_code
        == 200
    )
    assert (
        call(
            client, path(event, "tasks", item), {"state": "in_progress"}, method="patch", obj=item
        ).status_code
        == 200
    )
    mine = make(client, event, "tasks", title="My task")
    assert (
        call(
            client, path(event, "tasks", mine), {"title": "My revision"}, method="patch", obj=mine
        ).status_code
        == 200
    )
    assert (
        call(
            client, path(event, "tasks", mine), {"assignment_mode": "direct"}, method="patch", obj=mine
        ).status_code
        == 403
    )


def test_poll_freeze_even_after_withdraw_and_immutable_decision(logged, event):
    item = make_poll(logged, event)
    assert call(logged, path(event, "polls", item, "/open"), obj=item).status_code == 200
    oid = str(item.options.first().pk)
    assert vote(logged, event, item, [oid]).status_code == 200
    assert vote(logged, event, item, []).status_code == 200
    assert (
        call(
            logged, path(event, "polls", item), {"question": "Changed meaning"}, method="patch", obj=item
        ).status_code
        == 409
    )
    deadline = (timezone.now() + timedelta(hours=1)).isoformat()
    assert (
        call(
            logged, path(event, "polls", item), {"closes_at": deadline}, method="patch", obj=item
        ).status_code
        == 200
    )
    assert call(logged, path(event, "polls", item, "/close"), obj=item).json()["decision_status"] == "pending"
    assert (
        call(logged, path(event, "polls", item, "/decision"), {"selected_option_id": oid}, obj=item).json()[
            "decision_status"
        ]
        == "decided"
    )
    assert (
        call(
            logged, path(event, "polls", item, "/decision"), {"decision_note": "Different"}, obj=item
        ).status_code
        == 409
    )
    assert (
        call(logged, path(event, "polls", item, "/apply"), {"event_etag": d.tag(event)}, obj=item).status_code
        == 409
    )


def test_poll_deadline_snapshot_and_outside_decision(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    item = make_poll(logged, event)
    call(logged, path(event, "polls", item, "/open"), obj=item)
    oid = str(item.options.first().pk)
    assert vote(client, event, item, [oid]).status_code == 200
    Poll.objects.filter(pk=item.pk).update(closes_at=timezone.now() - timedelta(seconds=1))
    assert vote(client, event, item, []).status_code == 409
    # GET fixes due closure; no winner is selected. Closed snapshots survive departure.
    body = get(logged, event, "polls", item)
    assert body["state"] == "closed" and body["decision_status"] == "pending"
    snapshot = Poll.objects.get(pk=item.pk).result_snapshot
    assert call(client, path(event, "leave"), {}, obj=member).status_code == 200
    item.refresh_from_db()
    assert item.result_snapshot == snapshot
    assert get(logged, event, "polls", item)["votes"][0]["former"]
    note = "x" * 2000
    assert (
        call(logged, path(event, "polls", item, "/decision"), {"decision_note": note}, obj=item).status_code
        == 200
    )
    item.refresh_from_db()
    assert item.decision_note == note
    from preparation.models import PreparationChange

    assert (
        PreparationChange.objects.get(object_id=item.pk, action="poll.decided").facts["decision_note"] == note
    )


def test_date_and_location_apply_are_explicit(logged, event):
    item = make(
        logged,
        event,
        "polls",
        question="When?",
        kind="date",
        mode="single",
        options=[
            {
                "label": "May",
                "starts_local": "2027-05-02T12:00",
                "ends_local": "2027-05-02T14:00",
                "timezone": "Europe/Berlin",
            },
            {"label": "June", "starts_local": "2027-06-02T12:00"},
        ],
    )
    call(logged, path(event, "polls", item, "/open"), obj=item)
    call(
        logged,
        path(event, "polls", item, "/close"),
        {"selected_option_id": str(item.options.first().pk)},
        obj=item,
    )
    event.refresh_from_db()
    assert event.starts_at is None
    assert (
        call(logged, path(event, "polls", item, "/apply"), {"event_etag": '"stale"'}, obj=item).status_code
        == 409
    )
    result = call(logged, path(event, "polls", item, "/apply"), {"event_etag": d.tag(event)}, obj=item)
    assert result.status_code == 200 and result.json()["starts_at"] is not None
    place = make(
        logged,
        event,
        "polls",
        question="Where?",
        kind="location",
        mode="multiple",
        options=[{"label": "Park"}, {"label": "Garden"}],
    )
    call(logged, path(event, "polls", place, "/open"), obj=place)
    call(
        logged,
        path(event, "polls", place, "/close"),
        {"selected_option_id": str(place.options.order_by("sort_key").first().pk)},
        obj=place,
    )
    event.refresh_from_db()
    result = call(logged, path(event, "polls", place, "/apply"), {"event_etag": d.tag(event)}, obj=place)
    assert result.status_code == 200 and result.json()["venue"] == "Park"
    assert result.json()["online_url"] == "https://private.invalid/room"


def test_bring_decimal_fulfillment_correction_and_tombstone(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    item = make(logged, event, "bring", title="Juice", unit="litre", required_quantity="1.200")
    assert claim(client, event, item, "0.100").status_code == 200
    assert claim(logged, event, item, "1.100").json()["remaining_quantity"] == "0.000"
    assert claim(client, event, item, "0.101").status_code == 409
    row = BringClaim.objects.get(item=item, member=member)
    url = path(event, "bring", item, f"/claims/{row.pk}/fulfillment")
    assert call(logged, url, {"fulfilled": True}, obj=row).status_code == 200
    row.refresh_from_db()
    assert row.fulfilled_by_id == event.owner_id
    assert call(client, url, {"fulfilled": False}, obj=row).status_code == 422
    assert call(client, url, {"fulfilled": False, "reason": "Correction"}, obj=row).status_code == 200
    assert (
        call(logged, path(event, "bring", item), {"unit": "bottle"}, method="patch", obj=item).status_code
        == 409
    )
    assert (
        call(
            logged, path(event, "bring", item), {"required_quantity": "0.500"}, method="patch", obj=item
        ).status_code
        == 409
    )
    assert claim(client, event, item, "0.100", "fulfilled").status_code == 200
    assert (
        call(
            logged, path(event, "bring", item), {"reason": "No more needed"}, method="delete", obj=item
        ).status_code
        == 200
    )
    assert get(logged, event, "bring", item)["fulfilled_quantity"] == "0.100"
    assert BringClaim.objects.filter(item=item, state="committed").count() == 0


@pytest.mark.parametrize("quantity", ["1.001", 1, "0", "1000000000.000", "0.0001"])
def test_bring_count_and_precision_validation(logged, event, quantity):
    assert (
        call(
            logged, path(event, "bring"), {"title": "Chairs", "unit": "count", "required_quantity": quantity}
        ).status_code
        == 422
    )


@pytest.mark.parametrize("exit_action", ["leave", "no", "remove"])
def test_participation_loss_releases_only_unfulfilled(logged, event, another, exit_action):
    other, client = another()
    member = join(logged, event, other, client)
    item = make(logged, event, "tasks", title="Own duty")
    call(client, path(event, "tasks", item, "/claim"), obj=item)
    food = make(logged, event, "bring", title="Food", unit="count", required_quantity="2")
    delivered = make(logged, event, "bring", title="Delivered", unit="count", required_quantity="2")
    claim(client, event, food)
    claim(client, event, delivered, state="fulfilled")
    survey = make_poll(logged, event)
    call(logged, path(event, "polls", survey, "/open"), obj=survey)
    vote(client, event, survey, [str(survey.options.first().pk)])
    if exit_action == "no":
        response = call(client, path(event, "participation"), {"response": "no"}, obj=member)
    elif exit_action == "remove":
        response = call(
            logged, path(event, f"members/{member.pk}"), {"reason": "Removed"}, method="delete", obj=member
        )
    else:
        response = call(client, path(event, "leave"), {}, obj=member)
    assert response.status_code == 200, response.content
    assert TaskAssignment.objects.get(task=item).state == "released"
    assert BringClaim.objects.get(item=food).state == "released"
    assert BringClaim.objects.get(item=delivered).state == "fulfilled"
    assert not PollBallot.objects.get(poll=survey).active
    assert get(logged, event, "bring", delivered)["claims"][0]["former"]
    assert client.get("/api/v1/me/preparation").json()["items"] == []


def test_modules_private_waivers_replay_and_permissions(logged, event, another):
    other, client = another()
    member = join(logged, event, other, client)
    item = make(logged, event, "tasks", title="Own task", description="PRIVATE DETAIL")
    call(logged, path(event, "tasks", item, "/assignment"), {"member_id": str(member.pk)}, obj=item)
    food = make(logged, event, "bring", title="Food", unit="count", required_quantity="3")
    claim(client, event, food)
    configure(logged, event, modules={"tasks": False, "bring": False, "polls": False})
    event.refresh_from_db()
    event.policy["participant"]["event.view"] = False
    event.save()
    assert client.get("/api/v1" + path(event, "tasks", item)).status_code == 403
    duties = client.get("/api/v1/me/preparation").json()["items"]
    assert len(duties) == 2 and not duties[0]["can_read"]
    assert "PRIVATE DETAIL" not in str(duties)
    key = str(uuid.uuid4())
    first = call(
        client, path(event, "tasks", item, "/assignment/respond"), {"decision": "decline"}, obj=item, key=key
    )
    assert first.status_code == 200 and first.json()["limited"] and first.json()["description"] == ""
    again = call(
        client,
        path(event, "tasks", item, "/assignment/respond"),
        {"decision": "decline"},
        HTTP_IF_MATCH='"old"',
        key=key,
    )
    assert again.status_code == 200
    row = BringClaim.objects.get(item=food, member=member)
    assert (
        call(
            client,
            path(event, "bring", food, "/claim"),
            {"reason": "Cannot bring"},
            method="delete",
            obj=row,
        ).status_code
        == 200
    )
    assert get(logged, event, "tasks", item)["allowed_actions"] == []


def test_preparation_acl_guests_unverified_and_closed(logged, event, another):
    item = make(logged, event, "tasks", title="ACL")
    other, client = another()
    for resource in ["program", "tasks", "polls", "bring"]:
        assert client.get("/api/v1" + path(event, resource)).status_code == 404
        assert APIClient().get("/api/v1" + path(event, resource)).status_code == 401
    join(logged, event, other, client)
    other.email_verified_at = None
    other.save()
    assert client.get("/api/v1" + path(event, "tasks")).status_code == 403
    event.lifecycle = "archived"
    event.save()
    assert call(logged, path(event, "tasks", item, "/claim"), obj=item).status_code == 409


def test_automatic_closure_task_is_repeatable(logged, event):
    item = make_poll(logged, event)
    call(logged, path(event, "polls", item, "/open"), obj=item)
    Poll.objects.filter(pk=item.pk).update(closes_at=timezone.now() - timedelta(minutes=1))
    maintain_events()
    item.refresh_from_db()
    before = item.result_snapshot
    assert item.state == "closed" and item.decided_at is None
    maintain_events()
    item.refresh_from_db()
    assert before == item.result_snapshot


def test_idle_catalog_does_not_starve_scheduled_work(event, django_assert_max_num_queries):
    EventOutbox.objects.update(processed_at=timezone.now())
    Event.objects.bulk_create(
        [Event(owner=event.owner, title=f"Idle {i}", lifecycle="planning") for i in range(100)]
    )
    future = Poll.objects.create(
        event=event,
        question="Future?",
        kind="custom",
        mode="single",
        state="open",
        closes_at=timezone.now() + timedelta(days=1),
    )
    # A catalogue sweep must not acquire a transaction/row lock for each idle event.
    with django_assert_max_num_queries(20):
        assert maintain_events()["handled"] == 0
    future.refresh_from_db()
    assert future.state == "open"


def concurrent(count, function):
    barrier = Barrier(count)

    def worker(index):
        close_old_connections()
        try:
            barrier.wait(timeout=30)
            return function(index)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(worker, range(count)))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("resource", ["tasks", "bring", "polls"])
def test_twenty_independent_requests(logged, event, another, resource):
    sessions = []
    for _ in range(20):
        other, client = another()
        join(logged, event, other, client)
        sessions.append(client.cookies.copy())
    if resource == "tasks":
        item = make(logged, event, "tasks", title="One task")
        action, body = "/claim", {}
    elif resource == "bring":
        item = make(logged, event, "bring", title="One item", unit="count", required_quantity="1")
        action, body = "/claim", {"quantity": "1", "state": "committed"}
    else:
        item = make_poll(logged, event)
        call(logged, path(event, "polls", item, "/open"), obj=item)
        action, body = "/vote", {"option_ids": [str(item.options.first().pk)]}
    tags = []
    for cookies in sessions:
        client = APIClient()
        client.cookies = cookies
        data = get(client, event, resource, item)
        tags.append(
            data["my_vote_etag"]
            if resource == "polls"
            else data["my_claim_etag"]
            if resource == "bring"
            else data["etag"]
        )

    def request(index):
        client = APIClient()
        client.cookies = sessions[index].copy()
        return call(
            client,
            path(event, resource, item, action),
            body,
            method="put" if resource in {"polls", "bring"} else "post",
            HTTP_IF_MATCH=tags[index],
        ).status_code

    results = concurrent(20, request)
    assert results.count(200) == (20 if resource == "polls" else 1), results
    assert results.count(409) == (0 if resource == "polls" else 19), results
    if resource == "polls":
        assert PollBallot.objects.filter(poll=item).count() == 20
    elif resource == "bring":
        assert sum(BringClaim.objects.filter(item=item).values_list("quantity", flat=True)) == Decimal(1)
    else:
        assert TaskAssignment.objects.filter(task=item, state="accepted").count() == 1


@pytest.mark.django_db(transaction=True)
def test_reorder_races_create_and_fulfillment_races_exit(logged, event, another):
    item = make(logged, event, "program", title="First")
    tag = c.order_tag(event)
    cookies = logged.cookies.copy()

    def reorder_or_create(index):
        client = APIClient()
        client.cookies = cookies.copy()
        return call(
            client,
            path(event, "program") + ("/reorder" if index == 0 else ""),
            {"ids": [str(item.pk)]} if index == 0 else {"title": "Concurrent"},
            HTTP_IF_MATCH=tag,
        ).status_code

    results = concurrent(2, reorder_or_create)
    assert results[1] == 201 and results[0] in {200, 409}
    assert sorted(ProgramItem.objects.filter(event=event).values_list("sort_key", flat=True)) == [0, 1]
    other, client = another()
    member = join(logged, event, other, client)
    food = make(logged, event, "bring", title="Food", unit="count", required_quantity="1")
    claim(client, event, food)
    row = BringClaim.objects.get(item=food)
    owner_cookies, member_cookies = logged.cookies.copy(), client.cookies.copy()

    def leave_or_fulfill(index):
        worker = APIClient()
        worker.cookies = (owner_cookies if index == 0 else member_cookies).copy()
        return call(
            worker,
            path(event, "bring", food, f"/claims/{row.pk}/fulfillment")
            if index == 0
            else path(event, "leave"),
            {"fulfilled": True} if index == 0 else {},
            obj=row if index == 0 else member,
        ).status_code

    results = concurrent(2, leave_or_fulfill)
    assert results[1] == 200 and results[0] in {200, 409}
    row.refresh_from_db()
    assert row.state in {"fulfilled", "released"}


def test_scale_pagination_and_identity_privacy(logged, event, user):
    people = [
        Account(nickname=f"prep_scale_{i}", display_name=f"Person {i}", email_verified_at=timezone.now())
        for i in range(999)
    ]
    for i, person in enumerate(people):
        person.set_email(f"prep-scale-{i}@example.invalid")
        person.set_unusable_password()
    Account.objects.bulk_create(people)
    Membership.objects.bulk_create(
        [Membership(event=event, account=person, state="accepted", rsvp="yes") for person in people[:199]]
    )
    assert Account.objects.count() == 1000 and event.memberships.count() == 200
    Task.objects.bulk_create([Task(event=event, title=f"Task {i}") for i in range(61)])
    seen, url = set(), "/api/v1" + path(event, "tasks")
    while url:
        page = logged.get(url).json()
        seen.update(row["id"] for row in page["items"])
        assert "@example.invalid" not in str(page)
        url = (
            "/api/v1" + path(event, "tasks") + "?cursor=" + page["next_cursor"]
            if page["next_cursor"]
            else None
        )
    assert len(seen) == 61


@pytest.mark.django_db(transaction=True)
def test_voting_races_manual_close(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    item = make_poll(logged, event)
    call(logged, path(event, "polls", item, "/open"), obj=item)
    own = get(client, event, "polls", item)
    sessions = [logged.cookies.copy(), client.cookies.copy()]

    def close_or_vote(index):
        worker = APIClient()
        worker.cookies = sessions[index].copy()
        return call(
            worker,
            path(event, "polls", item, "/close" if index == 0 else "/vote"),
            {} if index == 0 else {"option_ids": [own["options"][0]["id"]]},
            method="post" if index == 0 else "put",
            HTTP_IF_MATCH=own["etag"] if index == 0 else own["my_vote_etag"],
        ).status_code

    results = concurrent(2, close_or_vote)
    assert results[0] == 200 and results[1] in {200, 409}
    item.refresh_from_db()
    assert item.state == "closed" and item.decided_at is None
    assert len(item.result_snapshot["ballots"]) == (1 if results[1] == 200 else 0)


def test_replay_redacts_newly_private_individuals(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    item = make(logged, event, "bring", title="Private contributions", unit="count", required_quantity="3")
    assert claim(logged, event, item).status_code == 200
    original = get(client, event, "bring", item)
    key = str(uuid.uuid4())
    body = {"quantity": "1", "state": "committed"}
    first = call(
        client,
        path(event, "bring", item, "/claim"),
        body,
        method="put",
        key=key,
        HTTP_IF_MATCH=original["my_claim_etag"],
    )
    assert len(first.json()["claims"]) == 2
    event.refresh_from_db()
    event.policy["participant"]["members.view"] = False
    event.policy["participant"]["tasks.assign"] = False
    event.save()
    again = call(
        client, path(event, "bring", item, "/claim"), body, method="put", key=key, HTTP_IF_MATCH='"old"'
    )
    assert again.status_code == 200 and len(again.json()["claims"]) == 1
    assert again.json()["claims"][0]["is_self"]
    assert again.json()["author_member_id"] is None


def test_rejoin_never_restores_obligations_or_votes(logged, event, another):
    from test_events import invite

    other, client = another()
    member = join(logged, event, other, client)
    item = make(logged, event, "tasks", title="Old duty")
    call(client, path(event, "tasks", item, "/claim"), obj=item)
    food = make(logged, event, "bring", title="Old promise", unit="count", required_quantity="1")
    claim(client, event, food)
    survey = make_poll(logged, event)
    call(logged, path(event, "polls", survey, "/open"), obj=survey)
    vote(client, event, survey, [str(survey.options.first().pk)])
    assert call(client, path(event, "leave"), obj=member).status_code == 200
    invite(logged, event, other)
    assert call(client, path(event, "participation"), {"response": "yes"}, obj=member).status_code == 200
    assert TaskAssignment.objects.get(task=item).state == "released"
    assert BringClaim.objects.get(item=food).state == "released"
    assert not PollBallot.objects.get(poll=survey).active


def test_guest_merge_decline_cleans_existing_preparation(logged, event, another):
    from conftest import PASSWORD
    from test_events import invite

    other, client = another()
    member = join(logged, event, other, client)
    item = make(logged, event, "tasks", title="Merge duty")
    call(client, path(event, "tasks", item, "/claim"), obj=item)
    food = make(logged, event, "bring", title="Merge promise", unit="count", required_quantity="1")
    claim(client, event, food)
    invitation = invite(logged, event)
    guest = APIClient()
    iid = invitation["invitation"]["id"]
    assert (
        call(
            guest,
            f"/guest-invitations/{iid}/respond",
            {"response": "no"},
            HTTP_X_INVITATION_TOKEN=invitation["link"]["token"],
        ).status_code
        == 200
    )
    assert call(guest, "/auth/login", {"email": other.email, "password": PASSWORD}).status_code == 200
    response = call(guest, f"/guest-invitations/{iid}/claim")
    assert response.status_code == 200 and response.json()["state"] == "declined"
    assert TaskAssignment.objects.get(task=item).state == "released"
    assert BringClaim.objects.get(item=food).state == "released"
    assert event.memberships.filter(account=other).count() == 1
    member.refresh_from_db()
    assert member.rsvp == "no"
