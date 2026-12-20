"""Private PGT evidence documents, independent of answers and eligibility."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import uuid
from datetime import date, datetime, timezone
from typing import BinaryIO
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from . import service as pgt
from .document_access import (
    can_use_unscanned_internally,
    clamd_configured,
    require_upload_authorized,
)
from .document_models import PgtDocument, PgtDocumentLink
from .document_storage import EvidenceStorageError, EvidenceValidationError, get_storage, prepare_upload, scan_upload
from .models import PgtAuditEvent

log = logging.getLogger(__name__)

# Pakistan Green Taxonomy evidence dates follow the Asia/Karachi business calendar.
PGT_BUSINESS_TIMEZONE_NAME = "Asia/Karachi"
PGT_BUSINESS_TIMEZONE = ZoneInfo(PGT_BUSINESS_TIMEZONE_NAME)


def _today() -> date:
    """Return the PGT business calendar date, independent of the host timezone."""
    return datetime.now(timezone.utc).astimezone(PGT_BUSINESS_TIMEZONE).date()


def validity(row, today):
    if row.expiry_date is not None and row.expiry_date < today:
        return "expired"
    if row.expiry_date is None or row.issue_date is None or row.issue_date > today:
        return "not_confirmed"
    return "within_dates"


def _can_download(row, *, db=None, actor=None) -> bool:
    if row.review_status in {"rejected", "superseded"} or row.scan_status == "rejected":
        return False
    if row.scan_status == "clean":
        return True
    # Unscanned is never treated as malware-cleared; internal actors may still
    # retrieve bytes when explicitly allowed for the internal pilot.
    if row.scan_status == "unscanned" and can_use_unscanned_internally(db, actor):
        return True
    return False


def public_document(row, *, db=None, actor=None):
    actual_validity = validity(row, _today())
    malware_cleared = row.scan_status == "clean"
    return {
        "id": str(row.id),
        "counterparty_id": str(row.counterparty_id),
        "original_filename": row.original_filename,
        "media_type": row.media_type,
        "size_bytes": row.size_bytes,
        "sha256": row.sha256,
        "category": row.category,
        "issue_date": row.issue_date,
        "expiry_date": row.expiry_date,
        "period_start": row.period_start,
        "period_end": row.period_end,
        "uploaded_by": str(row.uploaded_by),
        "uploaded_at": row.uploaded_at,
        "scan_status": row.scan_status,
        "malware_cleared": malware_cleared,
        "internal_unscanned_use": bool(
            row.scan_status == "unscanned" and can_use_unscanned_internally(db, actor)
        ),
        "review_status": ("expired" if actual_validity == "expired" and row.review_status in {"pending", "reviewed"}
                          else row.review_status),
        "validity": actual_validity,
        "reviewed_by": str(row.reviewed_by) if row.reviewed_by else None,
        "reviewed_at": row.reviewed_at,
        "review_note": row.review_note,
        "version": row.version,
        "supersedes_id": str(row.supersedes_id) if row.supersedes_id else None,
        "can_download": _can_download(row, db=db, actor=actor),
    }


def _document(db, organization_id, document_id, *, lock=False):
    query = db.query(PgtDocument).filter(
        PgtDocument.organization_id == organization_id,
        PgtDocument.id == document_id,
    )
    if lock and isinstance(db, Session):
        query = query.with_for_update(key_share=True).populate_existing()
    row = query.first()
    if row is None:
        raise HTTPException(404, "Evidence document not found")
    return row


def _positive_limit(name, default):
    try:
        value = int(os.environ.get(name, default))
        if value <= 0:
            raise ValueError
        return value
    except ValueError as exc:
        raise HTTPException(503, "Evidence storage limits are unavailable") from exc


def file_limit():
    return _positive_limit("PGT_EVIDENCE_MAX_FILE_BYTES", 10 * 1024 * 1024)


def _lock_storage(db, organization_id):
    if isinstance(db, Session) and db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                   {"name": f"pgt-evidence-storage:{organization_id}"})


def _audit(db, org, actor, action, document_id, *, assessment_id=None, link_id=None, supersedes_id=None):
    detail = {"document_id": str(document_id)}
    if link_id is not None:
        detail["link_id"] = str(link_id)
    if supersedes_id is not None:
        detail["supersedes_id"] = str(supersedes_id)
    pgt._audit(db, org, assessment_id, actor, action, detail=detail)


def list_documents(db, organization_id, counterparty_id, *, actor=None):
    pgt._counterparty(db, organization_id, counterparty_id)
    rows = db.query(PgtDocument).filter(
        PgtDocument.organization_id == organization_id,
        PgtDocument.counterparty_id == counterparty_id,
    ).order_by(PgtDocument.uploaded_at.desc(), PgtDocument.id).all()
    return [public_document(row, db=db, actor=actor) for row in rows]


def document_history(db, organization_id, document_id):
    doc = _document(db, organization_id, document_id)
    rows = db.query(PgtAuditEvent).filter(
        PgtAuditEvent.organization_id == organization_id,
        PgtAuditEvent.detail["document_id"].astext == str(doc.id),
    ).order_by(PgtAuditEvent.created_at, PgtAuditEvent.id).all()
    return [
        {
            "id": str(row.id), "action": row.action, "created_at": row.created_at,
            "actor_id": str(row.actor_id) if row.actor_id else None,
            "assessment_id": str(row.assessment_id) if row.assessment_id else None,
            "detail": row.detail,
        }
        for row in rows
    ]


def upload(db, organization_id, actor, file: BinaryIO, filename, fields):
    upload_channel = require_upload_authorized(db, actor)
    counterparty = fields["counterparty_id"]
    pgt._counterparty(db, organization_id, counterparty)
    category = fields["category"].strip()
    issue, expiry = fields.get("issue_date"), fields.get("expiry_date")
    start, end = fields.get("period_start"), fields.get("period_end")
    if not category or len(category) > 100:
        raise HTTPException(422, "Enter a document category up to 100 characters")
    if issue is not None and expiry is not None and issue > expiry:
        raise HTTPException(422, "Expiry date cannot precede issue date")
    if (start is None) != (end is None) or (start is not None and end < start):
        raise HTTPException(422, "Enter a complete, ordered reporting period")

    written = False
    committing = False
    key = uuid.uuid4()
    storage = None
    try:
        with prepare_upload(file, filename) as content:
            scanned = scan_upload(content.stream)
            # Never invent a clean result when ClamAV is not operational.
            if scanned == "clean" and not clamd_configured():
                scanned = "unscanned"
            _lock_storage(db, organization_id)
            previous_id = fields.get("supersedes_id")
            previous = _document(db, organization_id, previous_id, lock=True) if previous_id else None
            if previous is not None and previous.counterparty_id != counterparty:
                raise HTTPException(404, "Evidence document not found")
            if previous is not None and previous.review_status == "superseded":
                raise HTTPException(409, "This document version is already superseded")
            if previous is not None and previous.sha256 == content.sha256:
                raise HTTPException(409, "The replacement contains the same file")
            existing = db.query(PgtDocument).filter(
                PgtDocument.organization_id == organization_id,
                PgtDocument.counterparty_id == counterparty,
                PgtDocument.sha256 == content.sha256,
                PgtDocument.review_status != "superseded",
            ).order_by(PgtDocument.uploaded_at.desc()).first()
            if existing is not None:
                if previous is not None:
                    raise HTTPException(409, "This file already exists for the borrower; link the existing document")
                return public_document(existing, db=db, actor=actor), False

            quota = _positive_limit("PGT_EVIDENCE_MAX_ORG_BYTES", 500 * 1024 * 1024)
            used = db.query(func.coalesce(func.sum(PgtDocument.size_bytes), 0)).filter(
                PgtDocument.organization_id == organization_id,
            ).scalar()
            if used + content.size_bytes > quota:
                raise HTTPException(413, "The organisation has reached its evidence storage limit")

            storage = get_storage()
            storage.put(key, content.stream)
            written = True
            # Insert must stay unscanned/pending; 0038 rejects any other INSERT state.
            # Scan results and prior-version supersession are applied after INSERT.
            record = PgtDocument(
                id=uuid.uuid4(), organization_id=organization_id, counterparty_id=counterparty,
                original_filename=content.filename, media_type=content.media_type,
                size_bytes=content.size_bytes, sha256=content.sha256, storage_key=key,
                category=category, issue_date=issue, expiry_date=expiry,
                period_start=start, period_end=end, uploaded_by=actor, scan_status="unscanned",
                review_status="pending", version=1 if previous is None else previous.version + 1,
                supersedes_id=previous_id,
            )
            db.add(record)
            db.flush()
            _audit(
                db,
                organization_id,
                actor,
                "document_uploaded",
                record.id,
                supersedes_id=previous_id,
            )
            _audit(
                db,
                organization_id,
                actor,
                f"document_upload_channel_{upload_channel}",
                record.id,
            )
            if previous is not None:
                _audit(db, organization_id, actor, "document_version_replaced", record.id, supersedes_id=previous_id)
            if scanned != "unscanned":
                record.scan_status = scanned
                _audit(db, organization_id, actor, "document_scan_" + scanned, record.id)
            elif upload_channel == "internal":
                _audit(db, organization_id, actor, "document_scan_deferred_unscanned", record.id)
            db.flush()
            result = public_document(record, db=db, actor=actor)
            committing = True
            db.commit()
            return result, True
    except Exception as exc:
        db.rollback()
        # A failed commit reply can be ambiguous. Never remove a blob that
        # might have successfully committed metadata. It remains private;
        # reconciliation can remove definitively unreferenced blobs later.
        if written and not committing:
            try:
                storage.remove(key)
            except EvidenceStorageError:
                log.warning("Could not remove a private evidence blob after write rollback")
        if isinstance(exc, EvidenceValidationError):
            raise HTTPException(exc.status_code, str(exc)) from exc
        if isinstance(exc, EvidenceStorageError):
            raise HTTPException(503, "Private evidence storage is unavailable") from exc
        raise


def _verified_blob(row):
    """Read immutable storage into a verified private spool before releasing bytes."""
    data = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
    digest, size = hashlib.sha256(), 0
    try:
        with get_storage().open(row.storage_key) as source:
            while chunk := source.read(128 * 1024):
                size += len(chunk)
                if size > row.size_bytes:
                    break
                digest.update(chunk)
                data.write(chunk)
        if size != row.size_bytes or digest.hexdigest() != row.sha256:
            raise EvidenceStorageError("Evidence blob failed integrity verification")
        data.seek(0)
        return data
    except (EvidenceStorageError, OSError) as exc:
        data.close()
        raise HTTPException(503, "Evidence file is unavailable or failed its integrity check") from exc


def download(db, organization_id, document_id, *, actor=None):
    row = _document(db, organization_id, document_id)
    metadata = public_document(row, db=db, actor=actor)
    if not metadata["can_download"]:
        if row.scan_status == "unscanned":
            raise HTTPException(
                403,
                "Unscanned evidence is available only to authorized internal users "
                "while malware scanning is deferred",
            )
        raise HTTPException(409, "This document is quarantined or rejected and cannot be downloaded")
    if row.scan_status == "unscanned" and actor is not None:
        _audit(db, organization_id, actor, "document_downloaded_unscanned_internal", row.id)
        db.commit()
    return metadata, _verified_blob(row)


def retry_scan(db, organization_id, actor, document_id):
    row = _document(db, organization_id, document_id, lock=True)
    if row.scan_status == "unscanned":
        with _verified_blob(row) as data:
            state = scan_upload(data)
        # Never invent clean when ClamAV is not operational.
        if state == "clean" and not clamd_configured():
            state = "unscanned"
        if state != "unscanned":
            row.scan_status = state
            _audit(db, organization_id, actor, "document_scan_" + state, row.id)
            db.commit()
    return public_document(row, db=db, actor=actor)


def review(db, organization_id, actor, document_id, body):
    row = _document(db, organization_id, document_id, lock=True)
    if actor == row.uploaded_by:
        raise HTTPException(403, "The uploader cannot review their own document")
    if row.scan_status != "clean":
        raise HTTPException(409, "Only documents cleared by malware scanning can be reviewed")
    if row.review_status != "pending":
        raise HTTPException(409, "This document is no longer pending review")
    decision = body["decision"]
    note = (body.get("note") or "").strip() or None
    if decision == "rejected" and note is None:
        raise HTTPException(422, "Enter a reason for rejecting the document")
    row.review_status, row.review_note = decision, note
    row.reviewed_by, row.reviewed_at = actor, datetime.now(timezone.utc)
    _audit(db, organization_id, actor, "document_" + decision, row.id)
    db.commit()
    return public_document(row)


def _link_query(db, assessment):
    return db.query(PgtDocumentLink).filter(
        PgtDocumentLink.organization_id == assessment.organization_id,
        PgtDocumentLink.assessment_id == assessment.id,
        PgtDocumentLink.unlinked_at == None,  # noqa: E711
    )


def _public_link(row, doc):
    return {
        "id": str(row.id),
        "document_id": str(row.document_id),
        "assessment_activity_id": str(row.assessment_activity_id) if row.assessment_activity_id else None,
        "mss_file_id": str(row.mss_file_id) if row.mss_file_id else None,
        "requirement_id": row.requirement_id,
        "linked_at": row.linked_at,
        "document": public_document(doc),
    }


def _current_pairs(db, assessment):
    links = _link_query(db, assessment).order_by(PgtDocumentLink.linked_at, PgtDocumentLink.id).all()
    if not links:
        return []
    ids = {link.document_id for link in links}
    records = db.query(PgtDocument).filter(
        PgtDocument.organization_id == assessment.organization_id,
        PgtDocument.counterparty_id == assessment.counterparty_id,
        PgtDocument.id.in_(ids),
    ).all()
    by_id = {row.id: row for row in records}
    return [(link, by_id[link.document_id]) for link in links]


def list_links(db, organization_id, assessment_id):
    return [_public_link(link, doc) for link, doc in _current_pairs(
        db, pgt._assessment(db, organization_id, assessment_id),
    )]


def revision_evidence(db, assessment):
    return [
        {
            "link_id": str(link.id), "document_id": str(doc.id), "version": doc.version, "sha256": doc.sha256,
            "requirement_id": link.requirement_id,
            "assessment_activity_id": str(link.assessment_activity_id) if link.assessment_activity_id else None,
            "mss_file_id": str(link.mss_file_id) if link.mss_file_id else None,
            "original_filename": doc.original_filename, "category": doc.category,
            "scan_status": doc.scan_status, "review_status": doc.review_status,
            "validity": validity(doc, _today()),
        }
        for link, doc in _current_pairs(db, assessment)
    ]


def check_revision_documents(db, assessment, snapshot, *, actor=None):
    references = {uuid.UUID(item["document_id"]): (item["version"], item["sha256"])
                  for item in snapshot.get("documents", [])}
    internal = can_use_unscanned_internally(db, actor)
    for doc_id in sorted(references):
        doc = _document(db, assessment.organization_id, doc_id, lock=True)
        if doc.counterparty_id != assessment.counterparty_id:
            raise HTTPException(409, "Linked evidence must be malware-cleared, reviewed and within its validity dates")
        if (doc.version, doc.sha256) != references[doc_id]:
            raise HTTPException(409, "Linked evidence must be malware-cleared, reviewed and within its validity dates")
        if doc.review_status in {"rejected", "superseded"} or doc.scan_status == "rejected":
            raise HTTPException(409, "Linked evidence must be malware-cleared, reviewed and within its validity dates")
        if validity(doc, _today()) != "within_dates":
            raise HTTPException(409, "Linked evidence must be malware-cleared, reviewed and within its validity dates")
        if doc.scan_status == "clean" and doc.review_status == "reviewed":
            continue
        # Internal pilot may proceed with explicitly allowed unscanned evidence.
        # Unscanned is never treated as malware-cleared or formally reviewed-clean.
        if (
            internal
            and doc.scan_status == "unscanned"
            and doc.review_status in {"pending", "reviewed"}
        ):
            continue
        raise HTTPException(409, "Linked evidence must be malware-cleared, reviewed and within its validity dates")


def link(db, organization_id, actor, assessment_id, body):
    assessment = pgt._assessment(db, organization_id, assessment_id, for_update=True)
    pgt._lock(assessment, body["expected_lock_version"])
    doc = _document(db, organization_id, body["document_id"], lock=True)
    if doc.counterparty_id != assessment.counterparty_id:
        raise HTTPException(404, "Evidence document not found for this borrower")
    if doc.review_status in {"rejected", "superseded"} or doc.scan_status == "rejected":
        raise HTTPException(409, "This rejected or superseded document cannot be newly linked")
    activity_id, mss_id = body.get("assessment_activity_id"), body.get("mss_file_id")
    if (activity_id is None) == (mss_id is None):
        raise HTTPException(422, "Choose one activity requirement or one MSS requirement")
    requirement = body["requirement_id"]
    if activity_id is not None:
        pgt._find_requirement(pgt._activity_for(db, assessment, activity_id), requirement)
    else:
        mss = pgt._mss_file(db, organization_id, mss_id)
        if (mss.counterparty_id, mss.methodology_version) != (assessment.counterparty_id, assessment.methodology_version):
            raise HTTPException(404, "MSS file does not belong to this assessment")
        pgt._mss_requirement(requirement)
    existing = _link_query(db, assessment).filter(
        PgtDocumentLink.document_id == doc.id, PgtDocumentLink.requirement_id == requirement,
    ).filter_by(assessment_activity_id=activity_id, mss_file_id=mss_id).first()
    if existing is not None:
        return {"assessment": pgt.public_assessment(db, assessment), "link": _public_link(existing, doc)}
    row = PgtDocumentLink(
        organization_id=organization_id, counterparty_id=assessment.counterparty_id, assessment_id=assessment_id,
        assessment_activity_id=activity_id, mss_file_id=mss_id, requirement_id=requirement, document_id=doc.id,
        linked_by=actor,
    )
    db.add(row)
    return _finish_link(db, organization_id, actor, assessment, row, doc, "document_linked")


def unlink(db, organization_id, actor, assessment_id, link_id, expected):
    assessment = pgt._assessment(db, organization_id, assessment_id, for_update=True)
    pgt._lock(assessment, expected)
    row = _link_query(db, assessment).filter(PgtDocumentLink.id == link_id).first()
    if row is None:
        raise HTTPException(404, "Evidence link not found")
    doc = _document(db, organization_id, row.document_id)
    row.unlinked_by, row.unlinked_at = actor, datetime.now(timezone.utc)
    return _finish_link(db, organization_id, actor, assessment, row, doc, "document_unlinked")


def _finish_link(db, org, actor, assessment, row, doc, action):
    db.flush()
    pgt._bump(assessment)
    pgt._append_revision(db, assessment, actor)
    _audit(db, org, actor, action, doc.id, assessment_id=assessment.id, link_id=row.id)
    db.commit()
    return {"assessment": pgt.public_assessment(db, assessment), "link": _public_link(row, doc)}
