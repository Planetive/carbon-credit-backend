"""CRUD for app.emission_activities (org-scoped; belongs to assessment)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth_org import OrgContext
from ..db import get_db
from ..ghg_models import EmissionActivity, EmissionAssessment
from ..platform.access.authorization import (
    assert_generic_method,
    facility_for_org,
    module_is_granted,
    require_module_access,
)
from ..platform.modules.registry import get_module, method_listed
from ..schemas_v1 import (
    EmissionActivityCreate,
    EmissionActivityOut,
    EmissionActivityUpdate,
    MessageOut,
)
from ..ghg_calc.boundary_save import guard_boundary
from .deps import require_org_context

router = APIRouter(prefix="/emission-activities", tags=["emission-activities"])


def _get_org_assessment(
    db: Session, organization_id: uuid.UUID, assessment_id: uuid.UUID
) -> EmissionAssessment:
    row = (
        db.query(EmissionAssessment)
        .filter(
            EmissionAssessment.id == assessment_id,
            EmissionAssessment.organization_id == organization_id,
        )
        .first()
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Emission assessment not found in current organization",
        )
    return row


def _get_org_activity(
    db: Session, organization_id: uuid.UUID, activity_id: uuid.UUID
) -> EmissionActivity:
    row = (
        db.query(EmissionActivity)
        .filter(
            EmissionActivity.id == activity_id,
            EmissionActivity.organization_id == organization_id,
        )
        .first()
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Emission activity not found",
        )
    return row


def _clean_key(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _same_quantity(left: Optional[Decimal], right: Optional[Decimal]) -> bool:
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    return Decimal(left) == Decimal(right)


_SERVER_STAMP_KEYS = (
    "result_authority",
    "module",
    "generic_write",
    "reportable",
    "_idempotency_context",
)


def _client_raw(raw: Optional[dict]) -> dict:
    payload = dict(raw or {})
    for key in _SERVER_STAMP_KEYS:
        payload.pop(key, None)
    return payload


def _same_identity(
    row: EmissionActivity,
    body: EmissionActivityCreate,
    reporting_period: Optional[str],
) -> bool:
    stored = dict((row.raw or {}).get("_idempotency_context") or {})
    return (
        row.assessment_id == body.assessment_id
        and row.facility_id == body.facility_id
        and (row.method or "") == body.method
        and (row.category or "") == body.category.strip()
        and row.scope == body.scope
        and _same_quantity(row.quantity, body.quantity)
        and (row.unit or None) == (body.unit or None)
        and _same_quantity(row.emissions_tco2e, body.emissions_tco2e)
        and row.counterparty_id == body.counterparty_id
        and row.factor_dataset_id == body.factor_dataset_id
        and row.factor_row_id == body.factor_row_id
        and (row.legacy_source or "api") == (body.legacy_source or "api").strip()
        and row.legacy_id == body.legacy_id
        and stored.get("reporting_period") == reporting_period
        and _client_raw(row.raw) == _client_raw(body.raw)
    )


def _stamp_unverified(
    method: str,
    raw: Optional[dict],
    reporting_period: Optional[str] = None,
) -> dict:
    payload = dict(raw or {})
    context = dict(payload.get("_idempotency_context") or {})
    if reporting_period is not None:
        context["reporting_period"] = reporting_period
    if context:
        payload["_idempotency_context"] = context
    if method == "activity_data":
        payload["result_authority"] = "client_supplied_not_verified"
        payload["module"] = "corporate_legacy_import"
        payload["generic_write"] = True
        payload["reportable"] = False
    return payload


def _require_generic_writer(db: Session, ctx: OrgContext) -> None:
    require_module_access(db, ctx, "corporate_legacy_import", action="edit")


@router.get("", response_model=List[EmissionActivityOut])
def list_activities(
    assessment_id: Optional[uuid.UUID] = None,
    scope: Optional[int] = Query(default=None, ge=1, le=3),
    category: Optional[str] = None,
    legacy_source: Optional[str] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[EmissionActivity]:
    q = db.query(EmissionActivity).filter(
        EmissionActivity.organization_id == ctx.organization_id
    )
    if assessment_id is not None:
        q = q.filter(EmissionActivity.assessment_id == assessment_id)
    if scope is not None:
        q = q.filter(EmissionActivity.scope == scope)
    if category:
        q = q.filter(EmissionActivity.category == category)
    if legacy_source:
        q = q.filter(EmissionActivity.legacy_source == legacy_source)
    rows = q.order_by(EmissionActivity.created_at.asc()).all()

    def granted(code: str) -> bool:
        module = get_module(code)
        return module is not None and module_is_granted(db, ctx.organization_id, module)

    return [row for row in rows if method_listed(row.method, granted)]


@router.post("", response_model=EmissionActivityOut, status_code=status.HTTP_201_CREATED)
def create_activity(
    body: EmissionActivityCreate,
    response: Response,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> EmissionActivity:
    assessment = _get_org_assessment(db, ctx.organization_id, body.assessment_id)
    if body.facility_id is not None:
        facility_for_org(db, ctx.organization_id, body.facility_id)
    _require_generic_writer(db, ctx)
    assert_generic_method(body.method, body.emissions_tco2e is not None)
    key = _clean_key(body.idempotency_key)
    if key is not None:
        existing = (
            db.query(EmissionActivity)
            .filter(
                EmissionActivity.organization_id == ctx.organization_id,
                EmissionActivity.idempotency_key == key,
            )
            .first()
        )
        if existing is not None:
            if not _same_identity(existing, body, assessment.reporting_period):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key was already used with a different activity",
                )
            response.status_code = status.HTTP_200_OK
            return existing
    row = EmissionActivity(
        assessment_id=body.assessment_id,
        organization_id=ctx.organization_id,
        user_id=ctx.user.id,
        scope=body.scope,
        category=body.category.strip(),
        method=body.method,
        counterparty_id=body.counterparty_id,
        quantity=body.quantity,
        unit=body.unit,
        factor_dataset_id=body.factor_dataset_id,
        factor_row_id=body.factor_row_id,
        emissions_tco2e=body.emissions_tco2e,
        raw=guard_boundary(
            db,
            ctx.organization_id,
            method=body.method,
            category=body.category.strip(),
            source_identity=(body.raw or {}).get("source_identity"),
            raw=_stamp_unverified(body.method, body.raw, assessment.reporting_period),
        ),
        legacy_source=(body.legacy_source or "api").strip(),
        legacy_id=body.legacy_id,
        facility_id=body.facility_id,
        idempotency_key=key,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if key:
            raced = (
                db.query(EmissionActivity)
                .filter(
                    EmissionActivity.organization_id == ctx.organization_id,
                    EmissionActivity.idempotency_key == key,
                )
                .first()
            )
            if raced is not None:
                if _same_identity(raced, body, assessment.reporting_period):
                    response.status_code = status.HTTP_200_OK
                    return raced
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key was already used with a different activity",
                ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Could not create activity: {exc.orig}",
        ) from exc
    db.refresh(row)
    return row


@router.get("/{activity_id}", response_model=EmissionActivityOut)
def get_activity(
    activity_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> EmissionActivity:
    return _get_org_activity(db, ctx.organization_id, activity_id)


@router.patch("/{activity_id}", response_model=EmissionActivityOut)
def patch_activity(
    activity_id: uuid.UUID,
    body: EmissionActivityUpdate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> EmissionActivity:
    row = _get_org_activity(db, ctx.organization_id, activity_id)
    _require_generic_writer(db, ctx)
    data = body.model_dump(exclude_unset=True)
    if "category" in data and data["category"] is not None:
        data["category"] = data["category"].strip()
    if "idempotency_key" in data:
        data["idempotency_key"] = _clean_key(data["idempotency_key"])
    if data.get("facility_id") is not None:
        facility_for_org(db, ctx.organization_id, data["facility_id"])
    method = data.get("method", row.method)
    emissions_present = (
        data["emissions_tco2e"] is not None
        if "emissions_tco2e" in data
        else row.emissions_tco2e is not None
    )
    assert_generic_method(method, emissions_present)
    for key, value in data.items():
        setattr(row, key, value)
    row.raw = guard_boundary(
        db,
        ctx.organization_id,
        method=row.method,
        category=row.category,
        raw=_stamp_unverified(row.method, row.raw),
        exclude_id=row.id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.delete("/{activity_id}", response_model=MessageOut)
def delete_activity(
    activity_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> MessageOut:
    row = _get_org_activity(db, ctx.organization_id, activity_id)
    _require_generic_writer(db, ctx)
    assert_generic_method(row.method, False)
    db.delete(row)
    db.commit()
    return MessageOut(status="ok", message="Emission activity deleted")
