from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import close_old_connections
from django.utils import timezone
from rest_framework.test import APIClient
from test_discussions import base, data, general, send
from test_events import another as another
from test_events import call, join
from test_events import event as event

from accounts.models import Account
from discussions.models import DiscussionState, Message, ReadMarker
from events.models import Membership

pytestmark = pytest.mark.django_db(transaction=True)


def parallel(calls):
    barrier = Barrier(len(calls))

    def worker(function):
        close_old_connections()
        barrier.wait()
        try:
            return function()
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(worker, calls))


def actor(cookies):
    client = APIClient()
    client.cookies = cookies.copy()
    return client


def test_twenty_markers_never_move_back(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    owner = Membership.objects.get(event=event, account=event.owner)
    channel = general(event)
    records = [
        Message(channel=channel, author=owner, body="Read position", sequence=i + 1) for i in range(20)
    ]
    Message.objects.bulk_create(records)
    DiscussionState.objects.filter(event=event).update(message_sequence=20)
    cookies = client.cookies.copy()
    results = parallel(
        [
            lambda item=item: (
                call(
                    actor(cookies),
                    base(event) + f"/channels/{channel.pk}/read",
                    {"last_message_id": str(item.pk)},
                ).status_code
            )
            for item in records
        ]
    )
    assert results == [200] * 20
    assert ReadMarker.objects.get(account=other, channel=channel).sequence == 20
    assert data(client, event, "/channels")["general"]["unread_count"] == 0


@pytest.mark.parametrize("operation", ["archive", "exclude"])
def test_send_races_access_change(logged, event, another, operation):
    other, client = another()
    member = join(logged, event, other, client)
    channel = general(event)
    owner_cookies = logged.cookies.copy()
    member_cookies = client.cookies.copy()

    def change():
        if operation == "archive":
            return call(
                actor(owner_cookies),
                base(event) + f"/channels/{channel.pk}",
                {"state": "archived"},
                method="patch",
                obj=channel,
            ).status_code
        return call(
            actor(owner_cookies),
            base(event) + f"/members/{member.pk}",
            {"reason": "Synthetic exclusion"},
            method="delete",
            obj=member,
        ).status_code

    result = parallel([lambda: send(actor(member_cookies), event, "Concurrent").status_code, change])
    assert result[1] == 200
    assert result[0] in {201, 403, 404, 409}
    assert Message.objects.filter(channel=channel).count() == (1 if result[0] == 201 else 0)
    assert send(client, event).status_code in {403, 404, 409}


def test_discussion_scale_and_all_cursor_pages(logged, event):
    people = []
    for i in range(999):
        user = Account(
            nickname=f"discussion_scale_{i}", display_name=f"Person {i}", email_verified_at=timezone.now()
        )
        user.set_email(f"discussion-scale-{i}@example.invalid")
        user.set_unusable_password()
        people.append(user)
    Account.objects.bulk_create(people)
    Membership.objects.bulk_create(
        [Membership(event=event, account=user, state="accepted", rsvp="yes") for user in people[:199]]
    )
    assert Account.objects.count() == 1000 and event.memberships.count() == 200
    author = Membership.objects.get(event=event, account=event.owner)
    channel = general(event)
    Message.objects.bulk_create(
        [Message(channel=channel, author=author, body=f"Entry {i}", sequence=i + 1) for i in range(205)]
    )
    seen = set()
    query = ""
    while True:
        response = data(logged, event, f"/channels/{channel.pk}/messages" + query)
        assert len(response["items"]) <= 30 and "@example.invalid" not in str(response)
        assert not seen.intersection(row["id"] for row in response["items"])
        seen.update(row["id"] for row in response["items"])
        if not response["next_cursor"]:
            break
        query = "?cursor=" + response["next_cursor"]
    assert len(seen) == 205
