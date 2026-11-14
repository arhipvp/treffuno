import re
from tempfile import TemporaryFile

from django.http import HttpResponse
from django.utils.http import content_disposition_header
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.parsers import BaseParser
from rest_framework.response import Response

from accounts.http import DomainError
from accounts.serializers import AckSerializer, ErrorSerializer
from accounts.services import require_user
from events import services as events
from events.serializers import Reason
from events.views import ERRORS as STANDARD_ERRORS
from events.views import IDEM, MATCH, BaseView, CapabilityView, parse
from preparation import core as preparation

from . import access, services, storage
from . import serializers as s
from .models import AlbumOrder, AlbumPhoto, Attachment

DIGEST = OpenApiParameter("X-Content-SHA256", str, OpenApiParameter.HEADER, required=True)
LENGTH = OpenApiParameter("Content-Length", int, OpenApiParameter.HEADER, required=True)
EVENT = OpenApiParameter("event_id", OpenApiTypes.UUID)
VARIANT = OpenApiParameter("variant", str, enum=["file", "thumbnail"])
SAVE_FILE = OpenApiParameter("download", str, enum=["1"])
ERRORS = {**STANDARD_ERRORS, 404: ErrorSerializer, 507: ErrorSerializer}


def attachment_data(item, user=None):
    return {
        **access.summary(item, user),
        "state": item.state,
        "expires_at": item.expires_at,
        "bound_at": item.bound_at,
        "failure": item.failure,
    }


def item_for(identifier, lock=False):
    query = Attachment.objects.select_for_update() if lock else Attachment.objects
    item = query.filter(pk=identifier).first()
    if not item:
        access.unavailable()
    return item


def replay_attachment(user, event, body):
    item = item_for(body["id"])
    access.can_read(item, user)
    return attachment_data(item, user)


def reserve_upload(request, event_id):
    def handler(user, event):
        item = services.reserve(event, user, parse(s.UploadReserve, request))
        return events.respond(attachment_data(item, user), item, status=201)

    return events.mutation(
        request,
        "reserveUpload" if event_id else "reserveAvatarUpload",
        handler,
        event_id,
        touch_event=False,
        replay_transform=replay_attachment,
    )


class Reserve(CapabilityView):
    @extend_schema(
        operation_id="reserveUpload",
        request=s.UploadReserve,
        parameters=[IDEM],
        responses={201: s.AttachmentDTO, **ERRORS},
    )
    def post(self, request, event_id):
        return reserve_upload(request, event_id)


class AvatarReserve(CapabilityView):
    @extend_schema(
        operation_id="reserveAvatarUpload",
        request=s.UploadReserve,
        parameters=[IDEM],
        responses={201: s.AttachmentDTO, **ERRORS},
    )
    def post(self, request):
        return reserve_upload(request, None)


def upload_headers(request):
    raw = request.headers.get("Content-Length", "")
    digest = request.headers.get("X-Content-SHA256", "")
    if not re.fullmatch(r"[0-9]{1,8}", raw) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise DomainError("INVALID_UPLOAD_HEADERS", 422)
    length = int(raw)
    if not 1 <= length <= 20 * storage.MIB:
        raise DomainError("UPLOAD_TOO_LARGE", 422)
    return length, digest


class BinaryUploadParser(BaseParser):
    media_type = "application/octet-stream"

    def parse(self, stream, media_type=None, parser_context=None):
        request = parser_context["request"]
        length, digest = upload_headers(request)
        # Spool is owned by Django's ASGI request. Compute the actual digest even
        # for replay, without copying the request into memory.
        temporary = TemporaryFile()
        try:
            if storage.write_chunks(stream, temporary, length) != digest:
                raise DomainError("UPLOAD_DIGEST_MISMATCH", 422)
            temporary.seek(0)
        except BaseException:
            temporary.close()
            raise
        request.upload_stream = temporary
        return {"length": length, "digest": digest}


