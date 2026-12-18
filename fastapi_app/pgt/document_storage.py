"""Private PGT evidence bytes, bounded format checks, and ClamAV scanning.

Storage backends (exactly one):
- Local single-host: PGT_EVIDENCE_LOCAL_ROOT (absolute private directory).
- Private encrypted S3-compatible object storage: set PGT_EVIDENCE_S3_BUCKET
  (and related vars). Requires optional dependency ``boto3``. Objects are
  written with server-side encryption (AES256 by default, or aws:kms when
  PGT_EVIDENCE_S3_KMS_KEY_ID is set). Endpoint override supports private
  MinIO / S3-compatible appliances; this module never provisions cloud
  resources or uses production credentials by default.

Local adapter notes: Pre-create PGT_EVIDENCE_LOCAL_ROOT outside any checkout
and web root, on a private, persistent filesystem supporting hard links. On
Unix it must be owned by the service user with no group/other access
(e.g. 0700); on Windows grant only the service identity and trusted
administrators access using ACLs.

PGT_EVIDENCE_MAX_FILE_BYTES defaults to 10 MiB. Office uploads are limited
to macro-free DOCX/XLSX with internal package relationships and XML or raster
parts; encrypted documents, embedded packages, and external relationships
are unsupported. The format checks are not a substitute for malware scanning.

Configure either PGT_EVIDENCE_CLAMD_SOCKET (absolute Unix socket path) or
PGT_EVIDENCE_CLAMD_PORT (TCP port on 127.0.0.1), and optionally
PGT_EVIDENCE_CLAMD_TIMEOUT_SECONDS (default 10, max 120). Production must use
a real ClamAV ``clamd`` with current signatures — not the local loopback stub.
The caller must only serve documents whose scan status is clean. When scanning
is unavailable the status remains ``unscanned`` (never treated as clean).
"""

from __future__ import annotations

import hashlib
import math
import os
import posixpath
import re
import socket
import stat
import struct
import tempfile
import time
import unicodedata
import uuid
import zipfile
import zlib
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, Literal, Optional, Protocol
from xml.parsers import expat


_CHUNK = 64 * 1024
_MIB = 1024 * 1024
_DEFAULT_MAX_BYTES = 10 * _MIB
_MAX_ZIP_MEMBERS = 512
_MAX_ZIP_DIRECTORY = 2 * _MIB
_MAX_ZIP_PART = 16 * _MIB
_MAX_ZIP_EXPANDED = 64 * _MIB
_MAX_PART_RATIO = 250
_MAX_XML_ELEMENTS = 500_000
_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_OFFICE_MAIN = {
    ".docx": ("word/document.xml", _MEDIA_TYPES[".docx"] + ".main+xml", "wordprocessingml", "document", "body"),
    ".xlsx": ("xl/workbook.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
              "spreadsheetml", "workbook", "sheets"),
}
_PACKAGE_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_DOCUMENT_REL_TYPES = {
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument",
}
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}
_UNSUPPORTED_XML_NAMES = {"activex", "altchunk", "bindata", "control", "oleobject", "oleobjects"}
_UNSUPPORTED_PART = re.compile(r"macroenabled|vbaproject|vbadata|activex|oleobject|attachedtemplate|customui")
_PART_SEGMENT = re.compile(r"[A-Za-z0-9_.-]+")
_UNSAFE_FILENAME = frozenset('<>:"/\\|?*')
_DEVICE_FILENAME = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.IGNORECASE)
_IGNORABLE_PDF_END = rb"[\x09\x0a\x0c\x0d\x20]"
_PDF_ROOT = re.compile(rb"/Root\s+[1-9][0-9]*\s+[0-9]+\s+R\b")

ScanStatus = Literal["clean", "unscanned", "rejected"]


class EvidenceStorageError(RuntimeError):
    """Evidence storage is not available or the requested operation failed."""


class EvidenceValidationError(ValueError):
    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


class EvidenceStorage(Protocol):
    def put(self, key: uuid.UUID, source: BinaryIO) -> None: ...

    def open(self, key: uuid.UUID) -> AbstractContextManager[BinaryIO]: ...

    def remove(self, key: uuid.UUID) -> None: ...


