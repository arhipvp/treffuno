import codecs
import posixpath
import re
import socket
import struct
import warnings
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import pikepdf
from billiard.exceptions import SoftTimeLimitExceeded
from defusedxml import ElementTree
from django.conf import settings
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from .storage import CHUNK, MIB

FORMATS = {
    "jpg": ("image/jpeg", "JPEG"),
    "jpeg": ("image/jpeg", "JPEG"),
    "png": ("image/png", "PNG"),
    "webp": ("image/webp", "WEBP"),
    "heic": ("image/heic", "HEIF"),
    "heif": ("image/heif", "HEIF"),
    "pdf": ("application/pdf", "PDF"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "DOCX"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "XLSX"),
    "txt": ("text/plain", "TXT"),
}


class InvalidFile(Exception):
    pass


class ScannerUnavailable(Exception):
    pass


def scanner_response(connection):
    response = bytearray()
    while b"\0" not in response and len(response) < 8192:
        data = connection.recv(1024)
        if not data:
            break
        response.extend(data)
    if b"\0" not in response:
        raise ScannerUnavailable
    return bytes(response).split(b"\0", 1)[0].decode("ascii", errors="replace")


def scan(path):
    server = (settings.MEDIA_SCANNER_HOST, 3310)
    try:
        with socket.create_connection(server, timeout=4) as connection:
            connection.sendall(b"zVERSION\0")
            version = scanner_response(connection)
        database_date = version.split("/", 2)[-1]
        updated = datetime.strptime(database_date, "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
        if not timedelta(0) <= datetime.now(UTC) - updated <= timedelta(hours=24):
            raise ScannerUnavailable
        with socket.create_connection(server, timeout=6) as connection, path.open("rb") as file:
            connection.sendall(b"zINSTREAM\0")
            while chunk := file.read(CHUNK):
                connection.sendall(struct.pack("!I", len(chunk)) + chunk)
            connection.sendall(b"\0" * 4)
            result = scanner_response(connection)
        if result.endswith(" FOUND"):
            raise InvalidFile("MALWARE_DETECTED")
        if result != "stream: OK":
            raise ScannerUnavailable
    except (OSError, ValueError) as error:
        raise ScannerUnavailable from error


def image(source, fmt, output, thumbnail):
    register_heif_opener()
    Image.MAX_IMAGE_PIXELS = 40_000_000
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(source, formats=[fmt]) as incoming:
            if incoming.width * incoming.height > Image.MAX_IMAGE_PIXELS:
                raise InvalidFile("IMAGE_TOO_LARGE")
            if getattr(incoming, "is_animated", False) and fmt != "HEIF":
                raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")
            oriented = ImageOps.exif_transpose(incoming)
            mode = "RGBA" if "A" in oriented.getbands() or "transparency" in oriented.info else "RGB"
            pixels = oriented.convert(mode)
        pixels.info.clear()
        pixels.thumbnail((2560, 2560))
        pixels.save(output, format="WEBP", quality=86)
        pixels.thumbnail((400, 400))
        pixels.save(thumbnail, format="WEBP", quality=78)


PDF_KEYS = {
    "/JS",
    "/AA",
    "/OpenAction",
    "/EmbeddedFiles",
    "/EF",
    "/AF",
    "/XFA",
    "/RichMediaContent",
}
PDF_ACTIONS = {
    "/JavaScript",
    "/Launch",
    "/SubmitForm",
    "/ImportData",
    "/GoToR",
    "/GoToE",
    "/Rendition",
    "/URI",
    "/GoTo",
    "/GoTo3DView",
    "/Hide",
    "/Movie",
    "/Named",
    "/ResetForm",
    "/RichMediaExecute",
    "/SetOCGState",
    "/Sound",
    "/Thread",
    "/Trans",
}


def pdf(source):
    with pikepdf.open(source, attempt_recovery=False) as document:
        if document.is_encrypted or not 1 <= len(document.pages) <= 200:
            raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")
        stack = list(document.objects)
        seen = set()
        while stack:
            node = stack.pop()
            if not isinstance(node, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
                continue
            if node.is_indirect:
                if node.objgen in seen:
                    continue
                seen.add(node.objgen)
            if isinstance(node, pikepdf.Array):
                stack.extend(node)
                continue
            if (
                PDF_KEYS.intersection(node.keys())
                or str(node.get("/Type", "")) == "/Action"
                or str(node.get("/S", "")) in PDF_ACTIONS
                or str(node.get("/Type", "")) == "/EmbeddedFile"
            ):
                raise InvalidFile("ACTIVE_DOCUMENT")
            if str(node.get("/Subtype", "")) in {"/FileAttachment", "/RichMedia", "/Movie", "/Sound", "/3D"}:
                raise InvalidFile("ACTIVE_DOCUMENT")
            stack.extend(node.values())


def office(source, fmt):
    root = "word" if fmt == "DOCX" else "xl"
    main = "word/document.xml" if fmt == "DOCX" else "xl/workbook.xml"
    main_type = {
        "DOCX": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        "XLSX": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    }[fmt]
    main_tag = (
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document"
        if fmt == "DOCX"
        else "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}workbook"
    )
    with zipfile.ZipFile(source) as container:
        parts = container.infolist()
        names = {part.filename for part in parts}
        if len(parts) > 2000 or len(names) != len(parts) or sum(part.file_size for part in parts) > 100 * MIB:
            raise InvalidFile("DOCUMENT_TOO_LARGE")
        if not {"[Content_Types].xml", "_rels/.rels", main} <= names:
            raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")
        has_main_type = False
        has_main_relation = False
        for part in parts:
            name = part.filename
            path = PurePosixPath(unquote(name))
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in name
                or unquote(name) != name
                or ":" in name
                or part.flag_bits & 1
                or (part.external_attr >> 16) & 0o170000 == 0o120000
                or path.parts[0] not in {"[Content_Types].xml", "_rels", "docProps", root}
                or re.search(r"vba|macro|activex|embeddings|externalLinks|connections|oleObject", name, re.I)
            ):
                raise InvalidFile("ACTIVE_DOCUMENT")
            if not name.endswith((".xml", ".rels", ".png", ".jpeg", ".jpg", ".gif")) and not part.is_dir():
                raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")
            if name.endswith((".xml", ".rels")):
                with container.open(part) as xml:
                    nodes = ElementTree.iterparse(xml, events=("start", "end"))
                    _, document_root = next(nodes)
                    if name == main and document_root.tag != main_tag:
                        raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")
                    for phase, element in nodes:
                        if phase != "end":
                            continue
                        tag = element.tag.rsplit("}", 1)[-1]
                        attributes = str(element.attrib)
                        if re.search(r"macroEnabled|oleObject|activeX|externalLink", attributes, re.I):
                            raise InvalidFile("ACTIVE_DOCUMENT")
                        if tag in {"instrText", "fldSimple"} and re.search(
                            r"\b(DDE|DDEAUTO|INCLUDETEXT|INCLUDEPICTURE)\b",
                            " ".join((element.text or "", attributes)),
                            re.I,
                        ):
                            raise InvalidFile("ACTIVE_DOCUMENT")
                        if name == "[Content_Types].xml" and element.get("PartName") == "/" + main:
                            has_main_type = element.get("ContentType") == main_type
                        if name.endswith(".rels") and tag == "Relationship":
                            target = relationship_target(name, element, names)
                            if name == "_rels/.rels" and element.get("Type", "").endswith("/officeDocument"):
                                has_main_relation = target == main
                        element.clear()
        if not has_main_type or not has_main_relation or container.testzip():
            raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")


def relationship_target(name, element, names):
    url = urlsplit(unquote(element.get("Target", "")))
    if (
        element.get("TargetMode", "Internal").lower() != "internal"
        or url.scheme
        or url.netloc
        or url.query
        or "\\" in url.path
        or not url.path
    ):
        raise InvalidFile("ACTIVE_DOCUMENT")
    root = PurePosixPath(name).parent.parent
    target = posixpath.normpath(url.path.lstrip("/") if url.path.startswith("/") else root / url.path)
    if target not in names:
        raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")
    return target


def validate(source, fmt, output, thumbnail):
    scan(source)
    try:
        if fmt in {"JPEG", "PNG", "WEBP", "HEIF"}:
            image(source, fmt, output, thumbnail)
        elif fmt == "PDF":
            pdf(source)
        elif fmt in {"DOCX", "XLSX"}:
            office(source, fmt)
        else:
            decoder = codecs.getincrementaldecoder("utf-8")()
            with source.open("rb") as file:
                while chunk := file.read(CHUNK):
                    if b"\0" in chunk:
                        raise InvalidFile("UNSUPPORTED_MEDIA_TYPE")
                    decoder.decode(chunk)
                decoder.decode(b"", final=True)
    except (InvalidFile, SoftTimeLimitExceeded, OSError):
        raise
    except Exception as error:
        raise InvalidFile("UNSUPPORTED_MEDIA_TYPE") from error
