"""Apply the shared boundary check when a calculated activity is saved.

The check does not recalculate. A confirmed overlap of one physical source
is refused. A possible overlap without a source identity is stored as a
review note and the activity is kept.
"""

from __future__ import annotations

import uuid
from typing import Any, Mapping, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from fastapi_app.ghg_models import EmissionActivity
from fastapi_app.science.boundaries import boundary_activity, boundary_conflict, boundary_review


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _identity(raw: Any) -> str:
    if not isinstance(raw, Mapping):
        return ""
    meta = raw.get("activity_meta") if isinstance(raw.get("activity_meta"), Mapping) else {}
    return _text(raw.get("source_identity") or meta.get("equipment_id") or meta.get("source_id") or meta.get("meter_id"))


def guard_boundary(
    db: Session,
    organization_id: uuid.UUID,
    *,
    method: str,
    category: str,
    source_identity: Any = None,
    raw: Optional[dict] = None,
    exclude_id: Optional[uuid.UUID] = None,
) -> dict:
    payload = dict(raw or {})
    identity = _text(source_identity) or _identity(payload)
    if identity:
        payload["source_identity"] = identity
    rows = (
        db.query(EmissionActivity)
        .filter(EmissionActivity.organization_id == organization_id)
        .all()
    )
    records = []
    for row in rows:
        if exclude_id is not None and row.id == exclude_id:
            continue
        records.append(
            {
                "activity": boundary_activity(method=row.method or "", category=row.category or ""),
                "source_identity": _identity(row.raw),
                "quantity": "" if row.quantity is None else str(row.quantity),
            }
        )
    incoming = {
        "activity": boundary_activity(method=method, category=category),
        "source_identity": identity,
        "quantity": "",
    }
    conflict = boundary_conflict(records + [incoming])
    if conflict:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=conflict)
    notes = boundary_review(records + [incoming])
    if notes:
        payload["overlap_review"] = notes
        payload["overlap_disposition"] = "excluded_pending_review"
    else:
        payload.pop("overlap_review", None)
        payload.pop("overlap_disposition", None)
    return payload
