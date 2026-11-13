import uuid

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response

from accounts.http import DomainError
from accounts.services import limit
from accounts.views import ERRORS
from events import services as d
from events.models import EventAudit
from events.views import CURSOR, IDEM, MATCH, BaseView, find_event
from materials import services as media
from materials.models import Attachment

from . import dto
from . import serializers as s
from . import services as c
from .models import Channel, Comment, DiscussionState, Message

PAGE_SIZE = OpenApiParameter("page_size", {"type": "integer", "minimum": 1, "maximum": 100, "default": 30})
ANCHOR = OpenApiParameter("anchor_id", OpenApiTypes.UUID)
PARENT_TYPE = OpenApiParameter("parent_type", str, required=True, enum=["task", "cost_item"])
PARENT_ID = OpenApiParameter("parent_id", OpenApiTypes.UUID, required=True)


def parse(serializer, request):
    value = serializer(data=request.data)
    value.is_valid(raise_exception=True)
    return value.validated_data


def read_event(request, identifier):
    user, event = find_event(request, identifier)
    c.read(event, user)
    return user, event


def mutation(request, operation, event_id, guard, handler, replay):
    return d.mutation(
        request,
        operation,
        handler,
        event_id,
        permission=None,
        guard=guard,
        replay_transform=replay,
        touch_event=False,
    )


def scope(user, event, subject):
    return f"{user.pk}:{event.pk}:{subject}"


class Channels(BaseView):
    @extend_schema(
        operation_id="listChannels",
        parameters=[CURSOR, PAGE_SIZE],
        responses={200: s.ChannelListDTO, **ERRORS},
    )
    def get(self, request, event_id):
        user, event = read_event(request, event_id)
        query = Channel.objects.filter(event=event).select_related("event", "author__account")
        general = query.filter(kind="general").first()
        value = c.page(
            request,
            query.filter(kind="topic"),
            scope(user, event, "channels"),
            lambda row: dto.channel(row, user),
        )
        value["general"] = dto.channel(general, user) if general else None
        value["allowed_actions"] = (
            ["create"]
            if dto.mutable(event, user) and c.p.rights(event, user).get("discussions.write")
            else []
        )
        return Response(value)

    @extend_schema(
        operation_id="createTopic",
        request=s.ChannelCreate,
        parameters=[IDEM],
        responses={201: s.ChannelDTO, **ERRORS},
    )
    def post(self, request, event_id):
        def guard(user, event):
            c.write(event, user)

        def handler(user, event):
            limit("discussion-topic", str(user.pk), 30, 3600)
            value = Channel.objects.create(
                event=event, author=c.p.member(event, user), **parse(s.ChannelCreate, request)
            )
            c.change(event, user, "channel.created", value)
            return d.respond(dto.channel(value, user), value, status=201)

        return mutation(
            request,
            "createTopic",
            event_id,
            guard,
            handler,
            lambda user, event, body: dto.channel(c.channel(event, user, body["id"]), user),
        )


class ChannelDetail(BaseView):
    @extend_schema(operation_id="getChannel", responses={200: s.ChannelDTO, **ERRORS})
    def get(self, request, event_id, channel_id):
        user, event = read_event(request, event_id)
        value = c.channel(event, user, channel_id)
        return d.respond(dto.channel(value, user), value)

    @extend_schema(
        operation_id="updateChannel",
        request=s.ChannelPatch,
        parameters=[IDEM, MATCH],
        responses={200: s.ChannelDTO, **ERRORS},
    )
    def patch(self, request, event_id, channel_id):
        box = {}

        def guard(user, event):
            value = c.channel(event, user, channel_id, True)
            c.write(event, user, None)
            if not c.channel_editor(value, user):
                raise DomainError("ACCESS_DENIED", 403)
            box["value"] = value

        def handler(user, event):
            value = box["value"]
            d.match(request, value)
            for key, field in parse(s.ChannelPatch, request).items():
                setattr(value, key, field)
            d.save(value)
            c.change(event, user, "channel.updated", value)
            return d.respond(dto.channel(value, user), value)

        return mutation(
            request,
            "updateChannel",
            event_id,
            guard,
            handler,
            lambda user, event, body: dto.channel(box["value"], user),
        )


