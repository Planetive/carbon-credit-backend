"""Portfolio exposure reconciliation routes."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..auth_org import OrgContext
from ..db import get_db
from ..platform.access.authorization import require_financing_register_access
from ..routers.deps import require_org_context
from . import service

router = APIRouter(prefix="/exposure-reconciliation", tags=["exposure-reconciliation"])


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exposure_id: uuid.UUID
    financing_facility_id: uuid.UUID
    note: Optional[str] = Field(default=None, max_length=500)


@router.get("")
@router.get("/")
def read_reconciliation(
    reporting_year: int = Query(..., ge=2000, le=2100),
    currency: str = Query(..., min_length=3, max_length=3),
    amount_basis: str = Query(default="outstanding_financing"),
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    return service.portfolio_reconciliation(
        db,
        ctx.organization_id,
        reporting_year=reporting_year,
        currency=currency,
        amount_basis=amount_basis,
        period_start=period_start,
        period_end=period_end,
    )


@router.post("/confirm")
def confirm_reconciliation(
    body: ConfirmBody,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    if ctx.user is None or getattr(ctx.user, "id", None) is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=401, detail="Authenticated user is required")
    require_financing_register_access(db, ctx, action="edit")
    return service.confirm_reconciliation(
        db,
        ctx.organization_id,
        ctx.user.id,
        exposure_id=body.exposure_id,
        financing_facility_id=body.financing_facility_id,
        note=body.note,
    )