class Content(CapabilityView):
    parser_classes = [BinaryUploadParser]

    @extend_schema(
        operation_id="uploadContent",
        request={"application/octet-stream": OpenApiTypes.BINARY},
        parameters=[IDEM, MATCH, LENGTH, DIGEST],
        responses={200: s.AttachmentDTO, **ERRORS},
    )
    def put(self, request, attachment_id):
        require_user(request, verified=True)
        item = item_for(attachment_id)
        if request.user.pk != item.uploader_id:
            access.unavailable()
        access.can_read(item, request.user)
        upload_headers(request)

        def guard(user, event):
            current = item_for(attachment_id, lock=True)
            services.verify_upload(current, event, user)
            box["item"] = current

        def handler(user, event):
            current = box["item"]
            events.match(request, current)
            services.accept_content(
                current, request.upload_stream, request.data["length"], request.data["digest"]
            )
            return events.respond(attachment_data(current, user), current)

        box = {}
        try:
            return events.mutation(
                request,
                "uploadContent",
                handler,
                item.event_id,
                permission=None,
                guard=guard,
                replay_transform=replay_attachment,
                touch_event=False,
            )
        finally:
            if hasattr(request, "upload_stream"):
                request.upload_stream.close()


class Finalize(CapabilityView):
    @extend_schema(
        operation_id="finalizeUpload",
        request=s.UploadFinalize,
        parameters=[IDEM, MATCH],
        responses={200: s.AttachmentDTO, **ERRORS},
    )
    def post(self, request, attachment_id):
        require_user(request, verified=True)
        item = item_for(attachment_id)

        def guard(user, event):
            current = item_for(attachment_id, lock=True)
            services.verify_upload(current, event, user)
            box["item"] = current

        def handler(user, event):
            current = box["item"]
            events.match(request, current)
            services.finalize(current, parse(s.UploadFinalize, request)["sha256"])
            return events.respond(attachment_data(current, user), current)

        box = {}
        return events.mutation(
            request,
            "finalizeUpload",
            handler,
            item.event_id,
            permission=None,
            guard=guard,
            replay_transform=replay_attachment,
            touch_event=False,
        )


class AttachmentView(CapabilityView):
    @extend_schema(
        operation_id="getAttachment", parameters=[EVENT], responses={200: s.AttachmentDTO, **ERRORS}
    )
    def get(self, request, attachment_id):
        user = require_user(request, verified=True)
        item = item_for(attachment_id)
        access.can_read(item, user, request.query_params.get("event_id"))
        return events.respond(attachment_data(item, user), item)

    @extend_schema(
        operation_id="deleteAttachment",
        request=Reason,
        parameters=[IDEM, MATCH],
        responses={200: AckSerializer, **ERRORS},
    )
    def delete(self, request, attachment_id):
        require_user(request, verified=True)
        item = item_for(attachment_id)

        def guard(user, event):
            current = item_for(attachment_id, lock=True)
            owner = current.uploader_id == user.pk
            if not owner and (
                not event
                or not events.permissions(event, events.authorize(event, user)).get("media.delete.any")
            ):
                raise DomainError("ACCESS_DENIED", 403)
            if current.state not in {"deleting", "deleted"}:
                access.can_read(current, user)
            elif event:
                events.authorize(event, user)
            reason = parse(Reason, request).get("reason")
            if not owner and not reason:
                raise DomainError("MODERATION_REASON_REQUIRED", 422)
            box["item"] = current

        def handler(user, event):
            current = box["item"]
            events.match(request, current)
            if current.state in {"deleting", "deleted"}:
                access.unavailable()
            if current.binding_kind == "album" and current.bound_at:
                photo = AlbumPhoto.objects.filter(attachment=current, deleted=False).first()
                if photo:
                    photo.deleted = True
                    photo.caption = ""
                    photo.captured_at = None
                    events.save(photo)
                    bump_order(event)
            services.discard(Attachment.objects.filter(pk=current.pk))
            if current.binding_kind in {"message", "comment"} and current.bound_at:
                from discussions import services as discussions

                value = discussions.text_record(event, user, current.binding_kind, current.parent_id)
                has_file = Attachment.objects.filter(
                    binding_kind=current.binding_kind, parent_id=value.pk, state="ready"
                ).exists()
                if not value.body.strip() and not has_file:
                    value.deleted = True
                    events.save(value)
                    discussions.change(event, user, current.binding_kind + ".deleted", value)
            services.audit(event, user, "media.deleted", current.pk)
            services.changed(current)
            return Response({"ok": True})

        box = {}
        return events.mutation(
            request,
            "deleteAttachment",
            handler,
            item.event_id,
            permission=None,
            guard=guard,
            touch_event=False,
        )