class Messages(BaseView):
    @extend_schema(
        operation_id="listMessages",
        parameters=[CURSOR, PAGE_SIZE, ANCHOR],
        responses={200: s.MessageListDTO, **ERRORS},
    )
    def get(self, request, event_id, channel_id):
        user, event = read_event(request, event_id)
        value = c.channel(event, user, channel_id)
        query = value.messages.select_related(
            "channel__event", "author__account", "reply_to__author__account", "reply_to__channel__event"
        )
        return Response(
            c.page(request, query, scope(user, event, str(channel_id)), lambda row: dto.text(row, user), True)
        )

    @extend_schema(
        operation_id="sendMessage",
        request=s.MessageCreate,
        parameters=[IDEM],
        responses={201: s.MessageDTO, **ERRORS},
    )
    def post(self, request, event_id, channel_id):
        box = {}

        def guard(user, event):
            value = c.channel(event, user, channel_id, True)
            c.write(event, user)
            if value.state != "open":
                raise DomainError("CHANNEL_READ_ONLY", 409)
            box["channel"] = value

        def handler(user, event):
            values = parse(s.MessageCreate, request)
            attachments = values.pop("attachment_ids", [])
            body = values.pop("body", "")
            if not body.strip() and not attachments:
                raise DomainError("VALIDATION_ERROR", 422)
            identifier = values.pop("reply_to_id", None)
            reply = (
                Message.objects.filter(pk=identifier, channel=box["channel"]).first() if identifier else None
            )
            if identifier and not reply:
                raise DomainError("NOT_FOUND", 404)
            limit("discussion-send", str(user.pk), 60, 60)
            state, _ = DiscussionState.objects.select_for_update().get_or_create(event=event)
            state.message_sequence += 1
            state.save(update_fields=["message_sequence"])
            value = Message.objects.create(
                channel=box["channel"],
                author=c.p.member(event, user),
                sequence=state.message_sequence,
                reply_to=reply,
                body=body,
                **values,
            )
            media.bind(event, user, "channel", channel_id, "message", value.pk, attachments, 10)
            c.change(event, user, "message.created", value)
            return d.respond(dto.text(value, user), value, status=201)

        return mutation(
            request,
            "sendMessage",
            event_id,
            guard,
            handler,
            lambda user, event, body: dto.text(c.text_record(event, user, "message", body["id"]), user),
        )


def text_detail(kind):
    result = s.MessageDTO if kind == "message" else s.CommentDTO
    name = kind.title()

    @extend_schema(operation_id="get" + name, responses={200: result, **ERRORS})
    def get(self, request, event_id, **kwargs):
        user, event = read_event(request, event_id)
        value = c.text_record(event, user, kind, next(iter(kwargs.values())))
        return d.respond(dto.text(value, user), value)

    def change(self, request, event_id, delete=False, **kwargs):
        box = {}

        def guard(user, event):
            value = c.text_record(event, user, kind, next(iter(kwargs.values())), True)
            c.text_action(value, user, delete, False)
            box["value"] = value

        def handler(user, event):
            value = box["value"]
            if value.deleted:
                raise DomainError("RECORD_DELETED", 409)
            d.match(request, value)
            fields = parse(s.Delete if delete else s.Body, request)
            reason = fields.get("reason", "")
            if delete:
                if not reason and (
                    not c.own(value, user) or (kind == "message" and value.channel.state != "open")
                ):
                    raise DomainError("MODERATION_REASON_REQUIRED", 422)
                value.body = ""
                value.deleted = True
                media.delete_parent(kind, value)
            else:
                files = fields.get("attachment_ids", [])
                value.body = fields.get("body", value.body)
                parent_type = "channel" if kind == "message" else value.parent_type
                parent_id = value.channel_id if kind == "message" else value.parent_id
                media.bind(event, user, parent_type, parent_id, kind, value.pk, files, 10)
                if (
                    not value.body.strip()
                    and not Attachment.objects.filter(
                        parent_id=value.pk, binding_kind=kind, state="ready"
                    ).exists()
                ):
                    raise DomainError("VALIDATION_ERROR", 422)
                value.edited_at = timezone.now()
            d.save(value)
            c.change(event, user, kind + (".deleted" if delete else ".edited"), value, reason)
            return d.respond(dto.text(value, user), value)

        return mutation(
            request,
            ("delete" if delete else "edit") + name,
            event_id,
            guard,
            handler,
            lambda user, event, body: dto.text(box["value"], user),
        )

    @extend_schema(
        operation_id="edit" + name,
        request=s.Body,
        parameters=[IDEM, MATCH],
        responses={200: result, **ERRORS},
    )
    def patch(self, request, event_id, **kwargs):
        return change(self, request, event_id, **kwargs)

    @extend_schema(
        operation_id="delete" + name,
        request=s.Delete,
        parameters=[IDEM, MATCH],
        responses={200: result, **ERRORS},
    )
    def delete(self, request, event_id, **kwargs):
        return change(self, request, event_id, True, **kwargs)

    return type(
        name + "Detail", (BaseView,), {"get": get, "patch": patch, "delete": delete, "__module__": __name__}
    )