@dataclass(frozen=True)
class PreparedUpload:
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    stream: BinaryIO


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


class _LocalEvidenceStorage:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, key: uuid.UUID) -> Path:
        if not isinstance(key, uuid.UUID):
            raise EvidenceStorageError("Evidence storage requires a UUID key.")
        return self._root / str(key)

    def put(self, key: uuid.UUID, source: BinaryIO) -> None:
        destination = self._path(key)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".upload-", dir=self._root, delete=False
            ) as output:
                temporary = Path(output.name)
                while chunk := source.read(_CHUNK):
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            # Publish atomically without replacing an existing file or link.
            os.link(temporary, destination)
        except (OSError, ValueError) as exc:
            raise EvidenceStorageError("Could not store evidence bytes.") from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # The directory is private. A cleanup failure doesn't undo publication.
                    pass

    @contextmanager
    def open(self, key: uuid.UUID) -> Iterator[BinaryIO]:
        path = self._path(key)
        fd = None
        try:
            before = path.lstat()
            if _is_link(before) or not stat.S_ISREG(before.st_mode):
                raise EvidenceStorageError("Evidence bytes are not a regular file.")
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
            after = os.fstat(fd)
            if not stat.S_ISREG(after.st_mode) or not os.path.samestat(before, after):
                raise EvidenceStorageError("Evidence bytes are not a regular file.")
            reader = os.fdopen(fd, "rb")
            fd = None
        except OSError as exc:
            raise EvidenceStorageError("Could not open evidence bytes.") from exc
        finally:
            if fd is not None:
                os.close(fd)
        with reader:
            yield reader

    def remove(self, key: uuid.UUID) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as exc:
            raise EvidenceStorageError("Could not remove evidence bytes.") from exc


class _S3EvidenceStorage:
    """Private encrypted S3-compatible EvidenceStorage (multi-host ready)."""

    def __init__(
        self,
        *,
        client: Any,
        bucket: str,
        prefix: str,
        sse: str,
        kms_key_id: Optional[str],
    ) -> None:
        self._client = client
        self._bucket = bucket
        self._prefix = prefix.strip("/")
        self._sse = sse
        self._kms_key_id = kms_key_id

    def _key(self, key: uuid.UUID) -> str:
        if not isinstance(key, uuid.UUID):
            raise EvidenceStorageError("Evidence storage requires a UUID key.")
        if self._prefix:
            return f"{self._prefix}/{key}"
        return str(key)

    def _sse_args(self) -> Dict[str, str]:
        args: Dict[str, str] = {"ServerSideEncryption": self._sse}
        if self._sse == "aws:kms" and self._kms_key_id:
            args["SSEKMSKeyId"] = self._kms_key_id
        return args

    def put(self, key: uuid.UUID, source: BinaryIO) -> None:
        try:
            self._client.upload_fileobj(
                source,
                self._bucket,
                self._key(key),
                ExtraArgs=self._sse_args(),
            )
        except Exception as exc:  # noqa: BLE001 — surface as storage outage
            raise EvidenceStorageError("Could not store evidence bytes.") from exc

    @contextmanager
    def open(self, key: uuid.UUID) -> Iterator[BinaryIO]:
        temporary = tempfile.SpooledTemporaryFile(max_size=8 * _MIB)
        try:
            self._client.download_fileobj(self._bucket, self._key(key), temporary)
            temporary.seek(0)
        except Exception as exc:  # noqa: BLE001
            temporary.close()
            raise EvidenceStorageError("Could not open evidence bytes.") from exc
        try:
            yield temporary
        finally:
            temporary.close()

    def remove(self, key: uuid.UUID) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=self._key(key))
        except Exception as exc:  # noqa: BLE001
            raise EvidenceStorageError("Could not remove evidence bytes.") from exc

    @classmethod
    def from_env(cls) -> "_S3EvidenceStorage":
        bucket = (os.environ.get("PGT_EVIDENCE_S3_BUCKET") or "").strip()
        if not bucket:
            raise EvidenceStorageError("PGT_EVIDENCE_S3_BUCKET is required for S3 evidence storage.")
        try:
            import boto3  # type: ignore[import-untyped]
            from botocore.config import Config  # type: ignore[import-untyped]
        except ImportError as exc:
            raise EvidenceStorageError(
                "boto3 is required when PGT_EVIDENCE_S3_BUCKET is configured."
            ) from exc
        region = (os.environ.get("PGT_EVIDENCE_S3_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "").strip()
        endpoint = (os.environ.get("PGT_EVIDENCE_S3_ENDPOINT_URL") or "").strip() or None
        prefix = (os.environ.get("PGT_EVIDENCE_S3_PREFIX") or "pgt-evidence").strip()
        sse = (os.environ.get("PGT_EVIDENCE_S3_SSE") or "AES256").strip()
        kms_key = (os.environ.get("PGT_EVIDENCE_S3_KMS_KEY_ID") or "").strip() or None
        if sse not in {"AES256", "aws:kms"}:
            raise EvidenceStorageError("PGT_EVIDENCE_S3_SSE must be AES256 or aws:kms.")
        if sse == "aws:kms" and not kms_key:
            raise EvidenceStorageError("PGT_EVIDENCE_S3_KMS_KEY_ID is required when SSE is aws:kms.")
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if endpoint else "auto"},
        )
        client = boto3.client(
            "s3",
            region_name=region or None,
            endpoint_url=endpoint,
            config=config,
        )
        return cls(client=client, bucket=bucket, prefix=prefix, sse=sse, kms_key_id=kms_key)


