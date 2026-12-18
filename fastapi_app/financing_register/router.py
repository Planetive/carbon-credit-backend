"""Financing facility register routes. No hard-delete endpoints."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..auth_org import OrgContext
from ..db import get_db
from ..platform.access.authorization import (
    financing_register_can_read_pcaf_links,
    financing_register_can_read_pgt_links,
    require_financing_identity_access,
    require_financing_register_access,
)
from ..routers.deps import require_org_context
from . import historical_linking, service

router = APIRouter(prefix="/financing-facilities", tags=["financing-register"])


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SnapshotInput(StrictModel):
    reporting_year: int
    period_start: date
    period_end: date
    as_of_date: date
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    committed_amount: Optional[Decimal] = None
    disbursed_amount: Optional[Decimal] = None
    outstanding_amount: Optional[Decimal] = None
    taxonomy_assessment_amount: Optional[Decimal] = None


class FacilityCreate(StrictModel):
    counterparty_id: uuid.UUID
    facility_reference: str = Field(min_length=1, max_length=128)
    instrument_type: str
    instrument_other_description: Optional[str] = Field(default=None, max_length=500)
    purpose: Optional[str] = None
    currency: str = Field(min_length=3, max_length=3)
    origination_date: Optional[date] = None
    maturity_date: Optional[date] = None
    status: str = "active"
    reuse_financing_instance_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    initial_snapshot: Optional[SnapshotInput] = None


class FacilityUpdate(StrictModel):
    facility_reference: Optional[str] = Field(default=None, min_length=1, max_length=128)
    instrument_type: Optional[str] = None
    instrument_other_description: Optional[str] = Field(default=None, max_length=500)
    purpose: Optional[str] = None
    status: Optional[str] = None
    origination_date: Optional[date] = None
    maturity_date: Optional[date] = None


class SnapshotCorrection(StrictModel):
    correction_reason: str = Field(min_length=1, max_length=1000)
    reporting_year: Optional[int] = None
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    as_of_date: Optional[date] = None
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    committed_amount: Optional[Decimal] = None
    disbursed_amount: Optional[Decimal] = None
    outstanding_amount: Optional[Decimal] = None
    taxonomy_assessment_amount: Optional[Decimal] = None


class AllocationLine(StrictModel):
    label: str = Field(min_length=1, max_length=500)
    share: Optional[Decimal] = None
    amount: Optional[Decimal] = None


class AllocationsReplace(StrictModel):
    snapshot_id: uuid.UUID
    amount_kind: str
    allocations: List[AllocationLine] = Field(default_factory=list)


class HistoricalPcafLinkConfirm(StrictModel):
    financing_instance_id: str = Field(min_length=1, max_length=128)
    counterparty_id: uuid.UUID
    facility_reference: Optional[str] = Field(default=None, min_length=1, max_length=128)
    instrument_type: str = "term_loan"
    instrument_other_description: Optional[str] = Field(default=None, max_length=500)
    purpose: Optional[str] = None
    currency: str = Field(min_length=3, max_length=3)
    origination_date: Optional[date] = None
    maturity_date: Optional[date] = None
    status: str = "active"
    confirm_historical_link: bool = False
    # Forbidden on this path — amounts must be recorded separately.
    initial_snapshot: Optional[SnapshotInput] = None


def _actor(ctx: OrgContext) -> uuid.UUID:
    if ctx.user is None or getattr(ctx.user, "id", None) is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=401, detail="Authenticated user is required")
    return ctx.user.id


def _view(ctx: OrgContext = Depends(require_org_context), db: Session = Depends(get_db)) -> OrgContext:
    require_financing_register_access(db, ctx, action="view")
    return ctx


def _edit(ctx: OrgContext = Depends(require_org_context), db: Session = Depends(get_db)) -> OrgContext:
    require_financing_register_access(db, ctx, action="edit")
    return ctx


@router.get("")
@router.get("/")
def read_facilities(
    counterparty_id: Optional[uuid.UUID] = None,
    status_name: Optional[str] = Query(default=None, alias="status"),
    instrument_type: Optional[str] = None,
    reporting_year: Optional[int] = None,
    q: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_facilities(
        db,
        ctx.organization_id,
        counterparty_id=counterparty_id,
        status_name=status_name,
        instrument_type=instrument_type,
        reporting_year=reporting_year,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED, responses={200: {"description": "Replayed creation"}, 409: {"description": "Conflicting creation"}})
@router.post("/", status_code=status.HTTP_201_CREATED, responses={200: {"description": "Replayed creation"}, 409: {"description": "Conflicting creation"}})
def post_facility(
    body: FacilityCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    if body.reuse_financing_instance_id is not None:
        require_financing_identity_access(db, ctx)
    facility, replayed = service.create_or_replay_facility(
        db,
        ctx.organization_id,
        _actor(ctx),
        body.model_dump(mode="python"),
        idempotency_key,
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return facility


@router.get("/historical-pcaf/discovery")
def discover_historical_pcaf(
    counterparty_id: Optional[uuid.UUID] = None,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    """Read-only PCAF ↔ register identity discovery. Never invents amounts or identifiers."""
    require_financing_identity_access(db, ctx)
    return historical_linking.discover_historical_pcaf_links(
        db,
        ctx.organization_id,
        counterparty_id=counterparty_id,
    )


@router.post("/historical-pcaf/link", status_code=status.HTTP_201_CREATED)
def confirm_historical_pcaf_link(
    body: HistoricalPcafLinkConfirm,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    """Explicitly confirmed historical PCAF identity → facility link. Amounts stay null."""
    require_financing_identity_access(db, ctx)
    result = historical_linking.confirm_historical_pcaf_link(
        db,
        ctx.organization_id,
        _actor(ctx),
        body.model_dump(mode="python"),
        idempotency_key=idempotency_key,
    )
    if result.get("replayed"):
        response.status_code = status.HTTP_200_OK
    return result


@router.get("/{facility_id}")
def read_facility(
    facility_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.get_facility(db, ctx.organization_id, facility_id)


@router.patch("/{facility_id}")
def patch_facility(
    facility_id: uuid.UUID,
    body: FacilityUpdate,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.update_facility(
        db,
        ctx.organization_id,
        _actor(ctx),
        facility_id,
        body.model_dump(exclude_unset=True, mode="python"),
    )


@router.get("/{facility_id}/snapshots")
def read_snapshots(
    facility_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_snapshots(db, ctx.organization_id, facility_id)


@router.post("/{facility_id}/snapshots", status_code=status.HTTP_201_CREATED)
def post_snapshot(
    facility_id: uuid.UUID,
    body: SnapshotInput,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.create_snapshot(
        db,
        ctx.organization_id,
        _actor(ctx),
        facility_id,
        body.model_dump(mode="python"),
    )


@router.post("/{facility_id}/snapshots/{snapshot_id}/correct", status_code=status.HTTP_201_CREATED)
def post_snapshot_correction(
    facility_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    body: SnapshotCorrection,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.correct_snapshot(
        db,
        ctx.organization_id,
        _actor(ctx),
        facility_id,
        snapshot_id,
        body.model_dump(exclude_unset=True, mode="python"),
    )


@router.get("/{facility_id}/allocations")
def read_allocations(
    facility_id: uuid.UUID,
    snapshot_id: Optional[uuid.UUID] = None,
    amount_kind: Optional[str] = None,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_allocations(
        db,
        ctx.organization_id,
        facility_id,
        snapshot_id=snapshot_id,
        amount_kind=amount_kind,
    )


@router.put("/{facility_id}/allocations")
def put_allocations(
    facility_id: uuid.UUID,
    body: AllocationsReplace,
    ctx: OrgContext = Depends(_edit),
    db: Session = Depends(get_db),
):
    return service.replace_allocations(
        db,
        ctx.organization_id,
        _actor(ctx),
        facility_id,
        body.model_dump(mode="python"),
    )


@router.get("/{facility_id}/links")
def read_links(
    facility_id: uuid.UUID,
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_links(
        db,
        ctx.organization_id,
        facility_id,
        include_pcaf=financing_register_can_read_pcaf_links(db, ctx),
        include_pgt=financing_register_can_read_pgt_links(db, ctx),
    )


@router.get("/{facility_id}/history")
def read_history(
    facility_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: OrgContext = Depends(_view),
    db: Session = Depends(get_db),
):
    return service.list_history(db, ctx.organization_id, facility_id, limit=limit, offset=offset)
