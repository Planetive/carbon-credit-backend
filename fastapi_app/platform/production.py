"""Production and material register API. Does not calculate emissions or rewrite quantities."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..auth_org import OrgContext
from ..db import get_db
from ..routers.deps import require_org_context
from .access.authorization import facility_for_org, require_module_access
from .production_models import (
    IndustrialMaterial,
    IndustrialMaterialMovement,
    IndustrialOperationalNote,
    IndustrialProduct,
    IndustrialProductionRecord,
)
from .stock_reconcile import reconcile_stock

router = APIRouter(tags=["industrial-operations"])
MODULE = "industrial_operations"

MATERIAL_CATEGORIES = {"feedstock", "chemical", "catalyst", "packaging", "other"}
QUANTITY_STATES = {"reported", "explicit_zero", "missing", "unknown", "not_applicable"}
MOVEMENT_TYPES = {
    "receipt",
    "consumption",
    "opening_stock",
    "closing_stock",
    "transfer_in",
    "transfer_out",
    "adjustment_increase",
    "adjustment_decrease",
}
FEED_CLASSES = {"fresh", "recycled", "unknown", "not_applicable"}
ORIGINS = {"reported", "inferred"}
QUALITIES = {
    "as_reported",
    "missing",
    "explicit_zero",
    "unknown",
    "no_operation_confirmed",
    "token_unresolved",
}
BASES = {"actual", "estimated", "unknown"}


class ProductCreate(BaseModel):
    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    production_unit: str = Field(min_length=1, max_length=40)


class MaterialCreate(BaseModel):
    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    category: str
    measurement_unit: str = Field(min_length=1, max_length=40)


class ProductionCreate(BaseModel):
    facility_id: uuid.UUID
    product_id: uuid.UUID
    period_start: date
    period_end: date
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = Field(default=None, max_length=40)
    basis: Optional[str] = None
    source_reference: Optional[str] = Field(default=None, max_length=300)
    remark: Optional[str] = Field(default=None, max_length=500)
    quality_status: str = "as_reported"
    selected: bool = False


class MovementCreate(BaseModel):
    facility_id: uuid.UUID
    material_id: uuid.UUID
    period_start: date
    period_end: date
    movement_type: str
    feed_class: str
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = Field(default=None, max_length=40)
    quantity_origin: str = "reported"
    inventory_boundary: str = Field(min_length=1, max_length=80)
    source_reference: Optional[str] = Field(default=None, max_length=300)
    remark: Optional[str] = Field(default=None, max_length=500)
    quality_status: str = "as_reported"


class RecordPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quality_status: Optional[str] = None
    remark: Optional[str] = Field(default=None, max_length=500)
    selected: Optional[bool] = None


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    code: str
    name: str
    production_unit: str


class MaterialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    code: str
    name: str
    category: str
    measurement_unit: str


class ProductionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    product_id: uuid.UUID
    period_start: date
    period_end: date
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = None
    basis: Optional[str] = None
    source_reference: Optional[str] = None
    remark: Optional[str] = None
    quality_status: str
    selected: bool

    @classmethod
    def from_row(cls, row: IndustrialProductionRecord) -> "ProductionOut":
        return cls(
            id=row.id,
            organization_id=row.organization_id,
            facility_id=row.facility_id,
            product_id=row.product_id,
            period_start=row.period_start,
            period_end=row.period_end,
            quantity_state=row.quantity_state,
            quantity=_quantity_text(row.quantity),
            unit=row.unit,
            basis=row.basis,
            source_reference=row.source_reference,
            remark=row.remark,
            quality_status=row.quality_status,
            selected=bool(row.selected),
        )


class MovementOut(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    material_id: uuid.UUID
    period_start: date
    period_end: date
    movement_type: str
    feed_class: str
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = None
    quantity_origin: str
    inventory_boundary: str
    source_reference: Optional[str] = None
    remark: Optional[str] = None
    quality_status: str

    @classmethod
    def from_row(cls, row: IndustrialMaterialMovement) -> "MovementOut":
        return cls(
            id=row.id,
            organization_id=row.organization_id,
            facility_id=row.facility_id,
            material_id=row.material_id,
            period_start=row.period_start,
            period_end=row.period_end,
            movement_type=row.movement_type,
            feed_class=row.feed_class,
            quantity_state=row.quantity_state,
            quantity=_quantity_text(row.quantity),
            unit=row.unit,
            quantity_origin=row.quantity_origin,
            inventory_boundary=row.inventory_boundary,
            source_reference=row.source_reference,
            remark=row.remark,
            quality_status=row.quality_status,
        )


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subject_kind: str
    subject_id: uuid.UUID
    previous_quality_status: Optional[str] = None
    quality_status: Optional[str] = None
    previous_remark: Optional[str] = None
    remark: Optional[str] = None
    previous_selected: Optional[bool] = None
    selected: Optional[bool] = None


class ReconciliationOut(BaseModel):
    facility_id: str
    material_id: str
    period_start: str
    period_end: str
    inventory_boundary: str
    unit: str
    opening: Optional[str] = None
    receipts: Optional[str] = None
    receipts_by_feed: dict
    reported_consumption: Optional[str] = None
    inferred_consumption: Optional[str] = None
    consumption_by_feed: dict
    closing: Optional[str] = None
    status: str
    expected_closing: Optional[str] = None
    consumption_basis: Optional[str] = None
    note: str


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _choice(value: Optional[str], allowed: set, label: str) -> str:
    key = (value or "").strip()
    if key not in allowed:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Unknown {label}")
    return key


def _quantity_text(value: Union[Decimal, str, None]) -> Optional[str]:
    if value is None:
        return None
    return format(Decimal(str(value)), "f")


def _quantity(state: str, raw: Optional[str], unit: Optional[str]) -> tuple[str, Optional[Decimal], Optional[str]]:
    kind = _choice(state, QUANTITY_STATES, "quantity state")
    text = _clean(raw)
    stored_unit = _clean(unit)
    if stored_unit is not None and len(stored_unit) > 40:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unit is too long")
    if kind in {"missing", "unknown", "not_applicable"}:
        if text is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A missing, unknown, or not applicable quantity is not stored as a number",
            )
        return kind, None, stored_unit
    if text is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Enter the reported quantity")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Quantity is not a number")
    if not amount.is_finite() or amount < 0:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Quantity must be zero or greater")
    if stored_unit is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Enter the reported unit")
    if kind == "explicit_zero" and amount != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Explicit zero stores 0",
        )
    if kind == "reported" and amount == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Use explicit zero for a reported zero. A blank quantity stays missing",
        )
    return kind, amount, stored_unit


def _period(start: date, end: date) -> None:
    if end < start:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The period ends before it starts")


def _actor(ctx: OrgContext) -> Optional[uuid.UUID]:
    return None if ctx.user is None else ctx.user.id


def _product(db: Session, organization_id: uuid.UUID, product_id: uuid.UUID) -> IndustrialProduct:
    row = (
        db.query(IndustrialProduct)
        .filter(IndustrialProduct.id == product_id, IndustrialProduct.organization_id == organization_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found in current organization")
    return row


def _material(db: Session, organization_id: uuid.UUID, material_id: uuid.UUID) -> IndustrialMaterial:
    row = (
        db.query(IndustrialMaterial)
        .filter(IndustrialMaterial.id == material_id, IndustrialMaterial.organization_id == organization_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Material not found in current organization")
    return row


def _production(db: Session, organization_id: uuid.UUID, record_id: uuid.UUID) -> IndustrialProductionRecord:
    row = (
        db.query(IndustrialProductionRecord)
        .filter(
            IndustrialProductionRecord.id == record_id,
            IndustrialProductionRecord.organization_id == organization_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Production record not found")
    return row


def _movement(db: Session, organization_id: uuid.UUID, movement_id: uuid.UUID) -> IndustrialMaterialMovement:
    row = (
        db.query(IndustrialMaterialMovement)
        .filter(
            IndustrialMaterialMovement.id == movement_id,
            IndustrialMaterialMovement.organization_id == organization_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Material movement not found")
    return row


def _note(
    db: Session,
    ctx: OrgContext,
    *,
    kind: str,
    subject_id: uuid.UUID,
    previous_quality: Optional[str],
    quality: Optional[str],
    previous_remark: Optional[str],
    remark: Optional[str],
    previous_selected: Optional[bool] = None,
    selected: Optional[bool] = None,
) -> None:
    db.add(
        IndustrialOperationalNote(
            organization_id=ctx.organization_id,
            subject_kind=kind,
            subject_id=subject_id,
            previous_quality_status=previous_quality,
            quality_status=quality,
            previous_remark=previous_remark,
            remark=remark,
            previous_selected=previous_selected,
            selected=selected,
            created_by=_actor(ctx),
        )
    )


def _clear_selected(db: Session, ctx: OrgContext, row: IndustrialProductionRecord) -> None:
    siblings = (
        db.query(IndustrialProductionRecord)
        .filter(
            IndustrialProductionRecord.organization_id == ctx.organization_id,
            IndustrialProductionRecord.facility_id == row.facility_id,
            IndustrialProductionRecord.product_id == row.product_id,
            IndustrialProductionRecord.period_start == row.period_start,
            IndustrialProductionRecord.period_end == row.period_end,
        )
        .all()
    )
    for sibling in siblings:
        if sibling.id == row.id or not sibling.selected:
            continue
        _note(
            db,
            ctx,
            kind="production",
            subject_id=sibling.id,
            previous_quality=sibling.quality_status,
            quality=sibling.quality_status,
            previous_remark=sibling.remark,
            remark=sibling.remark,
            previous_selected=True,
            selected=False,
        )
        sibling.selected = False


def _retained() -> None:
    raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, detail="Industrial register rows are retained")


@router.get("/operations/products", response_model=List[ProductOut])
def list_products(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialProduct]:
    require_module_access(db, ctx, MODULE, action="view")
    return db.query(IndustrialProduct).filter(IndustrialProduct.organization_id == ctx.organization_id).all()


@router.post("/operations/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(
    body: ProductCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> IndustrialProduct:
    require_module_access(db, ctx, MODULE, action="edit")
    row = IndustrialProduct(
        organization_id=ctx.organization_id,
        code=body.code.strip(),
        name=body.name.strip(),
        production_unit=body.production_unit.strip(),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/operations/materials", response_model=List[MaterialOut])
def list_materials(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialMaterial]:
    require_module_access(db, ctx, MODULE, action="view")
    return db.query(IndustrialMaterial).filter(IndustrialMaterial.organization_id == ctx.organization_id).all()


@router.post("/operations/materials", response_model=MaterialOut, status_code=status.HTTP_201_CREATED)
def create_material(
    body: MaterialCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> IndustrialMaterial:
    require_module_access(db, ctx, MODULE, action="edit")
    row = IndustrialMaterial(
        organization_id=ctx.organization_id,
        code=body.code.strip(),
        name=body.name.strip(),
        category=_choice(body.category, MATERIAL_CATEGORIES, "material category"),
        measurement_unit=body.measurement_unit.strip(),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/operations/production", response_model=List[ProductionOut])
def list_production(
    facility_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[ProductionOut]:
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialProductionRecord).filter(IndustrialProductionRecord.organization_id == ctx.organization_id)
    if facility_id is not None:
        query = query.filter(IndustrialProductionRecord.facility_id == facility_id)
    if period_start is not None:
        query = query.filter(IndustrialProductionRecord.period_start == period_start)
    if period_end is not None:
        query = query.filter(IndustrialProductionRecord.period_end == period_end)
    return [ProductionOut.from_row(row) for row in query.all()]


@router.post("/operations/production", response_model=ProductionOut, status_code=status.HTTP_201_CREATED)
def create_production(
    body: ProductionCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> ProductionOut:
    require_module_access(db, ctx, MODULE, action="edit")
    facility_for_org(db, ctx.organization_id, body.facility_id)
    _product(db, ctx.organization_id, body.product_id)
    _period(body.period_start, body.period_end)
    state, amount, unit = _quantity(body.quantity_state, body.quantity, body.unit)
    basis = None if body.basis is None else _choice(body.basis, BASES, "production basis")
    quality = _choice(body.quality_status, QUALITIES, "data-quality status")
    row = IndustrialProductionRecord(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        product_id=body.product_id,
        period_start=body.period_start,
        period_end=body.period_end,
        quantity_state=state,
        quantity=amount,
        unit=unit,
        basis=basis,
        source_reference=_clean(body.source_reference),
        remark=_clean(body.remark),
        quality_status=quality,
        selected=False,
        created_by=_actor(ctx),
    )
    if body.selected:
        _clear_selected(db, ctx, row)
        row.selected = True
    db.add(row)
    db.commit()
    db.refresh(row)
    return ProductionOut.from_row(row)


@router.patch("/operations/production/{record_id}", response_model=ProductionOut)
def patch_production(
    record_id: uuid.UUID,
    body: RecordPatch,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> ProductionOut:
    require_module_access(db, ctx, MODULE, action="edit")
    row = _production(db, ctx.organization_id, record_id)
    quality = row.quality_status if body.quality_status is None else _choice(body.quality_status, QUALITIES, "data-quality status")
    remark = row.remark if body.remark is None else _clean(body.remark)
    selected = row.selected if body.selected is None else body.selected
    changed = quality != row.quality_status or remark != row.remark or selected != row.selected
    if changed:
        _note(
            db,
            ctx,
            kind="production",
            subject_id=row.id,
            previous_quality=row.quality_status,
            quality=quality,
            previous_remark=row.remark,
            remark=remark,
            previous_selected=row.selected,
            selected=selected,
        )
        if selected and not row.selected:
            _clear_selected(db, ctx, row)
        row.quality_status = quality
        row.remark = remark
        row.selected = selected
        db.commit()
        db.refresh(row)
    return ProductionOut.from_row(row)


@router.get("/operations/production/{record_id}/history", response_model=List[NoteOut])
def production_history(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialOperationalNote]:
    require_module_access(db, ctx, MODULE, action="view")
    _production(db, ctx.organization_id, record_id)
    return (
        db.query(IndustrialOperationalNote)
        .filter(
            IndustrialOperationalNote.organization_id == ctx.organization_id,
            IndustrialOperationalNote.subject_kind == "production",
            IndustrialOperationalNote.subject_id == record_id,
        )
        .all()
    )


@router.get("/operations/material-movements", response_model=List[MovementOut])
def list_movements(
    facility_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[MovementOut]:
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialMaterialMovement).filter(IndustrialMaterialMovement.organization_id == ctx.organization_id)
    if facility_id is not None:
        query = query.filter(IndustrialMaterialMovement.facility_id == facility_id)
    if period_start is not None:
        query = query.filter(IndustrialMaterialMovement.period_start == period_start)
    if period_end is not None:
        query = query.filter(IndustrialMaterialMovement.period_end == period_end)
    return [MovementOut.from_row(row) for row in query.all()]


@router.post("/operations/material-movements", response_model=MovementOut, status_code=status.HTTP_201_CREATED)
def create_movement(
    body: MovementCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> MovementOut:
    require_module_access(db, ctx, MODULE, action="edit")
    facility_for_org(db, ctx.organization_id, body.facility_id)
    _material(db, ctx.organization_id, body.material_id)
    _period(body.period_start, body.period_end)
    movement_type = _choice(body.movement_type, MOVEMENT_TYPES, "movement type")
    origin = _choice(body.quantity_origin, ORIGINS, "quantity origin")
    if origin == "inferred" and movement_type != "consumption":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only consumption can be marked inferred. Stock rows stay as reported",
        )
    state, amount, unit = _quantity(body.quantity_state, body.quantity, body.unit)
    row = IndustrialMaterialMovement(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        material_id=body.material_id,
        period_start=body.period_start,
        period_end=body.period_end,
        movement_type=movement_type,
        feed_class=_choice(body.feed_class, FEED_CLASSES, "material class"),
        quantity_state=state,
        quantity=amount,
        unit=unit,
        quantity_origin=origin,
        inventory_boundary=body.inventory_boundary.strip(),
        source_reference=_clean(body.source_reference),
        remark=_clean(body.remark),
        quality_status=_choice(body.quality_status, QUALITIES, "data-quality status"),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return MovementOut.from_row(row)


@router.patch("/operations/material-movements/{movement_id}", response_model=MovementOut)
def patch_movement(
    movement_id: uuid.UUID,
    body: RecordPatch,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> MovementOut:
    require_module_access(db, ctx, MODULE, action="edit")
    if body.selected is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Material movements do not use a selected flag",
        )
    row = _movement(db, ctx.organization_id, movement_id)
    quality = row.quality_status if body.quality_status is None else _choice(body.quality_status, QUALITIES, "data-quality status")
    remark = row.remark if body.remark is None else _clean(body.remark)
    if quality != row.quality_status or remark != row.remark:
        _note(
            db,
            ctx,
            kind="material_movement",
            subject_id=row.id,
            previous_quality=row.quality_status,
            quality=quality,
            previous_remark=row.remark,
            remark=remark,
        )
        row.quality_status = quality
        row.remark = remark
        db.commit()
        db.refresh(row)
    return MovementOut.from_row(row)


@router.get("/operations/material-movements/{movement_id}/history", response_model=List[NoteOut])
def movement_history(
    movement_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialOperationalNote]:
    require_module_access(db, ctx, MODULE, action="view")
    _movement(db, ctx.organization_id, movement_id)
    return (
        db.query(IndustrialOperationalNote)
        .filter(
            IndustrialOperationalNote.organization_id == ctx.organization_id,
            IndustrialOperationalNote.subject_kind == "material_movement",
            IndustrialOperationalNote.subject_id == movement_id,
        )
        .all()
    )


@router.get("/operations/reconciliation", response_model=List[ReconciliationOut])
def list_reconciliation(
    facility_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[dict]:
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialMaterialMovement).filter(IndustrialMaterialMovement.organization_id == ctx.organization_id)
    if facility_id is not None:
        query = query.filter(IndustrialMaterialMovement.facility_id == facility_id)
    if period_start is not None:
        query = query.filter(IndustrialMaterialMovement.period_start == period_start)
    if period_end is not None:
        query = query.filter(IndustrialMaterialMovement.period_end == period_end)
    payload = [
        {
            "facility_id": row.facility_id,
            "material_id": row.material_id,
            "period_start": row.period_start.isoformat(),
            "period_end": row.period_end.isoformat(),
            "inventory_boundary": row.inventory_boundary,
            "unit": row.unit,
            "movement_type": row.movement_type,
            "feed_class": row.feed_class,
            "quantity_state": row.quantity_state,
            "quantity": row.quantity,
            "quantity_origin": row.quantity_origin,
        }
        for row in query.all()
    ]
    return reconcile_stock(payload)


@router.delete("/operations/products/{product_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_product_delete(
    product_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _product(db, ctx.organization_id, product_id)
    _retained()


@router.delete("/operations/materials/{material_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_material_delete(
    material_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _material(db, ctx.organization_id, material_id)
    _retained()


@router.delete("/operations/production/{record_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_production_delete(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _production(db, ctx.organization_id, record_id)
    _retained()


@router.delete("/operations/material-movements/{movement_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_movement_delete(
    movement_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _movement(db, ctx.organization_id, movement_id)
    _retained()
