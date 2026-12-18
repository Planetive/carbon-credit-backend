import hashlib
import io
import os
import socket
import stat
import struct
import threading
import uuid
import zipfile
from concurrent.futures import Future
from pathlib import Path

import pytest

from fastapi_app.pgt import document_storage as evidence


_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OFFICE_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


@pytest.fixture(autouse=True)
def config(monkeypatch, tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", str(root))
    for name in ("MAX_FILE_BYTES", "CLAMD_SOCKET", "CLAMD_PORT", "CLAMD_TIMEOUT_SECONDS"):
        monkeypatch.delenv(f"PGT_EVIDENCE_{name}", raising=False)
    return root


def _pdf():
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>",
    )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += str(index).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += b"xref\n0 4\n0000000000 65535 f \n"
    for offset in offsets:
        pdf += f"{offset:010d} 00000 n \n".encode()
    pdf += f"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(pdf)


def _xref_stream_pdf():
    body = b"%PDF-1.5\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    second = len(body)
    body += b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
    xref = len(body)
    records = struct.pack(">BHBBHBBHBBHB", 0, 0, 255, 1, 9, 0, 1, second, 0, 1, xref, 0)
    return body + (
        f"3 0 obj\n<< /Type /XRef /Size 4 /Root 1 0 R /W [1 2 1] /Length {len(records)} >>\nstream\n".encode()
        + records
        + f"\nendstream\nendobj\nstartxref\n{xref}\n%%EOF\n".encode()
    )


def _ooxml(kind, *, extra=(), replace=None, omit=()):
    if kind == "docx":
        main = "word/document.xml"
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Evidence</w:t></w:r></w:p></w:body></w:document>"
        )
        supporting = {}
    else:
        main = "xl/workbook.xml"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
        document = (
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
            f' xmlns:r="{_OFFICE_RELS}"><sheets><sheet name="Evidence" sheetId="1" r:id="rId1"/></sheets></workbook>'
        )
        supporting = {
            "xl/_rels/workbook.xml.rels": (
                f'<Relationships xmlns="{_RELS}"><Relationship Id="rId1" Type="{_OFFICE_RELS}/worksheet"'
                ' Target="worksheets/sheet1.xml"/></Relationships>'
            ),
            "xl/worksheets/sheet1.xml": (
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>'
            ),
        }
    files = {
        "[Content_Types].xml": (
            f'<Types xmlns="{_TYPES}"><Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/{main}" ContentType="{mime}"/></Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{_RELS}"><Relationship Id="rId1" Type="{_OFFICE_RELS}/officeDocument"'
            f' Target="{main}"/></Relationships>'
        ),
        main: document,
        **supporting,
    }
    files.update(replace or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, body in list(files.items()) + list(extra):
            if name not in omit:
                archive.writestr(name, body)
    return out.getvalue()


def _zip_with_member(name: str, payload: bytes) -> bytes:
    name_bytes = name.encode("utf-8")
    local = struct.pack(
        "<4s5H3I2H",
        b"PK\x03\x04",
        20,
        0,
        0,
        0,
        0,
        0,
        len(payload),
        len(payload),
        len(name_bytes),
        0,
    )
    local += name_bytes + payload
    central = struct.pack(
        "<4s6H3I5HII",
        b"PK\x01\x02",
        20,
        20,
        0,
        0,
        0,
        0,
        0,
        len(payload),
        len(payload),
        len(name_bytes),
        0,
        0,
        0,
        0,
        0,
        0,
    )
    central += name_bytes
    end = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 1, len(central), len(local), 0)
    return local + central + end




def _compression_bomb_docx() -> bytes:
    base = _ooxml("docx")
    source = zipfile.ZipFile(io.BytesIO(base))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for info in source.infolist():
            archive.writestr(info.filename, source.read(info.filename))
        archive.writestr("word/text.xml", "<test>" + ("x" * (512 * 1024)) + "</test>")
    return out.getvalue()