def get_storage() -> EvidenceStorage:
    if (os.environ.get("PGT_EVIDENCE_S3_BUCKET") or "").strip():
        if (os.environ.get("PGT_EVIDENCE_LOCAL_ROOT") or "").strip():
            raise EvidenceStorageError(
                "Configure either PGT_EVIDENCE_S3_BUCKET or PGT_EVIDENCE_LOCAL_ROOT, not both."
            )
        return _S3EvidenceStorage.from_env()

    configured = os.environ.get("PGT_EVIDENCE_LOCAL_ROOT")
    if not configured or not Path(configured).is_absolute():
        raise EvidenceStorageError("PGT_EVIDENCE_LOCAL_ROOT must be an absolute private directory.")
    candidate = Path(configured)
    try:
        info = candidate.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise EvidenceStorageError("Evidence storage root must be a real directory.")
        root = candidate.resolve(strict=True)
        package_root = Path(__file__).resolve().parents[2]
        repository_root = next(
            (
                directory
                for directory in (package_root, *package_root.parents)
                if (directory / ".git").exists()
            ),
            None,
        )
        if root == package_root or package_root in root.parents:
            raise EvidenceStorageError("Evidence storage root must be outside the application package.")
        if repository_root is not None and (
            root == repository_root or repository_root in root.parents
        ):
            raise EvidenceStorageError("Evidence storage root must be outside source repositories.")
        if (root / ".git").exists():
            raise EvidenceStorageError("Evidence storage root must be outside source repositories.")
        if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise EvidenceStorageError("Evidence storage root must be private and owned by the service user.")
    except (OSError, ValueError) as exc:
        raise EvidenceStorageError("Evidence storage root is unavailable.") from exc
    return _LocalEvidenceStorage(root)


def _max_file_bytes() -> int:
    raw = os.environ.get("PGT_EVIDENCE_MAX_FILE_BYTES", str(_DEFAULT_MAX_BYTES))
    try:
        limit = int(raw)
        if limit <= 0:
            raise ValueError
    except ValueError as exc:
        raise EvidenceStorageError("PGT_EVIDENCE_MAX_FILE_BYTES must be a positive integer.") from exc
    return limit


