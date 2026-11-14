import hashlib
import os
import shutil
from pathlib import Path

from django.conf import settings
from django.db.models import Sum

from accounts.http import DomainError

from .models import Attachment, QuotaLock

MIB = 1024**2
CHUNK = 64 * 1024


def blob(item, kind):
    return Path(settings.PRIVATE_STORAGE_ROOT, kind, item.pk.hex)


def check_capacity(item, additional):
    QuotaLock.objects.select_for_update().get_or_create(pk=1)
    if additional <= 0:
        return
    check_disk()
    records = Attachment.objects.exclude(pk=item.pk)
    limits = [
        (records, settings.MEDIA_TOTAL_LIMIT),
        (records.filter(uploader_id=item.uploader_id), settings.MEDIA_ACCOUNT_LIMIT),
    ]
    if item.event_id:
        limits.append((records.filter(event_id=item.event_id), settings.MEDIA_EVENT_LIMIT))
    for query, ceiling in limits:
        if (query.aggregate(total=Sum("allocated_bytes"))["total"] or 0) + additional > ceiling:
            raise DomainError("MEDIA_QUOTA_EXCEEDED", 422)


def check_disk():
    for kind in ("quarantine", "ready", "derivatives"):
        try:
            disk = shutil.disk_usage(Path(settings.PRIVATE_STORAGE_ROOT, kind))
        except OSError as error:
            raise DomainError("STORAGE_UNAVAILABLE", 507) from error
        if disk.free < disk.total // 5:
            raise DomainError("STORAGE_UNAVAILABLE", 507)


def write_chunks(source, target, expected):
    digest = hashlib.sha256()
    count = 0
    while chunk := source.read(CHUNK):
        count += len(chunk)
        if count > expected:
            raise DomainError("UPLOAD_LENGTH_MISMATCH", 422)
        digest.update(chunk)
        target.write(chunk)
    if count != expected:
        raise DomainError("UPLOAD_LENGTH_MISMATCH", 422)
    return digest.hexdigest()


def publish(source, target):
    # Both the temporary name and rename are inside the destination volume.
    temporary = target.with_suffix(".part")
    try:
        with source.open("rb") as incoming, temporary.open("wb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, CHUNK)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        temporary.chmod(0o644)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def purge(item):
    for kind in ("quarantine", "ready", "derivatives"):
        target = blob(item, kind)
        target.unlink(missing_ok=True)
        target.with_suffix(".part").unlink(missing_ok=True)