def _office_reject_cases():
    return {
        "ole_container": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"legacy container",
        "pdf_bytes": _pdf(),
        "xlsx_as_docx": _ooxml("xlsx"),
        "missing_content_types": _ooxml("docx", omit=("[Content_Types].xml",)),
        "wrong_root_xml": _ooxml("docx", replace={"word/document.xml": "<fake/>"}),
        "dtd_entity": _ooxml("docx", replace={"word/document.xml": b'<!DOCTYPE test [<!ENTITY x "x">]><test>&x;</test>'}),
        "dot_segment": _ooxml("docx", extra=(("word/./text.xml", "<test/>"),)),
        "dotdot_segment": _ooxml("docx", extra=(("word/../text.xml", "<test/>"),)),
        "backslash_name": _zip_with_member("word\\text.xml", b"<test/>"),
        "case_collision": _ooxml("docx", extra=(("WORD/DOCUMENT.XML", "<test/>"),)),
        "vba_project": _ooxml("docx", extra=(("word/vbaProject.bin", "unsupported"),)),
        "embeddings": _ooxml("docx", extra=(("word/embeddings/object.xml", "<test/>"),)),
        "nested_zip": _ooxml("docx", extra=(("word/archive.zip", _ooxml("docx")),)),
        "nested_zip_xml": _ooxml("docx", extra=(("word/archive.xml", _ooxml("docx")),)),
        "executable_part": _ooxml("docx", extra=(("word/executable.exe", "unsupported"),)),
        "compression_bomb": _compression_bomb_docx(),
        "too_many_members": _ooxml("docx", extra=tuple((f"unused/part{x}.xml", "<test/>") for x in range(512))),
        "external_relationship": _ooxml(
            "docx",
            replace={
                "_rels/.rels": (
                    f'<Relationships xmlns="{_RELS}"><Relationship Id="rId1" Type="{_OFFICE_RELS}/officeDocument"'
                    ' Target="https://invalid.example/office.bin" TargetMode="External"/></Relationships>'
                )
            },
        ),
        "trailing_bytes": _ooxml("docx") + b"postscript",
    }


