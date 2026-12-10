"""Fuel and electricity operational records. Does not calculate emissions or convert units."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from ..auth_org import OrgContext
from ..db import get_db
from ..routers.deps import require_org_context
from .access.authorization import facility_for_org, require_module_access
from .energy_models import (
    IndustrialElectricityRecord,
    IndustrialFuelRecord,
    IndustrialMeterReading,
    IndustrialOperatingRecord,
)
from .energy_reconcile import electricity_reconciliation, fuel_series_checks
from .industrial_models import IndustrialEquipment, IndustrialMeter
from .production_models import IndustrialOperationalNote

router = APIRouter(tags=["industrial-operations"])
MODULE = "industrial_operations"

FUEL_FAMILIES = {"natural_gas", "diesel", "other"}
RECORD_CLASSES = {"consumption", "purchase", "stock_issued"}
ENERGY_BASES = {"hhv_gcv", "ncv", "unknown"}
ELECTRICITY_ROLES = {"purchased", "onsite_generated", "export"}
READING_BANDS = {"total", "on_peak", "off_peak"}
OPERATING_KINDS = {"steam_generation", "operating_hours"}
QUALITIES = {"as_reported", "suspected_duplicate", "pending_review", "accepted"}
QUANTITY_STATES = {
    "reported",
    "explicit_zero",
    "missing",
    "unknown",
    "not_applicable",
    "no_operation_confirmed",
    "token_unresolved",
}
NON_NUMERIC = {"missing", "unknown", "not_applicable", "no_operation_confirmed", "token_unresolved"}
DASHES = {"-", "—", "–"}


class MeasurementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity_state: str = "missing"
    quantity: Optional[str] = None
    unit: Optional[str] = Field(default=None, max_length=40)

    @field_validator("quantity", mode="before")
    @classmethod
    def reject_dash(cls, value):
        if isinstance(value, str) and value.strip() in DASHES:
            raise ValueError("A dash is not zero and is not confirmed no operation.")
        return value


class FuelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    period_start: date
    period_end: date
    source_series: str = Field(min_length=1, max_length=80)
    fuel_code: str = Field(min_length=1, max_length=80)
    fuel_name: str = Field(min_length=1, max_length=200)
    fuel_family: str
    record_class: str
    energy_basis: str
    volume: MeasurementIn = Field(default_factory=MeasurementIn)
    mass: MeasurementIn = Field(default_factory=MeasurementIn)
    calorific: MeasurementIn = Field(default_factory=MeasurementIn)
    energy: MeasurementIn = Field(default_factory=MeasurementIn)
    source_reference: Optional[str] = Field(default=None, max_length=300)
    remark: Optional[str] = Field(default=None, max_length=500)
    quality_status: str = "as_reported"


class ElectricityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    period_start: date
    period_end: date
    source_series: str = Field(min_length=1, max_length=80)
    electricity_role: str
    reading_band: str = "total"
    supplier: Optional[str] = Field(default=None, max_length=200)
    generation_source: Optional[str] = Field(default=None, max_length=200)
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = Field(default=None, max_length=40)
    source_reference: Optional[str] = Field(default=None, max_length=300)
    remark: Optional[str] = Field(default=None, max_length=500)
    quality_status: str = "as_reported"

    @field_validator("quantity", mode="before")
    @classmethod
    def reject_dash(cls, value):
        if isinstance(value, str) and value.strip() in DASHES:
            raise ValueError("A dash is not zero and is not confirmed no operation.")
        return value


class ReadingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facility_id: uuid.UUID
    meter_id: uuid.UUID
    period_start: date
    period_end: date
    read_on: date
    source_series: str = Field(min_length=1, max_length=80)
    reading_band: str = "total"
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = Field(default=None, max_length=40)
    source_reference: Optional[str] = Field(default=None, max_length=300)
    remark: Optional[str] = Field(default=None, max_length=500)
    quality_status: str = "as_reported"

    @field_validator("quantity", mode="before")
    @classmethod
    def reject_dash(cls, value):
        if isinstance(value, str) and value.strip() in DASHES:
            raise ValueError("A dash is not zero and is not confirmed no operation.")
        return value


class OperatingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    period_start: date
    period_end: date
    source_series: str = Field(min_length=1, max_length=80)
    record_kind: str
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = Field(default=None, max_length=40)
    source_reference: Optional[str] = Field(default=None, max_length=300)
    remark: Optional[str] = Field(default=None, max_length=500)
    quality_status: str = "as_reported"

    @field_validator("quantity", mode="before")
    @classmethod
    def reject_dash(cls, value):
        if isinstance(value, str) and value.strip() in DASHES:
            raise ValueError("A dash is not zero and is not confirmed no operation.")
        return value


class RecordPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quality_status: Optional[str] = None
    remark: Optional[str] = Field(default=None, max_length=500)


class MeasurementOut(BaseModel):
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = None


class FuelOut(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    period_start: date
    period_end: date
    source_series: str
    fuel_code: str
    fuel_name: str
    fuel_family: str
    record_class: str
    energy_basis: str
    volume: MeasurementOut
    mass: MeasurementOut
    calorific: MeasurementOut
    energy: MeasurementOut
    source_reference: Optional[str] = None
    remark: Optional[str] = None
    quality_status: str

    @classmethod
    def from_row(cls, row: IndustrialFuelRecord) -> "FuelOut":
        return cls(
            id=row.id,
            organization_id=row.organization_id,
            facility_id=row.facility_id,
            equipment_id=row.equipment_id,
            meter_id=row.meter_id,
            period_start=row.period_start,
            period_end=row.period_end,
            source_series=row.source_series,
            fuel_code=row.fuel_code,
            fuel_name=row.fuel_name,
            fuel_family=row.fuel_family,
            record_class=row.record_class,
            energy_basis=row.energy_basis,
            volume=MeasurementOut(quantity_state=row.volume_state, quantity=_quantity_text(row.volume_quantity), unit=row.volume_unit),
            mass=MeasurementOut(quantity_state=row.mass_state, quantity=_quantity_text(row.mass_quantity), unit=row.mass_unit),
            calorific=MeasurementOut(
                quantity_state=row.calorific_state,
                quantity=_quantity_text(row.calorific_quantity),
                unit=row.calorific_unit,
            ),
            energy=MeasurementOut(quantity_state=row.energy_state, quantity=_quantity_text(row.energy_quantity), unit=row.energy_unit),
            source_reference=row.source_reference,
            remark=row.remark,
            quality_status=row.quality_status,
        )


class ElectricityOut(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    period_start: date
    period_end: date
    source_series: str
    electricity_role: str
    reading_band: str
    supplier: Optional[str] = None
    generation_source: Optional[str] = None
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = None
    source_reference: Optional[str] = None
    remark: Optional[str] = None
    quality_status: str

    @classmethod
    def from_row(cls, row: IndustrialElectricityRecord) -> "ElectricityOut":
        return cls(
            id=row.id,
            organization_id=row.organization_id,
            facility_id=row.facility_id,
            equipment_id=row.equipment_id,
            meter_id=row.meter_id,
            period_start=row.period_start,
            period_end=row.period_end,
            source_series=row.source_series,
            electricity_role=row.electricity_role,
            reading_band=row.reading_band,
            supplier=row.supplier,
            generation_source=row.generation_source,
            quantity_state=row.quantity_state,
            quantity=_quantity_text(row.quantity),
            unit=row.unit,
            source_reference=row.source_reference,
            remark=row.remark,
            quality_status=row.quality_status,
        )


class ReadingOut(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    meter_id: uuid.UUID
    period_start: date
    period_end: date
    read_on: date
    source_series: str
    reading_band: str
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = None
    source_reference: Optional[str] = None
    remark: Optional[str] = None
    quality_status: str

    @classmethod
    def from_row(cls, row: IndustrialMeterReading) -> "ReadingOut":
        return cls(
            id=row.id,
            organization_id=row.organization_id,
            facility_id=row.facility_id,
            meter_id=row.meter_id,
            period_start=row.period_start,
            period_end=row.period_end,
            read_on=row.read_on,
            source_series=row.source_series,
            reading_band=row.reading_band,
            quantity_state=row.quantity_state,
            quantity=_quantity_text(row.quantity),
            unit=row.unit,
            source_reference=row.source_reference,
            remark=row.remark,
            quality_status=row.quality_status,
        )


class OperatingOut(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    period_start: date
    period_end: date
    source_series: str
    record_kind: str
    quantity_state: str
    quantity: Optional[str] = None
    unit: Optional[str] = None
    source_reference: Optional[str] = None
    remark: Optional[str] = None
    quality_status: str

    @classmethod
    def from_row(cls, row: IndustrialOperatingRecord) -> "OperatingOut":
        return cls(
            id=row.id,
            organization_id=row.organization_id,
            facility_id=row.facility_id,
            equipment_id=row.equipment_id,
            meter_id=row.meter_id,
            period_start=row.period_start,
            period_end=row.period_end,
            source_series=row.source_series,
            record_kind=row.record_kind,
            quantity_state=row.quantity_state,
            quantity=_quantity_text(row.quantity),
            unit=row.unit,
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


class EnergyChecksOut(BaseModel):
    fuel: list
    electricity: list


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
    if text in DASHES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A dash is not zero and is not confirmed no operation.",
        )
    stored_unit = _clean(unit)
    if stored_unit is not None and len(stored_unit) > 40:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unit is too long")
    if kind in NON_NUMERIC:
        if text is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="That quantity state does not store a number",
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
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Explicit zero stores 0")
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


def _equipment(db: Session, organization_id: uuid.UUID, equipment_id: uuid.UUID) -> IndustrialEquipment:
    row = (
        db.query(IndustrialEquipment)
        .filter(IndustrialEquipment.id == equipment_id, IndustrialEquipment.organization_id == organization_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Equipment not found in current organization")
    return row


def _meter(db: Session, organization_id: uuid.UUID, meter_id: uuid.UUID) -> IndustrialMeter:
    row = (
        db.query(IndustrialMeter)
        .filter(IndustrialMeter.id == meter_id, IndustrialMeter.organization_id == organization_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meter not found in current organization")
    return row


def _place(db: Session, ctx: OrgContext, facility_id: uuid.UUID, equipment_id: Optional[uuid.UUID], meter_id: Optional[uuid.UUID]) -> None:
    facility_for_org(db, ctx.organization_id, facility_id)
    if equipment_id is not None:
        equipment = _equipment(db, ctx.organization_id, equipment_id)
        if equipment.facility_id != facility_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Record facility does not match the equipment facility",
            )
    if meter_id is not None:
        meter = _meter(db, ctx.organization_id, meter_id)
        if meter.facility_id != facility_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Record facility does not match the meter facility",
            )
        if equipment_id is not None and meter.equipment_id not in (None, equipment_id):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Record equipment does not match the meter equipment",
            )


def _note(db: Session, ctx: OrgContext, *, kind: str, subject_id: uuid.UUID, previous_quality: Optional[str], quality: Optional[str], previous_remark: Optional[str], remark: Optional[str]) -> None:
    db.add(
        IndustrialOperationalNote(
            organization_id=ctx.organization_id,
            subject_kind=kind,
            subject_id=subject_id,
            previous_quality_status=previous_quality,
            quality_status=quality,
            previous_remark=previous_remark,
            remark=remark,
            created_by=_actor(ctx),
        )
    )


def _touch(row) -> None:
    row.updated_at = datetime.now(timezone.utc)


def _apply_patch(db: Session, ctx: OrgContext, row, body: RecordPatch, kind: str) -> None:
    if body.quality_status is None and body.remark is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Nothing to update")
    previous_quality = row.quality_status
    previous_remark = row.remark
    if body.quality_status is not None:
        row.quality_status = _choice(body.quality_status, QUALITIES, "quality status")
    if body.remark is not None:
        row.remark = _clean(body.remark)
    _touch(row)
    _note(
        db,
        ctx,
        kind=kind,
        subject_id=row.id,
        previous_quality=previous_quality,
        quality=row.quality_status,
        previous_remark=previous_remark,
        remark=row.remark,
    )


def _scoped(query, model, db: Session, ctx: OrgContext, facility_id, equipment_id, meter_id, period_start, period_end):
    query = query.filter(model.organization_id == ctx.organization_id)
    if facility_id is not None:
        facility_for_org(db, ctx.organization_id, facility_id)
        query = query.filter(model.facility_id == facility_id)
    if equipment_id is not None and hasattr(model, "equipment_id"):
        query = query.filter(model.equipment_id == equipment_id)
    if meter_id is not None:
        query = query.filter(model.meter_id == meter_id)
    if period_start is not None:
        query = query.filter(model.period_start == period_start)
    if period_end is not None:
        query = query.filter(model.period_end == period_end)
    return query


def _one(db: Session, model, organization_id: uuid.UUID, record_id: uuid.UUID, label: str):
    row = db.query(model).filter(model.id == record_id, model.organization_id == organization_id).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} not found")
    return row


def _retained() -> None:
    raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, detail="Industrial register rows are retained")


@router.get("/operations/fuel", response_model=List[FuelOut])
def list_fuel(
    facility_id: Optional[uuid.UUID] = None,
    equipment_id: Optional[uuid.UUID] = None,
    meter_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[FuelOut]:
    require_module_access(db, ctx, MODULE, action="view")
    query = _scoped(db.query(IndustrialFuelRecord), IndustrialFuelRecord, db, ctx, facility_id, equipment_id, meter_id, period_start, period_end)
    return [FuelOut.from_row(row) for row in query.all()]


@router.post("/operations/fuel", response_model=FuelOut, status_code=status.HTTP_201_CREATED)
def create_fuel(
    body: FuelCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> FuelOut:
    require_module_access(db, ctx, MODULE, action="edit")
    _period(body.period_start, body.period_end)
    _place(db, ctx, body.facility_id, body.equipment_id, body.meter_id)
    volume = _quantity(body.volume.quantity_state, body.volume.quantity, body.volume.unit)
    mass = _quantity(body.mass.quantity_state, body.mass.quantity, body.mass.unit)
    calorific = _quantity(body.calorific.quantity_state, body.calorific.quantity, body.calorific.unit)
    energy = _quantity(body.energy.quantity_state, body.energy.quantity, body.energy.unit)
    row = IndustrialFuelRecord(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        equipment_id=body.equipment_id,
        meter_id=body.meter_id,
        period_start=body.period_start,
        period_end=body.period_end,
        source_series=body.source_series.strip(),
        fuel_code=body.fuel_code.strip(),
        fuel_name=body.fuel_name.strip(),
        fuel_family=_choice(body.fuel_family, FUEL_FAMILIES, "fuel family"),
        record_class=_choice(body.record_class, RECORD_CLASSES, "fuel record class"),
        energy_basis=_choice(body.energy_basis, ENERGY_BASES, "energy basis"),
        volume_state=volume[0],
        volume_quantity=volume[1],
        volume_unit=volume[2],
        mass_state=mass[0],
        mass_quantity=mass[1],
        mass_unit=mass[2],
        calorific_state=calorific[0],
        calorific_quantity=calorific[1],
        calorific_unit=calorific[2],
        energy_state=energy[0],
        energy_quantity=energy[1],
        energy_unit=energy[2],
        source_reference=_clean(body.source_reference),
        remark=_clean(body.remark),
        quality_status=_choice(body.quality_status, QUALITIES, "quality status"),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return FuelOut.from_row(row)


@router.patch("/operations/fuel/{record_id}", response_model=FuelOut)
def patch_fuel(
    record_id: uuid.UUID,
    body: RecordPatch,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> FuelOut:
    require_module_access(db, ctx, MODULE, action="edit")
    row = _one(db, IndustrialFuelRecord, ctx.organization_id, record_id, "Fuel record")
    _apply_patch(db, ctx, row, body, "fuel")
    db.commit()
    db.refresh(row)
    return FuelOut.from_row(row)


@router.get("/operations/fuel/{record_id}/history", response_model=List[NoteOut])
def fuel_history(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialOperationalNote]:
    require_module_access(db, ctx, MODULE, action="view")
    _one(db, IndustrialFuelRecord, ctx.organization_id, record_id, "Fuel record")
    return (
        db.query(IndustrialOperationalNote)
        .filter(
            IndustrialOperationalNote.organization_id == ctx.organization_id,
            IndustrialOperationalNote.subject_kind == "fuel",
            IndustrialOperationalNote.subject_id == record_id,
        )
        .all()
    )


@router.get("/operations/electricity", response_model=List[ElectricityOut])
def list_electricity(
    facility_id: Optional[uuid.UUID] = None,
    equipment_id: Optional[uuid.UUID] = None,
    meter_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[ElectricityOut]:
    require_module_access(db, ctx, MODULE, action="view")
    query = _scoped(
        db.query(IndustrialElectricityRecord),
        IndustrialElectricityRecord,
        db,
        ctx,
        facility_id,
        equipment_id,
        meter_id,
        period_start,
        period_end,
    )
    return [ElectricityOut.from_row(row) for row in query.all()]


@router.post("/operations/electricity", response_model=ElectricityOut, status_code=status.HTTP_201_CREATED)
def create_electricity(
    body: ElectricityCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> ElectricityOut:
    require_module_access(db, ctx, MODULE, action="edit")
    _period(body.period_start, body.period_end)
    _place(db, ctx, body.facility_id, body.equipment_id, body.meter_id)
    state, amount, unit = _quantity(body.quantity_state, body.quantity, body.unit)
    row = IndustrialElectricityRecord(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        equipment_id=body.equipment_id,
        meter_id=body.meter_id,
        period_start=body.period_start,
        period_end=body.period_end,
        source_series=body.source_series.strip(),
        electricity_role=_choice(body.electricity_role, ELECTRICITY_ROLES, "electricity role"),
        reading_band=_choice(body.reading_band, READING_BANDS, "reading band"),
        supplier=_clean(body.supplier),
        generation_source=_clean(body.generation_source),
        quantity_state=state,
        quantity=amount,
        unit=unit,
        source_reference=_clean(body.source_reference),
        remark=_clean(body.remark),
        quality_status=_choice(body.quality_status, QUALITIES, "quality status"),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return ElectricityOut.from_row(row)


@router.patch("/operations/electricity/{record_id}", response_model=ElectricityOut)
def patch_electricity(
    record_id: uuid.UUID,
    body: RecordPatch,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> ElectricityOut:
    require_module_access(db, ctx, MODULE, action="edit")
    row = _one(db, IndustrialElectricityRecord, ctx.organization_id, record_id, "Electricity record")
    _apply_patch(db, ctx, row, body, "electricity")
    db.commit()
    db.refresh(row)
    return ElectricityOut.from_row(row)


@router.get("/operations/electricity/{record_id}/history", response_model=List[NoteOut])
def electricity_history(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialOperationalNote]:
    require_module_access(db, ctx, MODULE, action="view")
    _one(db, IndustrialElectricityRecord, ctx.organization_id, record_id, "Electricity record")
    return (
        db.query(IndustrialOperationalNote)
        .filter(
            IndustrialOperationalNote.organization_id == ctx.organization_id,
            IndustrialOperationalNote.subject_kind == "electricity",
            IndustrialOperationalNote.subject_id == record_id,
        )
        .all()
    )


@router.get("/operations/meter-readings", response_model=List[ReadingOut])
def list_readings(
    facility_id: Optional[uuid.UUID] = None,
    meter_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[ReadingOut]:
    require_module_access(db, ctx, MODULE, action="view")
    query = _scoped(db.query(IndustrialMeterReading), IndustrialMeterReading, db, ctx, facility_id, None, meter_id, period_start, period_end)
    return [ReadingOut.from_row(row) for row in query.all()]


@router.post("/operations/meter-readings", response_model=ReadingOut, status_code=status.HTTP_201_CREATED)
def create_reading(
    body: ReadingCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> ReadingOut:
    require_module_access(db, ctx, MODULE, action="edit")
    _period(body.period_start, body.period_end)
    _place(db, ctx, body.facility_id, None, body.meter_id)
    state, amount, unit = _quantity(body.quantity_state, body.quantity, body.unit)
    row = IndustrialMeterReading(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        meter_id=body.meter_id,
        period_start=body.period_start,
        period_end=body.period_end,
        read_on=body.read_on,
        source_series=body.source_series.strip(),
        reading_band=_choice(body.reading_band, READING_BANDS, "reading band"),
        quantity_state=state,
        quantity=amount,
        unit=unit,
        source_reference=_clean(body.source_reference),
        remark=_clean(body.remark),
        quality_status=_choice(body.quality_status, QUALITIES, "quality status"),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return ReadingOut.from_row(row)


@router.patch("/operations/meter-readings/{record_id}", response_model=ReadingOut)
def patch_reading(
    record_id: uuid.UUID,
    body: RecordPatch,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> ReadingOut:
    require_module_access(db, ctx, MODULE, action="edit")
    row = _one(db, IndustrialMeterReading, ctx.organization_id, record_id, "Meter reading")
    _apply_patch(db, ctx, row, body, "meter_reading")
    db.commit()
    db.refresh(row)
    return ReadingOut.from_row(row)


@router.get("/operations/meter-readings/{record_id}/history", response_model=List[NoteOut])
def reading_history(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialOperationalNote]:
    require_module_access(db, ctx, MODULE, action="view")
    _one(db, IndustrialMeterReading, ctx.organization_id, record_id, "Meter reading")
    return (
        db.query(IndustrialOperationalNote)
        .filter(
            IndustrialOperationalNote.organization_id == ctx.organization_id,
            IndustrialOperationalNote.subject_kind == "meter_reading",
            IndustrialOperationalNote.subject_id == record_id,
        )
        .all()
    )


@router.get("/operations/operating-records", response_model=List[OperatingOut])
def list_operating(
    facility_id: Optional[uuid.UUID] = None,
    equipment_id: Optional[uuid.UUID] = None,
    meter_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[OperatingOut]:
    require_module_access(db, ctx, MODULE, action="view")
    query = _scoped(
        db.query(IndustrialOperatingRecord),
        IndustrialOperatingRecord,
        db,
        ctx,
        facility_id,
        equipment_id,
        meter_id,
        period_start,
        period_end,
    )
    return [OperatingOut.from_row(row) for row in query.all()]


@router.post("/operations/operating-records", response_model=OperatingOut, status_code=status.HTTP_201_CREATED)
def create_operating(
    body: OperatingCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> OperatingOut:
    require_module_access(db, ctx, MODULE, action="edit")
    _period(body.period_start, body.period_end)
    _place(db, ctx, body.facility_id, body.equipment_id, body.meter_id)
    state, amount, unit = _quantity(body.quantity_state, body.quantity, body.unit)
    row = IndustrialOperatingRecord(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        equipment_id=body.equipment_id,
        meter_id=body.meter_id,
        period_start=body.period_start,
        period_end=body.period_end,
        source_series=body.source_series.strip(),
        record_kind=_choice(body.record_kind, OPERATING_KINDS, "operating record kind"),
        quantity_state=state,
        quantity=amount,
        unit=unit,
        source_reference=_clean(body.source_reference),
        remark=_clean(body.remark),
        quality_status=_choice(body.quality_status, QUALITIES, "quality status"),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return OperatingOut.from_row(row)


@router.patch("/operations/operating-records/{record_id}", response_model=OperatingOut)
def patch_operating(
    record_id: uuid.UUID,
    body: RecordPatch,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> OperatingOut:
    require_module_access(db, ctx, MODULE, action="edit")
    row = _one(db, IndustrialOperatingRecord, ctx.organization_id, record_id, "Operating record")
    _apply_patch(db, ctx, row, body, "operating")
    db.commit()
    db.refresh(row)
    return OperatingOut.from_row(row)


@router.get("/operations/operating-records/{record_id}/history", response_model=List[NoteOut])
def operating_history(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialOperationalNote]:
    require_module_access(db, ctx, MODULE, action="view")
    _one(db, IndustrialOperatingRecord, ctx.organization_id, record_id, "Operating record")
    return (
        db.query(IndustrialOperationalNote)
        .filter(
            IndustrialOperationalNote.organization_id == ctx.organization_id,
            IndustrialOperationalNote.subject_kind == "operating",
            IndustrialOperationalNote.subject_id == record_id,
        )
        .all()
    )


@router.get("/operations/energy-checks", response_model=EnergyChecksOut)
def list_energy_checks(
    facility_id: Optional[uuid.UUID] = None,
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> EnergyChecksOut:
    require_module_access(db, ctx, MODULE, action="view")
    fuel = _scoped(db.query(IndustrialFuelRecord), IndustrialFuelRecord, db, ctx, facility_id, None, None, period_start, period_end).all()
    monthly = _scoped(
        db.query(IndustrialElectricityRecord),
        IndustrialElectricityRecord,
        db,
        ctx,
        facility_id,
        None,
        None,
        period_start,
        period_end,
    ).all()
    # Register checks need the previous cumulative reading, which belongs to the prior period.
    readings = _scoped(db.query(IndustrialMeterReading), IndustrialMeterReading, db, ctx, facility_id, None, None, None, None).all()
    electricity = electricity_reconciliation(readings, monthly)
    if period_end is not None:
        electricity = [
            row for row in electricity
            if row.get("later_read_on") in (None, period_end.isoformat())
        ]
    return EnergyChecksOut(fuel=fuel_series_checks(fuel), electricity=electricity)


@router.delete("/operations/fuel/{record_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_fuel_delete(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _one(db, IndustrialFuelRecord, ctx.organization_id, record_id, "Fuel record")
    _retained()


@router.delete("/operations/electricity/{record_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_electricity_delete(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _one(db, IndustrialElectricityRecord, ctx.organization_id, record_id, "Electricity record")
    _retained()


@router.delete("/operations/meter-readings/{record_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_reading_delete(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _one(db, IndustrialMeterReading, ctx.organization_id, record_id, "Meter reading")
    _retained()


@router.delete("/operations/operating-records/{record_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_operating_delete(
    record_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _one(db, IndustrialOperatingRecord, ctx.organization_id, record_id, "Operating record")
    _retained()