class Download(BaseView):
    @extend_schema(
        operation_id="downloadAttachment",
        parameters=[EVENT, VARIANT, SAVE_FILE],
        responses={(200, "application/octet-stream"): OpenApiTypes.BINARY, **ERRORS},
    )
    def get(self, request, attachment_id):
        user = require_user(request, verified=True)
        item = item_for(attachment_id)
        access.can_read(item, user, request.query_params.get("event_id"))
        variant = request.query_params.get("variant", "file")
        if variant not in {"file", "thumbnail"}:
            raise DomainError("VALIDATION_ERROR", 422)
        if item.state != "ready" or (variant == "thumbnail" and not item.is_image):
            access.unavailable()
        directory = "ready" if variant == "file" else "derivatives"
        response = HttpResponse(content_type=item.mime)
        response["X-Accel-Redirect"] = f"/_protected-media/{directory}/{item.pk.hex}"
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        force_download = not item.is_image or request.query_params.get("download") == "1"
        response["Content-Disposition"] = content_disposition_header(force_download, item.display_name)
        return response


def order_for(event):
    return AlbumOrder.objects.get_or_create(event=event)[0]


def bump_order(event):
    order = order_for(event)
    events.save(order)
    return order


def edit_photo(event, user, photo, remove=False):
    member = access.album(event, user)
    own = photo.attachment.uploader_id == user.pk
    if not own and (not remove or not events.permissions(event, member).get("media.delete.any")):
        raise DomainError("ACCESS_DENIED", 403)
    if not remove:
        events.editable(event)
        if not event.modules.get("album"):
            raise DomainError("MODULE_DISABLED", 409)
    return own


def photo_data(photo, user, moderator=None):
    if moderator is None:
        member = access.album(photo.event, user)
        moderator = events.permissions(photo.event, member).get("media.delete.any", False)
    actions = ["delete"] if photo.attachment.uploader_id == user.pk or moderator else []
    if (
        photo.attachment.uploader_id == user.pk
        and photo.event.lifecycle in preparation.EDITABLE
        and photo.event.modules.get("album")
    ):
        actions.append("edit")
    return {
        "id": photo.pk,
        "etag": events.tag(photo),
        "caption": photo.caption,
        "captured_at": photo.captured_at,
        "attachment": access.summary(photo.attachment, user, moderator),
        "allowed_actions": actions,
    }


def photo_for(event, identifier):
    photo = (
        AlbumPhoto.objects.select_related("attachment", "event")
        .filter(
            event=event,
            pk=identifier,
            deleted=False,
            attachment__state="ready",
        )
        .first()
    )
    if not photo:
        access.unavailable()
    return photo


def album_read(request, event_id):
    user = require_user(request, verified=True)
    event = access.event_for(event_id)
    access.album(event, user)
    return event, user


def album_rows(event):
    return AlbumPhoto.objects.filter(event=event, deleted=False, attachment__state="ready").order_by(
        "sort_key", "pk"
    )


def album_data(event, user):
    member = access.album(event, user)
    rights = events.permissions(event, member)
    actions = []
    if event.modules.get("album") and event.lifecycle in preparation.EDITABLE:
        if rights.get("media.upload"):
            actions.append("create")
        if preparation.organizer(event, user):
            actions.append("reorder")
    order = AlbumOrder.objects.filter(event=event).first()
    return {
        "items": [
            photo_data(photo, user, rights.get("media.delete.any", False))
            for photo in album_rows(event).select_related("attachment", "event")
        ],
        "collection_etag": events.tag(order) if order else f'"album:{event.pk}:0"',
        "allowed_actions": actions,
    }


def replay_photo(user, event, body):
    access.album(event, user)
    return photo_data(photo_for(event, body["id"]), user)


class Photos(CapabilityView):
    @extend_schema(operation_id="listPhotos", responses={200: s.PhotoList, **ERRORS})
    def get(self, request, event_id):
        event, user = album_read(request, event_id)
        result = album_data(event, user)
        return Response(result, headers={"ETag": result["collection_etag"]})

    @extend_schema(
        operation_id="createPhoto",
        request=s.PhotoCreate,
        parameters=[IDEM],
        responses={201: s.PhotoDTO, **ERRORS},
    )
    def post(self, request, event_id):
        def guard(user, event):
            access.write_context(event, user, "album", event.pk, "album")

        def handler(user, event):
            values = parse(s.PhotoCreate, request)
            identifier = values.pop("attachment_id")
            rows = album_rows(event)
            if rows.count() >= 500:
                raise DomainError("ATTACHMENT_LIMIT", 422)
            last = rows.last()
            services.bind(event, user, "album", event.pk, "album", event.pk, [identifier], 500)
            item = item_for(identifier)
            photo = AlbumPhoto.objects.create(
                event=event,
                attachment=item,
                uploader=events.member_for(event, user),
                sort_key=last.sort_key + 1 if last else 0,
                **values,
            )
            bump_order(event)
            services.audit(event, user, "photo.created", photo.pk)
            services.changed(item)
            return events.respond(photo_data(photo, user), photo, status=201)

        return events.mutation(
            request,
            "createPhoto",
            handler,
            event_id,
            guard=guard,
            touch_event=False,
            replay_transform=replay_photo,
        )