@pytest.mark.parametrize(
    ("name", "payload", "mime"),
    [
        ("Assessment.PDF", _pdf(), "application/pdf"),
        ("Xref stream.pdf", _xref_stream_pdf(), "application/pdf"),
        ("Word.docx", _ooxml("docx"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("Excel.xlsx", _ooxml("xlsx"), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ],
)
def test_prepare_upload_returns_validated_metadata_and_rewound_context(name, payload, mime):
    source = io.BytesIO(payload)
    with evidence.prepare_upload(source, name) as prepared:
        assert prepared.filename == name
        assert prepared.media_type == mime
        assert prepared.size_bytes == len(payload)
        assert prepared.sha256 == hashlib.sha256(payload).hexdigest()
        assert prepared.stream.tell() == 0
        assert prepared.stream.read() == payload
    assert prepared.stream.closed
    assert not source.closed


@pytest.mark.parametrize(
    "filename",
    [
        "",
        "../sample.pdf",
        r"a\b.pdf",
        "a.pdf:ads",
        "NUL.pdf",
        "x\u202e.pdf",
        " a.pdf",
        "unsupported.png",
        "macros.docm",
        "legacy.xls",
        "app.exe",
    ],
)
def test_prepare_rejects_bad_names(filename):
    with pytest.raises(evidence.EvidenceValidationError) as error, evidence.prepare_upload(io.BytesIO(_pdf()), filename):
        pass
    assert error.value.status_code == 422


def test_preparation_streaming_size_limit(monkeypatch):
    content = _pdf()
    monkeypatch.setenv("PGT_EVIDENCE_MAX_FILE_BYTES", str(len(content)))
    with evidence.prepare_upload(io.BytesIO(content), "valid.pdf") as prepared:
        assert prepared.size_bytes == len(content)
    oversized = io.BytesIO(content + b"more")
    with pytest.raises(evidence.EvidenceValidationError) as error, evidence.prepare_upload(oversized, "big.pdf"):
        pass
    assert error.value.status_code == 413
    assert oversized.tell() == len(content) + 1
    monkeypatch.setenv("PGT_EVIDENCE_MAX_FILE_BYTES", "-10")
    with pytest.raises(evidence.EvidenceStorageError), evidence.prepare_upload(io.BytesIO(content), "invalid-config.pdf"):
        pass


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"%PDF-1.7\nnot a document\n%%EOF",
        b"MZ" + _pdf(),
        _pdf() + b"unexpected trailing bytes",
        "broken_startxref",
        _pdf().replace(b"/Size 4", b"/Size 4 /Encrypt 9 0 R"),
        _ooxml("docx"),
    ],
)
def test_pdf_requires_real_container_structure(payload):
    if payload == "broken_startxref":
        payload = _pdf().rsplit(b"startxref", 1)[0] + b"startxref\n0\n%%EOF\n"
    with pytest.raises(evidence.EvidenceValidationError), evidence.prepare_upload(io.BytesIO(payload), "fake.pdf"):
        pass


@pytest.mark.parametrize("case_name", sorted(_office_reject_cases()))
def test_office_rejects_invalid_or_unsupported_packages(case_name):
    payload = _office_reject_cases()[case_name]
    with pytest.raises(evidence.EvidenceValidationError), evidence.prepare_upload(io.BytesIO(payload), "bad.docx"):
        pass


def test_local_bytes_use_uuid_and_are_not_replaced(config):
    key = uuid.uuid4()
    storage = evidence.get_storage()
    storage.put(key, io.BytesIO(b"first byte sequence\x00\r\n"))
    assert [file.name for file in config.iterdir()] == [str(key)]
    if os.name == "posix":
        assert stat.S_IMODE((config / str(key)).stat().st_mode) == 0o600
    with pytest.raises(evidence.EvidenceStorageError):
        storage.put(key, io.BytesIO(b"replacement"))
    with storage.open(key) as reader:
        assert reader.read() == b"first byte sequence\x00\r\n"
    assert reader.closed
    assert [file.name for file in config.iterdir()] == [str(key)]
    storage.remove(key)
    storage.remove(key)
    with pytest.raises(evidence.EvidenceStorageError), storage.open(key):
        pass
    with pytest.raises(evidence.EvidenceStorageError):
        storage.put("../not-a-uuid", io.BytesIO(b"not published"))
    assert list(config.iterdir()) == []


def test_local_failed_write_leaves_no_bytes(config):
    class BrokenSource(io.BytesIO):
        def read(self, size=-1):
            if self.tell():
                raise OSError("test interrupted read")
            return super().read(size)

    with pytest.raises(evidence.EvidenceStorageError):
        evidence.get_storage().put(uuid.uuid4(), BrokenSource(b"partial"))
    assert list(config.iterdir()) == []


def test_local_rejects_unconfigured_relative_missing_and_repository_roots(config, monkeypatch):
    monkeypatch.delenv("PGT_EVIDENCE_LOCAL_ROOT")
    with pytest.raises(evidence.EvidenceStorageError):
        evidence.get_storage()
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", "relative")
    with pytest.raises(evidence.EvidenceStorageError):
        evidence.get_storage()
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", str(config / "nonexistent"))
    with pytest.raises(evidence.EvidenceStorageError):
        evidence.get_storage()
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", str(Path(evidence.__file__).resolve().parents[2]))
    with pytest.raises(evidence.EvidenceStorageError, match="outside the application package"):
        evidence.get_storage()
    (config / ".git").write_text("gitdir: checkout-metadata", encoding="utf-8")
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", str(config))
    with pytest.raises(evidence.EvidenceStorageError, match="outside source repositories"):
        evidence.get_storage()


def test_uuid_path_cannot_read_or_overwrite_a_symlink(config):
    key = uuid.uuid4()
    target = config.parent / "outside.txt"
    target.write_bytes(b"untouched")
    try:
        (config / str(key)).symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation is not available to this OS user")
    storage = evidence.get_storage()
    with pytest.raises(evidence.EvidenceStorageError), storage.open(key):
        pass
    with pytest.raises(evidence.EvidenceStorageError):
        storage.put(key, io.BytesIO(b"replacement"))
    storage.remove(key)
    assert target.read_bytes() == b"untouched"


def _serve_clamd(reply: bytes, port_holder: list[int], ready: threading.Event, received: Future):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port_holder.append(listener.getsockname()[1])
        ready.set()
        connection, _ = listener.accept()
        with connection:
            buffer = bytearray()
            while b"\0" not in buffer:
                packet = connection.recv(64)
                if not packet:
                    break
                buffer.extend(packet)
            nul = buffer.find(b"\0")
            command = bytes(buffer[: nul + 1])
            leftover = bytes(buffer[nul + 1 :])
            chunks = []
            while True:
                while len(leftover) < 4:
                    packet = connection.recv(64)
                    if not packet:
                        leftover += packet
                        break
                    leftover += packet
                if len(leftover) < 4:
                    break
                size = struct.unpack("!I", leftover[:4])[0]
                leftover = leftover[4:]
                if size == 0:
                    break
                while len(leftover) < size:
                    packet = connection.recv(size - len(leftover))
                    if not packet:
                        break
                    leftover += packet
                chunks.append(leftover[:size])
                leftover = leftover[size:]
            received.set_result((command, b"".join(chunks)))
            if reply:
                connection.sendall(reply)


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (b"stream: OK\0", "clean"),
        (b"stream: Example.Test-Sig FOUND\0", "rejected"),
        (b"stream: ERROR: Broken.Pipe FOUND\0", "unscanned"),
        (b"stream: Heuristics.Encrypted.Zip FOUND\0", "rejected"),
        (b"INSTREAM size limit exceeded.\0", "unscanned"),
        (b"stream: OK\0extra", "unscanned"),
        (b"", "unscanned"),
    ],
)
def test_scan_upload_uses_strict_clamav_protocol(reply, expected, monkeypatch):
    received = Future()
    ready = threading.Event()
    port_holder: list[int] = []
    worker = threading.Thread(target=_serve_clamd, args=(reply, port_holder, ready, received), daemon=True)
    worker.start()
    assert ready.wait(2)
    monkeypatch.setenv("PGT_EVIDENCE_CLAMD_PORT", str(port_holder[0]))
    stream = io.BytesIO(_pdf())
    assert evidence.scan_upload(stream) == expected
    assert stream.tell() == 0
    assert received.result(timeout=2) == (b"zINSTREAM\0", _pdf())
    worker.join(timeout=2)


