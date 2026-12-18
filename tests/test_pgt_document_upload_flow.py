"""Unit-level upload flow: insert unscanned, then apply scan without orphaning blobs."""

from __future__ import annotations

import io
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from fastapi_app.pgt import document_storage as storage
from fastapi_app.pgt import documents


class _FakeQuery:
    def __init__(self, result=None):
        self._result = result

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def with_for_update(self, *args, **kwargs):
        return self

    def populate_existing(self):
        return self

    def first(self):
        return self._result

    def scalar(self):
        return 0


class _FakeDB:
    def __init__(self):
        self.added = []
        self.commits = 0
        self.rollbacks = 0
        self._bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    def query(self, model):
        if model is documents.PgtDocument:
            return _FakeQuery(None)
        return _FakeQuery(0)

    def add(self, row):
        self.added.append(row)

    def flush(self):
        return None

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def get_bind(self):
        return self._bind

    def execute(self, *args, **kwargs):
        return None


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


@pytest.fixture(autouse=True)
def evidence_root(monkeypatch, tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", str(root))
    monkeypatch.setenv("PGT_EVIDENCE_INTERNAL_UPLOADS_ENABLED", "1")
    monkeypatch.setenv("PGT_EVIDENCE_ALLOW_INTERNAL_UNSCANNED", "1")
    monkeypatch.delenv("PGT_EVIDENCE_CUSTOMER_UPLOADS_ENABLED", raising=False)
    for name in ("MAX_FILE_BYTES", "MAX_ORG_BYTES", "CLAMD_SOCKET", "CLAMD_PORT", "CLAMD_TIMEOUT_SECONDS"):
        monkeypatch.delenv(f"PGT_EVIDENCE_{name}", raising=False)
    return root


def _authorize_actor(monkeypatch, actor: uuid.UUID):
    monkeypatch.setenv("PGT_EVIDENCE_INTERNAL_ACTOR_IDS", str(actor))


def test_upload_inserts_unscanned_then_applies_clean_scan(monkeypatch, evidence_root):
    db = _FakeDB()
    org = uuid.uuid4()
    actor = uuid.uuid4()
    counterparty = uuid.uuid4()
    _authorize_actor(monkeypatch, actor)
    # Simulate operational ClamAV so a clean result may stick.
    monkeypatch.setenv("PGT_EVIDENCE_CLAMD_PORT", "3310")
    monkeypatch.setattr(documents, "scan_upload", lambda stream: "clean")
    monkeypatch.setattr(documents, "_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents, "_lock_storage", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents.pgt, "_counterparty", lambda *args, **kwargs: None)

    payload, created = documents.upload(
        db,
        org,
        actor,
        io.BytesIO(_pdf()),
        "policy.pdf",
        {
            "counterparty_id": counterparty,
            "category": "policy",
            "issue_date": None,
            "expiry_date": None,
            "period_start": None,
            "period_end": None,
            "supersedes_id": None,
        },
    )

    assert created is True
    assert db.commits == 1
    assert len(db.added) == 1
    record = db.added[0]
    assert record.scan_status == "clean"
    assert record.review_status == "pending"
    assert payload["scan_status"] == "clean"
    assert list(evidence_root.iterdir())


def test_upload_stays_unscanned_without_clamav(monkeypatch, evidence_root):
    db = _FakeDB()
    actor = uuid.uuid4()
    _authorize_actor(monkeypatch, actor)
    monkeypatch.setattr(documents, "scan_upload", lambda stream: "unscanned")
    monkeypatch.setattr(documents, "_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents, "_lock_storage", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents.pgt, "_counterparty", lambda *args, **kwargs: None)

    payload, created = documents.upload(
        db,
        uuid.uuid4(),
        actor,
        io.BytesIO(_pdf()),
        "policy.pdf",
        {
            "counterparty_id": uuid.uuid4(),
            "category": "policy",
            "issue_date": None,
            "expiry_date": None,
            "period_start": None,
            "period_end": None,
            "supersedes_id": None,
        },
    )

    assert created is True
    assert payload["scan_status"] == "unscanned"
    assert payload["malware_cleared"] is False
    assert payload["can_download"] is True  # authorized internal + unscanned allowed
    assert db.added[0].scan_status == "unscanned"


def test_upload_rejects_non_internal_actor(monkeypatch, evidence_root):
    db = _FakeDB()
    monkeypatch.setenv("PGT_EVIDENCE_INTERNAL_ACTOR_IDS", str(uuid.uuid4()))
    monkeypatch.setattr(documents.pgt, "_counterparty", lambda *args, **kwargs: None)
    with pytest.raises(HTTPException) as caught:
        documents.upload(
            db,
            uuid.uuid4(),
            uuid.uuid4(),
            io.BytesIO(_pdf()),
            "policy.pdf",
            {
                "counterparty_id": uuid.uuid4(),
                "category": "policy",
                "issue_date": None,
                "expiry_date": None,
                "period_start": None,
                "period_end": None,
                "supersedes_id": None,
            },
        )
    assert caught.value.status_code == 403


def test_clean_result_downgraded_when_clamav_deferred(monkeypatch, evidence_root):
    db = _FakeDB()
    actor = uuid.uuid4()
    _authorize_actor(monkeypatch, actor)
    monkeypatch.setattr(documents, "scan_upload", lambda stream: "clean")
    monkeypatch.setattr(documents, "_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents, "_lock_storage", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents.pgt, "_counterparty", lambda *args, **kwargs: None)

    payload, created = documents.upload(
        db,
        uuid.uuid4(),
        actor,
        io.BytesIO(_pdf()),
        "policy.pdf",
        {
            "counterparty_id": uuid.uuid4(),
            "category": "policy",
            "issue_date": None,
            "expiry_date": None,
            "period_start": None,
            "period_end": None,
            "supersedes_id": None,
        },
    )
    assert created is True
    assert payload["scan_status"] == "unscanned"
    assert payload["malware_cleared"] is False


def test_failed_db_flush_removes_private_blob(monkeypatch, evidence_root):
    class BoomDB(_FakeDB):
        def flush(self):
            raise RuntimeError("flush failed")

    db = BoomDB()
    actor = uuid.uuid4()
    _authorize_actor(monkeypatch, actor)
    monkeypatch.setattr(documents, "scan_upload", lambda stream: "unscanned")
    monkeypatch.setattr(documents, "_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents, "_lock_storage", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents.pgt, "_counterparty", lambda *args, **kwargs: None)

    with pytest.raises(RuntimeError):
        documents.upload(
            db,
            uuid.uuid4(),
            actor,
            io.BytesIO(_pdf()),
            "policy.pdf",
            {
                "counterparty_id": uuid.uuid4(),
                "category": "policy",
                "issue_date": None,
                "expiry_date": None,
                "period_start": None,
                "period_end": None,
                "supersedes_id": None,
            },
        )

    assert db.rollbacks == 1
    assert list(evidence_root.iterdir()) == []


def test_ambiguous_commit_failure_keeps_private_blob(monkeypatch, evidence_root):
    class BoomDB(_FakeDB):
        def commit(self):
            raise RuntimeError("commit reply lost")

    db = BoomDB()
    actor = uuid.uuid4()
    _authorize_actor(monkeypatch, actor)
    monkeypatch.setattr(documents, "scan_upload", lambda stream: "unscanned")
    monkeypatch.setattr(documents, "_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents, "_lock_storage", lambda *args, **kwargs: None)
    monkeypatch.setattr(documents.pgt, "_counterparty", lambda *args, **kwargs: None)

    with pytest.raises(RuntimeError):
        documents.upload(
            db,
            uuid.uuid4(),
            actor,
            io.BytesIO(_pdf()),
            "policy.pdf",
            {
                "counterparty_id": uuid.uuid4(),
                "category": "policy",
                "issue_date": None,
                "expiry_date": None,
                "period_start": None,
                "period_end": None,
                "supersedes_id": None,
            },
        )

    assert db.rollbacks == 1
    assert list(evidence_root.iterdir())


def test_download_rejects_unscanned_for_external_actor(monkeypatch, evidence_root):
    row = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        counterparty_id=uuid.uuid4(),
        original_filename="a.pdf",
        media_type="application/pdf",
        size_bytes=10,
        sha256="a" * 64,
        storage_key=uuid.uuid4(),
        category="policy",
        issue_date=None,
        expiry_date=None,
        period_start=None,
        period_end=None,
        uploaded_by=uuid.uuid4(),
        uploaded_at=None,
        scan_status="unscanned",
        review_status="pending",
        reviewed_by=None,
        reviewed_at=None,
        review_note=None,
        version=1,
        supersedes_id=None,
    )
    monkeypatch.setattr(documents, "_document", lambda *args, **kwargs: row)
    monkeypatch.setenv("PGT_EVIDENCE_INTERNAL_ACTOR_IDS", str(uuid.uuid4()))
    with pytest.raises(HTTPException) as caught:
        documents.download(_FakeDB(), row.organization_id, row.id, actor=uuid.uuid4())
    assert caught.value.status_code == 403


def test_download_allows_unscanned_for_internal_actor(monkeypatch, evidence_root):
    actor = uuid.uuid4()
    _authorize_actor(monkeypatch, actor)
    row = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        counterparty_id=uuid.uuid4(),
        original_filename="a.pdf",
        media_type="application/pdf",
        size_bytes=len(_pdf()),
        sha256="a" * 64,
        storage_key=uuid.uuid4(),
        category="policy",
        issue_date=None,
        expiry_date=None,
        period_start=None,
        period_end=None,
        uploaded_by=actor,
        uploaded_at=None,
        scan_status="unscanned",
        review_status="pending",
        reviewed_by=None,
        reviewed_at=None,
        review_note=None,
        version=1,
        supersedes_id=None,
    )
    monkeypatch.setattr(documents, "_document", lambda *args, **kwargs: row)
    monkeypatch.setattr(documents, "_audit", lambda *args, **kwargs: None)

    class _Blob:
        def read(self, *_args, **_kwargs):
            return b""

        def seek(self, *_args, **_kwargs):
            return 0

        def write(self, *_args, **_kwargs):
            return None

        def close(self):
            return None

    monkeypatch.setattr(documents, "_verified_blob", lambda *_args, **_kwargs: _Blob())
    metadata, _spool = documents.download(_FakeDB(), row.organization_id, row.id, actor=actor)
    assert metadata["scan_status"] == "unscanned"
    assert metadata["malware_cleared"] is False
    assert metadata["can_download"] is True


def test_local_root_rejects_repository_checkout(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    monkeypatch.setenv("PGT_EVIDENCE_LOCAL_ROOT", str(repo))
    with pytest.raises(storage.EvidenceStorageError):
        storage.get_storage()
