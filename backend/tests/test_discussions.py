import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import close_old_connections
from rest_framework.test import APIClient
from test_events import another as another
from test_events import call, configure, join
from test_events import event as event

from discussions.models import Channel, Comment, DiscussionChange, Message, ReadMarker
from events.models import EventAudit, Membership
from realtime.models import RealtimeOutbox

pytestmark = pytest.mark.django_db


def base(event):
    return f"/events/{event.pk}"


def general(event):
    return Channel.objects.get(event=event, kind="general")


def send(client, event, text="Hello", channel=None, **kwargs):
    channel = channel or general(event)
    return call(client, base(event) + f"/channels/{channel.pk}/messages", {"body": text}, **kwargs)


def data(client, event, path):
    response = client.get("/api/v1" + base(event) + path)
    assert response.status_code == 200, response.content
    return response.json()


def set_policy(client, event, policy):
    response = client.get("/api/v1" + base(event) + "/roles")
    result = call(client, base(event) + "/roles", policy, method="put", HTTP_IF_MATCH=response["ETag"])
    assert result.status_code == 200, result.content
    event.refresh_from_db()


def test_general_and_event_revision_are_independent(logged, event):
    item = general(event)
    event.refresh_from_db()
    before = event.revision
    result = send(logged, event)
    assert result.status_code == 201, result.content
    assert result.json()["body"] == "Hello"
    event.refresh_from_db()
    assert event.revision == before
    assert data(logged, event, "/channels")["general"]["id"] == str(item.pk)
    assert RealtimeOutbox.objects.filter(resource_type="message", resource_id=result.json()["id"]).exists()


def test_replay_does_not_resurrect_deleted_text(logged, event):
    key = uuid.uuid4()
    path = base(event) + f"/channels/{general(event).pk}/messages"
    first = call(logged, path, {"body": "Private body sentinel"}, HTTP_IDEMPOTENCY_KEY=str(key))
    record = Message.objects.get(pk=first.json()["id"])
    assert (
        call(logged, base(event) + f"/messages/{record.pk}", {}, method="delete", obj=record).status_code
        == 200
    )
    result = call(logged, path, {"body": "Private body sentinel"}, HTTP_IDEMPOTENCY_KEY=str(key))
    assert result.status_code == 201 and result.json()["body"] == "" and result.json()["deleted"]
    assert result["ETag"] == result.json()["etag"]
    assert Message.objects.count() == 1
    assert "Private body sentinel" not in str(list(EventAudit.objects.values()))
    assert "Private body sentinel" not in str(list(RealtimeOutbox.objects.values()))


