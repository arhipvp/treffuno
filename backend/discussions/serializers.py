from rest_framework import serializers as d

from accounts.serializers import StrictSerializer
from materials.serializers import AttachmentRefs, FileReference


class Body(StrictSerializer):
    body = d.CharField(max_length=10000, trim_whitespace=False, allow_blank=True, required=False)
    attachment_ids = AttachmentRefs(max_length=10, required=False)


class MessageCreate(Body):
    reply_to_id = d.UUIDField(required=False, allow_null=True)


class CommentCreate(Body):
    parent_type = d.ChoiceField(choices=["task", "cost_item"])
    parent_id = d.UUIDField()


class ChannelCreate(StrictSerializer):
    title = d.CharField(max_length=160)


class ChannelPatch(StrictSerializer):
    title = d.CharField(max_length=160, required=False)
    state = d.ChoiceField(choices=["open", "archived"], required=False)

    def validate(self, attrs):
        if not attrs:
            raise d.ValidationError("Empty change")
        return attrs


class Delete(StrictSerializer):
    reason = d.CharField(max_length=1000, required=False, allow_blank=True)


class Read(StrictSerializer):
    last_message_id = d.UUIDField()


class AuthorDTO(d.Serializer):
    author_member_id = d.UUIDField(allow_null=True)
    author_name = d.CharField()
    author_is_self = d.BooleanField()
    author_former = d.BooleanField()


class BaseDTO(AuthorDTO):
    id = d.UUIDField()
    revision = d.IntegerField()
    etag = d.CharField()
    created_at = d.DateTimeField()
    updated_at = d.DateTimeField()
    allowed_actions = d.ListField(child=d.CharField())


class ChannelDTO(BaseDTO):
    kind = d.ChoiceField(choices=["general", "topic"])
    title = d.CharField()
    state = d.ChoiceField(choices=["open", "archived"])
    unread_count = d.IntegerField()


class ReplyDTO(AuthorDTO):
    id = d.UUIDField()
    body = d.CharField()
    deleted = d.BooleanField()


class MessageDTO(BaseDTO):
    attachments = FileReference(many=True)
    position = d.IntegerField()
    body = d.CharField()
    deleted = d.BooleanField()
    edited_at = d.DateTimeField(allow_null=True)
    channel_id = d.UUIDField()
    reply_to_id = d.UUIDField(allow_null=True)
    reply_preview = ReplyDTO(allow_null=True)


class CommentDTO(BaseDTO):
    attachments = FileReference(many=True)
    body = d.CharField()
    deleted = d.BooleanField()
    edited_at = d.DateTimeField(allow_null=True)
    parent_type = d.ChoiceField(choices=["task", "cost_item"])
    parent_id = d.UUIDField()


class ChannelListDTO(d.Serializer):
    general = ChannelDTO(allow_null=True)
    items = ChannelDTO(many=True)
    next_cursor = d.CharField(allow_null=True)
    allowed_actions = d.ListField(child=d.CharField())


class MessageListDTO(d.Serializer):
    items = MessageDTO(many=True)
    next_cursor = d.CharField(allow_null=True)
    newer_cursor = d.CharField(allow_null=True)


class CommentListDTO(d.Serializer):
    items = CommentDTO(many=True)
    next_cursor = d.CharField(allow_null=True)
    allowed_actions = d.ListField(child=d.CharField())


class ReadDTO(d.Serializer):
    last_message_id = d.UUIDField(allow_null=True)
    revision = d.IntegerField()
    unread_count = d.IntegerField()


class HistoryDTO(d.Serializer):
    id = d.IntegerField()
    action = d.CharField()
    created_at = d.DateTimeField()
    actor_id = d.UUIDField(allow_null=True)
    actor_name = d.CharField()
    actor_is_self = d.BooleanField()
    path = d.CharField(allow_null=True)


class HistoryListDTO(d.Serializer):
    items = HistoryDTO(many=True)
    next_cursor = d.CharField(allow_null=True)
