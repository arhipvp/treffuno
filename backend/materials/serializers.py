from rest_framework import serializers as d

from accounts.serializers import StrictSerializer

CONTEXT_TYPES = ["channel", "task", "cost_item", "album", "event_cover", "account_avatar"]
BINDINGS = ["message", "comment", "task", "cost_item", "album", "event_cover", "account_avatar"]


class AttachmentRefs(d.ListField):
    def __init__(self, max_length=20, **kwargs):
        super().__init__(child=d.UUIDField(), max_length=max_length, **kwargs)


class UploadReserve(StrictSerializer):
    context_type = d.ChoiceField(choices=CONTEXT_TYPES)
    context_id = d.UUIDField()
    binding_kind = d.ChoiceField(choices=BINDINGS)
    display_name = d.CharField(max_length=200)
    mime = d.CharField(max_length=150)
    byte_size = d.IntegerField(min_value=1, max_value=20 * 1024**2)


class UploadFinalize(StrictSerializer):
    sha256 = d.RegexField(r"^[0-9a-f]{64}$")


class FileReference(d.Serializer):
    id = d.UUIDField()
    etag = d.CharField()
    display_name = d.CharField()
    mime = d.CharField()
    byte_size = d.IntegerField()
    is_image = d.BooleanField()
    can_delete = d.BooleanField()
    delete_requires_reason = d.BooleanField()


class AttachmentDTO(FileReference):
    state = d.CharField()
    expires_at = d.DateTimeField(allow_null=True)
    bound_at = d.DateTimeField(allow_null=True)
    failure = d.CharField(allow_blank=True)


class PhotoPatch(StrictSerializer):
    caption = d.CharField(max_length=500, allow_blank=True, required=False)
    captured_at = d.DateTimeField(allow_null=True, required=False)


class PhotoCreate(PhotoPatch):
    attachment_id = d.UUIDField()


class PhotoOrder(StrictSerializer):
    ids = AttachmentRefs(max_length=500)


class PhotoDTO(d.Serializer):
    id = d.UUIDField()
    etag = d.CharField()
    caption = d.CharField(allow_blank=True)
    captured_at = d.DateTimeField(allow_null=True)
    attachment = FileReference()
    allowed_actions = d.ListField(child=d.CharField())


class PhotoList(d.Serializer):
    items = PhotoDTO(many=True)
    collection_etag = d.CharField()
    allowed_actions = d.ListField(child=d.CharField())