def _upload_filename(filename: str) -> tuple[str, str]:
    filename = unicodedata.normalize("NFC", filename)
    if (
        not filename or len(filename) > 255 or filename != filename.strip()
        or filename.startswith(".") or filename.endswith(".")
        or any(c in _UNSAFE_FILENAME or unicodedata.category(c).startswith("C") for c in filename)
        or _DEVICE_FILENAME.fullmatch(filename.split(".", 1)[0].rstrip())
        or len(filename.encode("utf-8")) > 255
    ):
        raise EvidenceValidationError("Provide a safe filename without paths, controls, or reserved names.")
    suffix = Path(filename).suffix.lower()
    if suffix not in _MEDIA_TYPES:
        raise EvidenceValidationError("Only PDF, macro-free DOCX, and macro-free XLSX evidence is supported.")
    return filename, suffix


@contextmanager
def prepare_upload(source: BinaryIO, filename: str) -> Iterator[PreparedUpload]:
    """Read from the source's current position; the returned spool is context-owned."""
    filename, suffix = _upload_filename(filename)
    limit = _max_file_bytes()
    with tempfile.SpooledTemporaryFile(max_size=_MIB, mode="w+b") as spool:
        digest = hashlib.sha256()
        size = 0
        while chunk := source.read(min(_CHUNK, limit - size + 1)):
            size += len(chunk)
            if size > limit:
                raise EvidenceValidationError(f"Evidence exceeds the {limit}-byte upload limit.", status_code=413)
            digest.update(chunk)
            spool.write(chunk)
        if not size:
            raise EvidenceValidationError("Evidence file is empty.")
        spool.seek(0)
        if suffix == ".pdf":
            _validate_pdf(spool, size)
        else:
            _validate_office(spool, size, suffix)
        spool.seek(0)
        yield PreparedUpload(filename, _MEDIA_TYPES[suffix], size, digest.hexdigest(), spool)


def _validate_pdf(stream: BinaryIO, size: int) -> None:
    invalid = "Evidence must be a structurally valid, unencrypted PDF."
    if not re.match(rb"%PDF-(?:1\.[0-7]|2\.0)[\r\n]", stream.read(16)):
        raise EvidenceValidationError(invalid)
    tail_at = max(0, size - _CHUNK)
    stream.seek(tail_at)
    tail = stream.read()
    end = re.search(rb"(?m)^[\t ]*startxref\s+([0-9]{1,20})\s+%%EOF" + _IGNORABLE_PDF_END + rb"*\Z", tail)
    if not end:
        raise EvidenceValidationError(invalid)
    xref_at = int(end[1])
    startxref_at = tail_at + end.start()
    if not 8 <= xref_at < startxref_at:
        raise EvidenceValidationError(invalid)
    stream.seek(xref_at)
    xref = stream.read(min(_CHUNK, startxref_at - xref_at))
    if re.match(rb"xref\s+\d+\s+[1-9]\d*\s+\d{10}\s+\d{5}\s+[nf]\b", xref):
        xref_tail = tail[max(0, xref_at - tail_at):end.start()]
        trailer = re.search(rb"\btrailer\s*<<(.+?)>>\s*\Z", xref_tail, flags=re.DOTALL)
    elif re.match(rb"[1-9]\d*\s+\d+\s+obj\b", xref):
        trailer = re.match(rb"[1-9]\d*\s+\d+\s+obj\s*<<(.+?)>>\s*stream(?:\r\n|\n)", xref, flags=re.DOTALL)
        if not trailer or not re.search(rb"/Type\s*/XRef\b", trailer[1]) or not re.search(
            rb"\bendstream\s+endobj\s*\Z", tail[:end.start()]
        ):
            raise EvidenceValidationError(invalid)
    else:
        raise EvidenceValidationError(invalid)
    if not trailer or not _PDF_ROOT.search(trailer[1]) or re.search(rb"/Encrypt\b", trailer[1]):
        raise EvidenceValidationError(invalid)


def _bad_office(detail: str) -> EvidenceValidationError:
    return EvidenceValidationError(f"Office evidence must be a valid, macro-free DOCX or XLSX: {detail}.")


def _safe_part_name(name: str) -> bool:
    if chr(92) in name or len(name) > 240:
        return False
    return name == "[Content_Types].xml" or all(
        segment not in (".", "..") and _PART_SEGMENT.fullmatch(segment)
        for segment in name.split("/")
    )