def test_topic_archive_and_moderation(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    topic = call(client, base(event) + "/channels", {"title": "Table"})
    value = Channel.objects.get(pk=topic.json()["id"])
    result = send(client, event, channel=value)
    message = Message.objects.get(pk=result.json()["id"])
    assert (
        call(
            client, base(event) + f"/channels/{value.pk}", {"state": "archived"}, method="patch", obj=value
        ).status_code
        == 200
    )
    assert send(client, event, channel=value).status_code == 409
    assert (
        call(
            client, base(event) + f"/messages/{message.pk}", {"body": "Changed"}, method="patch", obj=message
        ).status_code
        == 409
    )
    assert (
        call(client, base(event) + f"/messages/{message.pk}", {}, method="delete", obj=message).status_code
        == 409
    )
    assert (
        call(logged, base(event) + f"/messages/{message.pk}", {}, method="delete", obj=message).status_code
        == 422
    )
    assert (
        call(
            logged,
            base(event) + f"/messages/{message.pk}",
            {"reason": "Moderation"},
            method="delete",
            obj=message,
        ).status_code
        == 200
    )
    assert DiscussionChange.objects.get(action="message.deleted").reason == "Moderation"
    value.refresh_from_db()
    assert (
        call(
            client, base(event) + f"/channels/{value.pk}", {"state": "open"}, method="patch", obj=value
        ).status_code
        == 200
    )


def test_unread_join_rejoin_and_monotonic_marker(logged, event, another):
    first = send(logged, event, "Before admission").json()
    other, client = another()
    member = join(logged, event, other, client)
    assert data(client, event, "/channels")["general"]["unread_count"] == 0
    second = send(logged, event, "After admission").json()
    channel = general(event)
    assert data(client, event, "/channels")["general"]["unread_count"] == 1
    path = base(event) + f"/channels/{channel.pk}/read"
    assert call(client, path, {"last_message_id": second["id"]}).json()["unread_count"] == 0
    assert call(client, path, {"last_message_id": first["id"]}).json()["last_message_id"] == second["id"]
    own = send(client, event, "My own text").json()
    assert data(client, event, "/channels")["general"]["unread_count"] == 0
    member.refresh_from_db()
    assert call(client, base(event) + "/leave", {}, obj=member).status_code == 200
    send(logged, event, "While absent")
    join(logged, event, other, client)
    assert data(client, event, "/channels")["general"]["unread_count"] == 0
    history = data(client, event, f"/channels/{channel.pk}/messages")["items"]
    assert {first["id"], second["id"], own["id"]} <= {row["id"] for row in history}
    assert ReadMarker.objects.filter(account=other).count() == 1


def test_readonly_policy_and_module_privacy(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    result = send(client, event).json()
    policy = event.policy
    policy["participant"]["discussions.write"] = False
    set_policy(logged, event, policy)
    assert data(client, event, f"/messages/{result['id']}")["allowed_actions"] == []
    assert send(client, event).status_code == 403
    policy["participant"]["members.view"] = False
    policy["participant"]["tasks.assign"] = False
    set_policy(logged, event, policy)
    owner_message = send(logged, event, "Organizer").json()
    projection = data(client, event, f"/messages/{owner_message['id']}")
    assert projection["author_member_id"] is None and not projection["author_name"]
    configure(logged, event, modules={"discussions": False})
    assert client.get("/api/v1" + base(event) + "/channels").status_code == 403
    assert data(logged, event, "/channels")["general"]["allowed_actions"] == []
    assert send(logged, event).status_code == 409


def test_reply_pagination_cursors_and_current_quote(logged, event, another):
    channel = general(event)
    records = [
        Message(
            channel=channel,
            author=Membership.objects.get(event=event, account=event.owner),
            body=f"Text {i}",
            sequence=i + 1,
        )
        for i in range(65)
    ]
    Message.objects.bulk_create(records)
    first = data(logged, event, f"/channels/{channel.pk}/messages")
    assert len(first["items"]) == 30 and first["items"][-1]["id"] == str(records[-1].pk)
    prior = data(logged, event, f"/channels/{channel.pk}/messages?cursor=" + first["next_cursor"])
    assert not ({r["id"] for r in first["items"]} & {r["id"] for r in prior["items"]})
    window = data(logged, event, f"/channels/{channel.pk}/messages?anchor_id={records[10].pk}")
    assert str(records[10].pk) in {r["id"] for r in window["items"]} and window["newer_cursor"]
    from discussions.models import DiscussionState

    DiscussionState.objects.filter(event=event).update(message_sequence=65)
    reply = call(
        logged,
        base(event) + f"/channels/{channel.pk}/messages",
        {"body": "Reply", "reply_to_id": str(records[10].pk)},
    ).json()
    assert reply["reply_preview"]["body"] == "Text 10"
    call(logged, base(event) + f"/messages/{records[10].pk}", {}, method="delete", obj=records[10])
    assert data(logged, event, f"/messages/{reply['id']}")["reply_preview"]["deleted"]
    assert client_bad_cursor(logged, event, channel, first["next_cursor"] + "x") == 422


def client_bad_cursor(client, event, channel, cursor):
    return client.get(
        "/api/v1" + base(event) + f"/channels/{channel.pk}/messages", {"cursor": cursor}
    ).status_code


def test_comments_parent_permissions_and_history(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    task = call(logged, base(event) + "/tasks", {"title": "Table"}).json()
    policy = event.policy
    policy["participant"]["tasks.edit.any"] = False
    set_policy(logged, event, policy)
    result = call(
        client,
        base(event) + "/comments",
        {"parent_type": "task", "parent_id": task["id"], "body": "Question"},
    )
    assert result.status_code == 201, result.content
    record = Comment.objects.get(pk=result.json()["id"])
    assert (
        call(
            client, base(event) + f"/comments/{record.pk}", {"body": "Updated"}, method="patch", obj=record
        ).status_code
        == 200
    )
    history = data(logged, event, "/history")
    assert any(row["action"] == "comment.edited" for row in history["items"])
    assert "Question" not in str(history) and "Updated" not in str(history)
    EventAudit.objects.create(event=event, action="task.unknown_secret", reference=uuid.uuid4())
    assert "task.unknown_secret" not in str(data(logged, event, "/history"))
    task_obj = __import__("preparation.models", fromlist=["Task"]).Task.objects.get(pk=task["id"])
    assert (
        call(
            logged,
            base(event) + f"/tasks/{task_obj.pk}",
            {"reason": "Removed"},
            method="delete",
            obj=task_obj,
        ).status_code
        == 200
    )
    assert client.get("/api/v1" + base(event) + f"/comments/{record.pk}").status_code == 404
    assert (
        call(
            client,
            base(event) + "/comments",
            {"parent_type": "cost_item", "parent_id": task["id"], "body": "No"},
        ).status_code
        == 404
    )


@pytest.mark.parametrize("text", ["", "   ", "x" * 10001])
def test_text_validation(logged, event, text):
    assert send(logged, event, text).status_code == 422


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("same_key", [True, False])
def test_twenty_concurrent_messages(logged, event, another, same_key):
    actor, client = another()
    join(logged, event, actor, client)
    cookies = client.cookies.copy()
    barrier = Barrier(20)
    key = str(uuid.uuid4())

    def worker(index):
        close_old_connections()
        own = APIClient()
        own.cookies = cookies.copy()
        barrier.wait()
        try:
            result = send(own, event, "Parallel", HTTP_IDEMPOTENCY_KEY=key if same_key else str(uuid.uuid4()))
            return result.status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=20) as pool:
        codes = list(pool.map(worker, range(20)))
    assert codes == [201] * 20
    assert Message.objects.filter(channel=general(event)).count() == (1 if same_key else 20)


def test_guests_unverified_pending_and_future_fields(logged, event, user, another):
    from test_events import invite

    guest = APIClient()
    assert guest.get("/api/v1" + base(event) + "/channels").status_code == 401
    other, client = another()
    invite(logged, event, other)
    assert client.get("/api/v1" + base(event) + "/channels").status_code == 404
    assert send(client, event).status_code == 404
    user.email_verified_at = None
    user.save()
    assert send(logged, event).status_code == 403


def test_invalid_anchor_and_attachments_rejected(logged, event):
    channel = general(event)
    assert (
        logged.get("/api/v1" + base(event) + f"/channels/{channel.pk}/messages?anchor_id=invalid").status_code
        == 422
    )
    assert (
        call(
            logged,
            base(event) + f"/channels/{channel.pk}/messages",
            {"body": "Text", "attachment_ids": [str(uuid.uuid4())]},
        ).status_code
        == 422
    )


def test_history_metadata_uses_current_permissions(logged, event, another):
    other, client = another()
    join(logged, event, other, client)
    member = Membership.objects.get(event=event, account=other)
    EventAudit.objects.create(event=event, action="openPlanning")
    EventAudit.objects.create(event=event, action="createInvitation", reference=uuid.uuid4())
    EventAudit.objects.create(event=event, action="respondRsvp", reference=member.pk)
    EventAudit.objects.create(event=event, action="seat.expired", reference=uuid.uuid4())
    owner_actions = {row["action"] for row in data(logged, event, "/history")["items"]}
    assert {"openPlanning", "createInvitation", "respondRsvp", "seat.expired"} <= owner_actions
    policy = event.policy
    policy["participant"].update({"members.view": False, "members.invite": False, "tasks.assign": False})
    set_policy(logged, event, policy)
    visible = data(client, event, "/history")["items"]
    actions = {row["action"] for row in visible}
    assert "openPlanning" in actions and "respondRsvp" in actions
    assert "createInvitation" not in actions and "seat.expired" not in actions
    assert all(row["actor_id"] in {None, str(other.pk)} for row in visible)


@pytest.mark.parametrize("existing", [False, True])
def test_guest_claim_sets_current_admission_boundary(logged, event, another, existing):
    from test_accounts import PASSWORD
    from test_events import invite

    other, client = another()
    if existing:
        join(logged, event, other, client)
    first = send(logged, event, "Before claim").json()
    invitation = invite(logged, event)
    guest = APIClient()
    identifier = invitation["invitation"]["id"]
    assert (
        call(
            guest,
            f"/guest-invitations/{identifier}/respond",
            {"response": "yes"},
            HTTP_X_INVITATION_TOKEN=invitation["link"]["token"],
        ).status_code
        == 200
    )
    assert call(guest, "/auth/login", {"email": other.email, "password": PASSWORD}).status_code == 200
    assert call(guest, f"/guest-invitations/{identifier}/claim").status_code == 200
    assert Membership.objects.filter(event=event, account=other).count() == 1
    # An already-admitted account keeps its old unread boundary; first claim starts now.
    assert data(guest, event, "/channels")["general"]["unread_count"] == (1 if existing else 0)
    assert first["id"] in {
        row["id"] for row in data(guest, event, f"/channels/{general(event).pk}/messages")["items"]
    }