class Photo(CapabilityView):
    @extend_schema(operation_id="getPhoto", responses={200: s.PhotoDTO, **ERRORS})
    def get(self, request, event_id, photo_id):
        event, user = album_read(request, event_id)
        photo = photo_for(event, photo_id)
        return events.respond(photo_data(photo, user), photo)

    def change(self, request, event_id, photo_id, remove):
        box = {}

        def guard(user, event):
            access.album(event, user)
            if remove:
                photo = (
                    AlbumPhoto.objects.select_related("attachment").filter(event=event, pk=photo_id).first()
                )
                if not photo:
                    access.unavailable()
            else:
                photo = photo_for(event, photo_id)
            own = edit_photo(event, user, photo, remove)
            reason = parse(Reason, request).get("reason") if remove else ""
            if remove and not own and not reason:
                raise DomainError("MODERATION_REASON_REQUIRED", 422)
            box["photo"] = photo

        def handler(user, event):
            photo = box["photo"]
            if photo.deleted:
                access.unavailable()
            events.match(request, photo)
            if remove:
                photo.deleted = True
                photo.caption = ""
                photo.captured_at = None
                services.discard(Attachment.objects.filter(pk=photo.attachment_id))
                bump_order(event)
            else:
                for field, value in parse(s.PhotoPatch, request).items():
                    setattr(photo, field, value)
            events.save(photo)
            services.audit(event, user, "photo.deleted" if remove else "photo.updated", photo.pk)
            services.changed(photo.attachment)
            return Response({"ok": True}) if remove else events.respond(photo_data(photo, user), photo)

        return events.mutation(
            request,
            "deletePhoto" if remove else "updatePhoto",
            handler,
            event_id,
            guard=guard,
            touch_event=False,
            replay_transform=None if remove else replay_photo,
        )

    @extend_schema(
        operation_id="updatePhoto",
        request=s.PhotoPatch,
        parameters=[IDEM, MATCH],
        responses={200: s.PhotoDTO, **ERRORS},
    )
    def patch(self, request, event_id, photo_id):
        return self.change(request, event_id, photo_id, False)

    @extend_schema(
        operation_id="deletePhoto",
        request=Reason,
        parameters=[IDEM, MATCH],
        responses={200: AckSerializer, **ERRORS},
    )
    def delete(self, request, event_id, photo_id):
        return self.change(request, event_id, photo_id, True)


class Reorder(CapabilityView):
    @extend_schema(
        operation_id="reorderPhotos",
        request=s.PhotoOrder,
        parameters=[IDEM, MATCH],
        responses={200: s.PhotoList, **ERRORS},
    )
    def put(self, request, event_id):
        def guard(user, event):
            access.album(event, user)
            events.editable(event)
            if not event.modules.get("album") or not preparation.organizer(event, user):
                raise DomainError("ACCESS_DENIED", 403)

        def handler(user, event):
            tag = album_data(event, user)["collection_etag"]
            if not request.headers.get("If-Match"):
                raise DomainError("PRECONDITION_REQUIRED", 428)
            if tag != request.headers["If-Match"]:
                raise DomainError("REVISION_CHANGED", 409)
            ids = parse(s.PhotoOrder, request)["ids"]
            rows = {row.pk: row for row in album_rows(event)}
            if len(ids) != len(rows) or set(ids) != set(rows):
                raise DomainError("INVALID_PHOTO_ORDER", 422)
            for position, identifier in enumerate(ids):
                photo = rows[identifier]
                photo.sort_key = position
                events.save(photo)
            bump_order(event)
            services.audit(event, user, "photo.reordered", event.pk)
            from realtime.events import record_event

            record_event(event, "event.media_updated")
            return Response(album_data(event, user))

        return events.mutation(
            request,
            "reorderPhotos",
            handler,
            event_id,
            guard=guard,
            touch_event=False,
            replay_transform=lambda user, event, body: album_data(event, user),
        )