def _validate_zip_end(stream: BinaryIO, size: int) -> int:
    if size < 22 or stream.read(4) != b"PK\x03\x04":
        raise _bad_office("invalid ZIP package")
    stream.seek(-22, os.SEEK_END)
    signature, disk, directory_disk, on_disk, count, length, offset, comment = struct.unpack(
        "<4s4H2LH", stream.read(22)
    )
    if (
        signature != b"PK\x05\x06" or disk or directory_disk or on_disk != count or comment
        or not 1 <= count <= _MAX_ZIP_MEMBERS or not 1 <= length <= _MAX_ZIP_DIRECTORY
        or offset + length != size - 22
    ):
        raise _bad_office("unsupported or oversized ZIP directory")
    return count


def _zip_parts(archive: zipfile.ZipFile, count: int) -> dict[str, zipfile.ZipInfo]:
    infos = archive.infolist()
    if len(infos) != count:
        raise _bad_office("invalid ZIP member count")
    expanded = 0
    seen: set[str] = set()
    parts = {}
    for member in infos:
        original = member.orig_filename
        directory = original.endswith("/")
        name = original[:-1] if directory else original
        lower = name.lower()
        if (
            original != member.filename or not _safe_part_name(name) or lower in seen
            or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
            or member.flag_bits & (0x0001 | 0x0040 | 0x2000)
            or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        ):
            raise _bad_office("unsafe, duplicate, encrypted, or unsupported ZIP member")
        seen.add(lower)
        if directory and member.file_size:
            raise _bad_office("invalid ZIP directory entry")
        if not directory:
            if _UNSUPPORTED_PART.search(lower) or any(
                segment in ("embeddings", "externallinks", "macrosheets", "dialogsheets") for segment in lower.split("/")
            ):
                raise _bad_office("active content and embedded packages are not supported")
            if Path(lower).suffix not in {".xml", ".rels", *_IMAGE_TYPES}:
                # The root relationships filename is literally ".rels".
                if name != "_rels/.rels":
                    raise _bad_office("unsupported part or nested archive")
            parts[name] = member
        expanded += member.file_size
        if (
            expanded > _MAX_ZIP_EXPANDED or member.file_size > _MAX_ZIP_PART
            or member.file_size > max(128 * 1024, member.compress_size * _MAX_PART_RATIO)
        ):
            raise _bad_office("ZIP expansion exceeds allowed limits")
    return parts


