"""Equipment and meter register API. Does not calculate or store quantities."""

from __future__ import annotations

import uuid
from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..auth_org import OrgContext
from ..db import get_db
from ..routers.deps import require_org_context
from .access.authorization import facility_for_org, require_module_access
from .industrial_models import (
    IndustrialEquipment,
    IndustrialEquipmentStatus,
    IndustrialMeter,
    IndustrialProcessStream,
)

router = APIRouter(tags=["industrial-operations"])
MODULE = "industrial_operations"

CATEGORIES = {"boiler", "gas_turbine", "generator", "reactor", "crystallizer", "other"}
STATUSES = {"operating", "standby", "offline", "retired", "unknown"}
MEDIA = {
    "gas",
    "steam",
    "electricity",
    "liquid",
    "concentration",
    "level",
    "flow",
    "temperature",
    "power",
    "other",
}
MEASUREMENTS = {
    "interval_quantity",
    "cumulative_register",
    "concentration",
    "level",
    "flow",
    "temperature",
    "power",
    "status",
    "other",
}
METER_TRANSMITTERS = {"installed", "unknown"}
STREAM_TRANSMITTERS = {"installed", "absent", "unknown"}


class EquipmentCreate(BaseModel):
    facility_id: uuid.UUID
    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    category: str
    equipment_type: str = Field(min_length=1, max_length=80)
    operating_status: str
    effective_on: date
    source_reference: Optional[str] = Field(default=None, max_length=300)


class StatusCreate(BaseModel):
    operating_status: str
    effective_on: date
    source_reference: Optional[str] = Field(default=None, max_length=300)


class MeterCreate(BaseModel):
    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    source_key: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    medium: str
    measurement_type: str
    unit: str = Field(min_length=1, max_length=40)
    transmitter_state: str
    source_reference: Optional[str] = Field(default=None, max_length=300)
    calibration_on: Optional[date] = None
    calibration_note: Optional[str] = Field(default=None, max_length=300)


class EquipmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    code: str
    name: str
    category: str
    equipment_type: str
    operating_status: str
    source_reference: Optional[str] = None


class StatusOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    equipment_id: uuid.UUID
    operating_status: str
    effective_on: date
    source_reference: Optional[str] = None


class MeterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    source_key: str
    name: str
    medium: str
    measurement_type: str
    unit: str
    transmitter_state: str
    source_reference: Optional[str] = None
    calibration_on: Optional[date] = None
    calibration_note: Optional[str] = None


class StreamOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    stream_role: str
    transmitter_state: str
    source_reference: Optional[str] = None


class StreamCreate(BaseModel):
    facility_id: uuid.UUID
    equipment_id: Optional[uuid.UUID] = None
    meter_id: Optional[uuid.UUID] = None
    stream_role: str = Field(min_length=1, max_length=80)
    transmitter_state: str
    source_reference: Optional[str] = Field(default=None, max_length=300)


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _choice(value: str, allowed: set, label: str) -> str:
    key = value.strip()
    if key not in allowed:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Unknown {label}")
    return key


def _equipment(db: Session, organization_id: uuid.UUID, equipment_id: uuid.UUID) -> IndustrialEquipment:
    row = (
        db.query(IndustrialEquipment)
        .filter(
            IndustrialEquipment.id == equipment_id,
            IndustrialEquipment.organization_id == organization_id,
        )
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


def _actor(ctx: OrgContext) -> Optional[uuid.UUID]:
    return None if ctx.user is None else ctx.user.id


@router.get("/operations/equipment", response_model=List[EquipmentOut])
def list_equipment(
    facility_id: Optional[uuid.UUID] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialEquipment]:
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialEquipment).filter(IndustrialEquipment.organization_id == ctx.organization_id)
    if facility_id is not None:
        facility_for_org(db, ctx.organization_id, facility_id)
        query = query.filter(IndustrialEquipment.facility_id == facility_id)
    return query.all()


