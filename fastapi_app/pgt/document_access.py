"""Authorization for PGT evidence uploads/downloads.

Internal release (ClamAV deferred):
- Uploads require explicit internal authorization.
- External/customer uploads stay disabled until ClamAV is configured and
  PGT_EVIDENCE_CUSTOMER_UPLOADS_ENABLED=1.
- Unscanned bytes may be used internally when allowed; never treated as clean.
"""

from __future__ import annotations

import os
import uuid
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session


def _flag(name: str) -> bool:
    return os.environ.get(name) == "1"


def clamd_configured() -> bool:
    socket = (os.environ.get("PGT_EVIDENCE_CLAMD_SOCKET") or "").strip()
    port = (os.environ.get("PGT_EVIDENCE_CLAMD_PORT") or "").strip()
    return bool(socket) != bool(port)


def internal_uploads_enabled() -> bool:
    return _flag("PGT_EVIDENCE_INTERNAL_UPLOADS_ENABLED")


def customer_uploads_enabled() -> bool:
    """Customer uploads require explicit flag and operational ClamAV."""
    return _flag("PGT_EVIDENCE_CUSTOMER_UPLOADS_ENABLED") and clamd_configured()


def internal_unscanned_use_allowed() -> bool:
    return _flag("PGT_EVIDENCE_ALLOW_INTERNAL_UNSCANNED")


def _allowlisted_actor_ids() -> set[str]:
    raw = os.environ.get("PGT_EVIDENCE_INTERNAL_ACTOR_IDS") or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def _platform_admin(db: Optional[Session], user_id: uuid.UUID) -> bool:
    if db is None or not _flag("PGT_EVIDENCE_INTERNAL_ALLOW_PLATFORM_ADMINS"):
        return False
    try:
        from ..platform.tenancy.models import PlatformAdministrator

        row = (
            db.query(PlatformAdministrator)
            .filter(PlatformAdministrator.user_id == user_id)
            .first()
        )
        return row is not None
    except (ProgrammingError, DBAPIError, ImportError):
        if db is not None:
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
        return False


def is_internal_evidence_actor(db: Optional[Session], user_id: uuid.UUID) -> bool:
    if str(user_id).lower() in _allowlisted_actor_ids():
        return True
    return _platform_admin(db, user_id)


def require_upload_authorized(db: Session, actor: uuid.UUID) -> str:
    """Return 'internal' or 'customer', or raise 403."""
    if is_internal_evidence_actor(db, actor) and internal_uploads_enabled():
        return "internal"
    if customer_uploads_enabled():
        return "customer"
    raise HTTPException(
        status_code=403,
        detail=(
            "Evidence uploads are limited to authorized internal users until "
            "malware scanning is operational for customer uploads"
        ),
    )


def can_use_unscanned_internally(db: Optional[Session], actor: Optional[uuid.UUID]) -> bool:
    if actor is None or not internal_unscanned_use_allowed():
        return False
    return is_internal_evidence_actor(db, actor)