def test_scan_upload_is_unscanned_when_unconfigured_or_unavailable(monkeypatch):
    stream = io.BytesIO(_pdf())
    assert evidence.scan_upload(stream) == "unscanned"
    assert stream.tell() == 0
    monkeypatch.setenv("PGT_EVIDENCE_CLAMD_PORT", "1")
    monkeypatch.setenv("PGT_EVIDENCE_CLAMD_SOCKET", "/tmp/clamd.sock")
    assert evidence.scan_upload(stream) == "unscanned"
    monkeypatch.delenv("PGT_EVIDENCE_CLAMD_SOCKET")
    monkeypatch.setenv("PGT_EVIDENCE_CLAMD_TIMEOUT_SECONDS", "0")
    assert evidence.scan_upload(stream) == "unscanned"
    monkeypatch.setenv("PGT_EVIDENCE_CLAMD_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("PGT_EVIDENCE_CLAMD_PORT", "1")
    assert evidence.scan_upload(stream) == "unscanned"
    assert stream.tell() == 0


def test_storage_protocol_documents_private_s3_adapter():
    assert hasattr(evidence, "EvidenceStorage")
    assert hasattr(evidence, "_S3EvidenceStorage")
    doc = evidence.__doc__.replace("\n", " ")
    assert "S3" in doc
    assert "ClamAV" in doc or "clamd" in doc