MessageDetail = text_detail("message")
CommentDetail = text_detail("comment")


class Read(BaseView):
    @extend_schema(
        operation_id="markChannelRead",
        request=s.Read,
        parameters=[IDEM],
        responses={200: s.ReadDTO, **ERRORS},
    )
    def post(self, request, event_id, channel_id):
        box = {}

        def guard(user, event):
            box["channel"] = c.channel(event, user, channel_id, True)

        def handler(user, event):
            value = c.mark_read(box["channel"], user, parse(s.Read, request)["last_message_id"])
            return Response(value)

        return mutation(
            request,
            "markChannelRead",
            event_id,
            guard,
            handler,
            lambda user, event, body: c.marker(box["channel"], user),
        )


class Comments(BaseView):
    def target(self, request, event, user):
        try:
            identifier = uuid.UUID(request.query_params.get("parent_id", ""))
        except (ValueError, TypeError, AttributeError) as exc:
            raise DomainError("VALIDATION_ERROR", 422) from exc
        return c.parent(event, user, request.query_params.get("parent_type"), identifier)

    @extend_schema(
        operation_id="listComments",
        parameters=[CURSOR, PAGE_SIZE, PARENT_TYPE, PARENT_ID],
        responses={200: s.CommentListDTO, **ERRORS},
    )
    def get(self, request, event_id):
        user, event = read_event(request, event_id)
        target = self.target(request, event, user)
        field, module = self.parent_fields(request.query_params.get("parent_type"))
        query = Comment.objects.filter(**{field: target}).select_related("event", "author__account")
        value = c.page(request, query, scope(user, event, str(target.pk)), lambda row: dto.text(row, user))
        value["allowed_actions"] = (
            ["create"]
            if dto.mutable(event, user)
            and event.modules.get(module)
            and c.p.rights(event, user).get("discussions.write")
            else []
        )
        return Response(value)

    @extend_schema(
        operation_id="createComment",
        request=s.CommentCreate,
        parameters=[IDEM],
        responses={201: s.CommentDTO, **ERRORS},
    )
    def post(self, request, event_id):
        box = {}

        def guard(user, event):
            values = parse(s.CommentCreate, request)
            box["parent"] = c.parent(event, user, values["parent_type"], values["parent_id"], True)
            c.write(event, user)
            field, module = self.parent_fields(values["parent_type"])
            c.p.write(event, user, module)
            box["field"] = field
            box["body"] = values.get("body", "")
            box["attachments"] = values.get("attachment_ids", [])
            if not box["body"].strip() and not box["attachments"]:
                raise DomainError("VALIDATION_ERROR", 422)

        def handler(user, event):
            limit("discussion-send", str(user.pk), 60, 60)
            value = Comment.objects.create(
                event=event, body=box["body"], author=c.p.member(event, user), **{box["field"]: box["parent"]}
            )
            media.bind(
                event, user, value.parent_type, value.parent_id, "comment", value.pk, box["attachments"], 10
            )
            c.change(event, user, "comment.created", value)
            return d.respond(dto.text(value, user), value, status=201)

        return mutation(
            request,
            "createComment",
            event_id,
            guard,
            handler,
            lambda user, event, body: dto.text(c.text_record(event, user, "comment", body["id"]), user),
        )

    @staticmethod
    def parent_fields(kind):
        return ("cost_item", "finances") if kind == "cost_item" else ("task", "tasks")


class History(BaseView):
    @extend_schema(
        operation_id="getEventHistory",
        parameters=[CURSOR, PAGE_SIZE],
        responses={200: s.HistoryListDTO, **ERRORS},
    )
    def get(self, request, event_id):
        user, event = find_event(request, event_id, permission="history.view")
        d.authorize(event, user)
        value = c.page(
            request,
            EventAudit.objects.filter(event=event).select_related("actor"),
            scope(user, event, "history"),
            lambda row: dto.history(row, event, user),
        )
        value["items"] = [row for row in value["items"] if row is not None]
        return Response(value)