@router.post("/operations/equipment", response_model=EquipmentOut, status_code=status.HTTP_201_CREATED)
def create_equipment(
    body: EquipmentCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> IndustrialEquipment:
    require_module_access(db, ctx, MODULE, action="edit")
    facility_for_org(db, ctx.organization_id, body.facility_id)
    category = _choice(body.category, CATEGORIES, "equipment category")
    operating = _choice(body.operating_status, STATUSES, "equipment status")
    row = IndustrialEquipment(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        code=body.code.strip(),
        name=body.name.strip(),
        category=category,
        equipment_type=body.equipment_type.strip(),
        operating_status=operating,
        source_reference=_clean(body.source_reference),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.flush()
    db.add(
        IndustrialEquipmentStatus(
            organization_id=ctx.organization_id,
            equipment_id=row.id,
            operating_status=operating,
            effective_on=body.effective_on,
            source_reference=_clean(body.source_reference),
            created_by=_actor(ctx),
        )
    )
    db.commit()
    db.refresh(row)
    return row


@router.get("/operations/equipment/{equipment_id}/status", response_model=List[StatusOut])
def list_status(
    equipment_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialEquipmentStatus]:
    require_module_access(db, ctx, MODULE, action="view")
    _equipment(db, ctx.organization_id, equipment_id)
    return (
        db.query(IndustrialEquipmentStatus)
        .filter(
            IndustrialEquipmentStatus.organization_id == ctx.organization_id,
            IndustrialEquipmentStatus.equipment_id == equipment_id,
        )
        .all()
    )


@router.post(
    "/operations/equipment/{equipment_id}/status",
    response_model=StatusOut,
    status_code=status.HTTP_201_CREATED,
)
def add_status(
    equipment_id: uuid.UUID,
    body: StatusCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> IndustrialEquipmentStatus:
    require_module_access(db, ctx, MODULE, action="edit")
    equipment = _equipment(db, ctx.organization_id, equipment_id)
    operating = _choice(body.operating_status, STATUSES, "equipment status")
    event = IndustrialEquipmentStatus(
        organization_id=ctx.organization_id,
        equipment_id=equipment.id,
        operating_status=operating,
        effective_on=body.effective_on,
        source_reference=_clean(body.source_reference),
        created_by=_actor(ctx),
    )
    equipment.operating_status = operating
    db.add(event)
    db.add(equipment)
    db.commit()
    db.refresh(event)
    return event


@router.get("/operations/meters", response_model=List[MeterOut])
def list_meters(
    facility_id: Optional[uuid.UUID] = None,
    equipment_id: Optional[uuid.UUID] = Query(default=None),
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialMeter]:
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialMeter).filter(IndustrialMeter.organization_id == ctx.organization_id)
    if facility_id is not None:
        facility_for_org(db, ctx.organization_id, facility_id)
        query = query.filter(IndustrialMeter.facility_id == facility_id)
    if equipment_id is not None:
        _equipment(db, ctx.organization_id, equipment_id)
        query = query.filter(IndustrialMeter.equipment_id == equipment_id)
    return query.all()


@router.post("/operations/meters", response_model=MeterOut, status_code=status.HTTP_201_CREATED)
def create_meter(
    body: MeterCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> IndustrialMeter:
    require_module_access(db, ctx, MODULE, action="edit")
    facility_for_org(db, ctx.organization_id, body.facility_id)
    transmitter = _choice(body.transmitter_state, METER_TRANSMITTERS, "transmitter state")
    if transmitter == "absent":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="An absent transmitter is recorded on the process stream and does not receive a meter identifier",
        )
    if body.equipment_id is not None:
        equipment = _equipment(db, ctx.organization_id, body.equipment_id)
        if equipment.facility_id != body.facility_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Meter facility does not match the equipment facility",
            )
    unit = body.unit.strip()
    if not unit:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Measurement unit is required")
    row = IndustrialMeter(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        equipment_id=body.equipment_id,
        source_key=body.source_key.strip(),
        name=body.name.strip(),
        medium=_choice(body.medium, MEDIA, "measurement medium"),
        measurement_type=_choice(body.measurement_type, MEASUREMENTS, "measurement type"),
        unit=unit,
        transmitter_state=transmitter,
        source_reference=_clean(body.source_reference),
        calibration_on=body.calibration_on,
        calibration_note=_clean(body.calibration_note),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/operations/streams", response_model=List[StreamOut])
def list_streams(
    facility_id: Optional[uuid.UUID] = None,
    equipment_id: Optional[uuid.UUID] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> List[IndustrialProcessStream]:
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialProcessStream).filter(IndustrialProcessStream.organization_id == ctx.organization_id)
    if facility_id is not None:
        facility_for_org(db, ctx.organization_id, facility_id)
        query = query.filter(IndustrialProcessStream.facility_id == facility_id)
    if equipment_id is not None:
        _equipment(db, ctx.organization_id, equipment_id)
        query = query.filter(IndustrialProcessStream.equipment_id == equipment_id)
    return query.all()


@router.post("/operations/streams", response_model=StreamOut, status_code=status.HTTP_201_CREATED)
def create_stream(
    body: StreamCreate,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> IndustrialProcessStream:
    require_module_access(db, ctx, MODULE, action="edit")
    facility_for_org(db, ctx.organization_id, body.facility_id)
    transmitter = _choice(body.transmitter_state, STREAM_TRANSMITTERS, "transmitter state")
    if body.equipment_id is not None:
        equipment = _equipment(db, ctx.organization_id, body.equipment_id)
        if equipment.facility_id != body.facility_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Stream facility does not match the equipment facility",
            )
    meter_id = body.meter_id
    if transmitter == "absent":
        if meter_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="An absent transmitter does not receive a meter identifier",
            )
    elif transmitter == "installed":
        if meter_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="An installed transmitter requires an existing meter",
            )
        meter = _meter(db, ctx.organization_id, meter_id)
        if meter.facility_id != body.facility_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Stream facility does not match the meter facility",
            )
        if body.equipment_id is not None and meter.equipment_id not in (None, body.equipment_id):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Stream equipment does not match the meter equipment",
            )
    elif meter_id is not None:
        _meter(db, ctx.organization_id, meter_id)
    row = IndustrialProcessStream(
        organization_id=ctx.organization_id,
        facility_id=body.facility_id,
        equipment_id=body.equipment_id,
        meter_id=None if transmitter == "absent" else meter_id,
        stream_role=body.stream_role.strip(),
        transmitter_state=transmitter,
        source_reference=_clean(body.source_reference),
        created_by=_actor(ctx),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _retained() -> None:
    raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, detail="Industrial register rows are retained")


@router.delete("/operations/equipment/{equipment_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_equipment_delete(
    equipment_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _equipment(db, ctx.organization_id, equipment_id)
    _retained()


@router.delete("/operations/meters/{meter_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_meter_delete(
    meter_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _meter(db, ctx.organization_id, meter_id)
    _retained()


@router.delete("/operations/streams/{stream_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_stream_delete(
    stream_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    row = (
        db.query(IndustrialProcessStream)
        .filter(
            IndustrialProcessStream.id == stream_id,
            IndustrialProcessStream.organization_id == ctx.organization_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stream not found")
    _retained()