def _xml_part(reader: BinaryIO, start, budget: list[int]) -> None:
    parser = expat.ParserCreate(namespace_separator=" ")
    depth = 0

    def start_element(tag: str, attrs: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        budget[0] -= 1
        if depth > 128 or budget[0] < 0:
            raise _bad_office("XML complexity exceeds allowed limits")
        if tag.rsplit(" ", 1)[-1].lower() in _UNSUPPORTED_XML_NAMES:
            raise _bad_office("embedded objects or active content are not supported")
        start(depth, tag, attrs)

    def end_element(_tag: str) -> None:
        nonlocal depth
        depth -= 1

    def reject_dtd(*_args) -> None:
        raise _bad_office("XML DTDs and entities are not supported")

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.StartDoctypeDeclHandler = reject_dtd
    parser.ExternalEntityRefHandler = reject_dtd
    while chunk := reader.read(_CHUNK):
        parser.Parse(chunk, False)
    parser.Parse(b"", True)


def _content_types(
    archive: zipfile.ZipFile, parts: dict[str, zipfile.ZipInfo], budget: list[int]
) -> dict[str, str]:
    overrides: dict[str, str] = {}
    defaults: dict[str, str] = {}

    def start(depth: int, tag: str, attrs: dict[str, str]) -> None:
        if depth == 1 and tag == _PACKAGE_TYPES + " Types":
            return
        if depth != 2 or tag not in (_PACKAGE_TYPES + " Override", _PACKAGE_TYPES + " Default"):
            raise _bad_office("invalid content type manifest")
        content_type = attrs.get("ContentType", "").lower()
        if not content_type or _UNSUPPORTED_PART.search(content_type):
            raise _bad_office("unsupported content type")
        if tag.endswith(" Override"):
            name = attrs.get("PartName", "")
            if not name.startswith("/") or name[1:] not in parts or name[1:] in overrides:
                raise _bad_office("invalid content type override")
            overrides[name[1:]] = content_type
        else:
            extension = "." + attrs.get("Extension", "").lower()
            if extension in defaults or not _PART_SEGMENT.fullmatch(extension[1:]):
                raise _bad_office("invalid content type default")
            defaults[extension] = content_type

    with archive.open(parts["[Content_Types].xml"]) as reader:
        _xml_part(reader, start, budget)
    return {
        name: overrides.get(name, defaults.get(".rels" if name == "_rels/.rels" else Path(name).suffix.lower(), ""))
        for name in parts if name != "[Content_Types].xml"
    }


def _relationships_handler(name: str, parts: dict[str, zipfile.ZipInfo], root_targets: list[str]):
    directory, _, filename = name.rpartition("/")
    base, _, folder = directory.rpartition("/")
    if folder != "_rels" or name != "_rels/.rels" and posixpath.join(base, filename[:-5]) not in parts:
        raise _bad_office("invalid relationship part name")
    ids: set[str] = set()

    def start(depth: int, tag: str, attrs: dict[str, str]) -> None:
        if depth == 1 and tag == _PACKAGE_RELS + " Relationships":
            return
        if depth != 2 or tag != _PACKAGE_RELS + " Relationship":
            raise _bad_office("invalid relationships")
        target = attrs.get("Target", "")
        kind = attrs.get("Type", "")
        rel_id = attrs.get("Id", "")
        if (
            not target or not kind or not rel_id or rel_id in ids or _UNSUPPORTED_PART.search(kind.lower())
            or kind.lower().endswith(("/package", "/externallink", "/afchunk"))
            or attrs.get("TargetMode", "Internal") != "Internal"
        ):
            raise _bad_office("external, active, or malformed relationship")
        ids.add(rel_id)
        # Relative parent segments are allowed by OPC, but cannot leave the ZIP.
        if any(not _PART_SEGMENT.fullmatch(segment) for segment in (target[1:] if target.startswith("/") else target).split("/")):
            raise _bad_office("unsafe relationship target")
        resolved = posixpath.normpath(target[1:] if target.startswith("/") else posixpath.join(base, target))
        if resolved not in parts or resolved == "[Content_Types].xml":
            raise _bad_office("missing or unsafe relationship target")
        if name == "_rels/.rels" and kind in _DOCUMENT_REL_TYPES:
            root_targets.append(resolved)

    return start


def _check_raster(reader: BinaryIO, suffix: str) -> None:
    first = reader.read(24)
    tail = first[-12:]
    while chunk := reader.read(_CHUNK):
        tail = (tail + chunk)[-12:]
    if suffix == ".png":
        valid = first.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR") and tail == b"\x00\x00\x00\x00IEND\xaeB`\x82"
    elif suffix == ".gif":
        valid = len(first) >= 14 and first.startswith((b"GIF87a", b"GIF89a")) and tail.endswith(b";")
    else:
        valid = len(first) >= 4 and first.startswith(b"\xff\xd8\xff") and tail.endswith(b"\xff\xd9")
    if not valid:
        raise _bad_office("invalid raster image part")


def _validate_office(stream: BinaryIO, size: int, suffix: str) -> None:
    main, expected_mime, edition, root_tag, required_child = _OFFICE_MAIN[suffix]
    namespaces = (
        f"http://schemas.openxmlformats.org/{edition}/2006/main ",
        f"http://purl.oclc.org/ooxml/{edition}/main ",
    )
    content_seen = False
    root_targets: list[str] = []
    budget = [_MAX_XML_ELEMENTS]

    def check_main(depth: int, tag: str, _attrs: dict[str, str]) -> None:
        nonlocal content_seen
        if depth == 1 and not any(tag == ns + root_tag for ns in namespaces):
            raise _bad_office("document type does not match the filename")
        if depth == 2 and any(tag == ns + required_child for ns in namespaces):
            content_seen = True

    try:
        count = _validate_zip_end(stream, size)
        with zipfile.ZipFile(stream) as archive:
            parts = _zip_parts(archive, count)
            if not {"[Content_Types].xml", "_rels/.rels", main} <= parts.keys():
                raise _bad_office("required Office parts are missing")
            declared = _content_types(archive, parts, budget)
            if declared[main] != expected_mime:
                raise _bad_office("document type does not match the filename")
            for name, mime in declared.items():
                ext = ".rels" if name == "_rels/.rels" else Path(name).suffix.lower()
                with archive.open(parts[name]) as reader:
                    if ext in _IMAGE_TYPES and mime == _IMAGE_TYPES[ext]:
                        _check_raster(reader, ext)
                    elif ext == ".rels" and mime == "application/vnd.openxmlformats-package.relationships+xml":
                        _xml_part(reader, _relationships_handler(name, parts, root_targets), budget)
                    elif ext == ".xml" and (
                        mime in ("application/xml", "text/xml") or mime.endswith("+xml")
                        and mime.startswith(("application/vnd.openxmlformats-", "application/vnd.ms-"))
                    ):
                        _xml_part(reader, check_main if name == main else lambda *_: None, budget)
                    else:
                        raise _bad_office("unsupported or mismatched part content type")
            if root_targets != [main] or not content_seen:
                raise _bad_office("required Office document structure is missing")
    except (ValueError, KeyError, OSError, EOFError, RuntimeError, zipfile.BadZipFile, expat.ExpatError, zlib.error) as exc:
        if isinstance(exc, EvidenceValidationError):
            raise
        raise _bad_office("malformed ZIP or XML package") from exc


def _clamd_scan(stream: BinaryIO) -> ScanStatus:
    unix_socket = os.environ.get("PGT_EVIDENCE_CLAMD_SOCKET")
    port = os.environ.get("PGT_EVIDENCE_CLAMD_PORT")
    if bool(unix_socket) == bool(port):
        return "unscanned"
    timeout = float(os.environ.get("PGT_EVIDENCE_CLAMD_TIMEOUT_SECONDS", "10"))
    if not math.isfinite(timeout) or not 0 < timeout <= 120:
        return "unscanned"
    if unix_socket:
        if not Path(unix_socket).is_absolute() or not hasattr(socket, "AF_UNIX"):
            return "unscanned"
        family, address = socket.AF_UNIX, unix_socket
    else:
        port_number = int(port)
        if not 1 <= port_number <= 65535:
            return "unscanned"
        family, address = socket.AF_INET, ("127.0.0.1", port_number)
    deadline = time.monotonic() + timeout
    with socket.socket(family, socket.SOCK_STREAM) as scanner:
        def remaining() -> None:
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError("ClamAV scan deadline expired.")
            scanner.settimeout(seconds)

        remaining()
        scanner.connect(address)
        remaining()
        scanner.sendall(b"zINSTREAM\0")
        while chunk := stream.read(_CHUNK):
            remaining()
            scanner.sendall(struct.pack("!I", len(chunk)) + chunk)
        remaining()
        scanner.sendall(b"\0" * 4)
        # Single-command clamd sessions close after one NUL-terminated result.
        response = bytearray()
        while len(response) <= 512:
            remaining()
            packet = scanner.recv(513 - len(response))
            if not packet:
                break
            response.extend(packet)
    if response == b"stream: OK\0":
        return "clean"
    if re.fullmatch(rb"stream: [A-Za-z0-9][A-Za-z0-9._:()\-]{0,255} FOUND\0", response):
        return "rejected"
    return "unscanned"


def scan_upload(stream: BinaryIO) -> ScanStatus:
    """Scan all bytes from offset zero and leave the reader rewound, even on failure."""
    status: ScanStatus = "unscanned"
    try:
        stream.seek(0)
        status = _clamd_scan(stream)
    except (OSError, ValueError, OverflowError):
        pass
    try:
        stream.seek(0)
    except (OSError, ValueError):
        return "unscanned"
    return status
