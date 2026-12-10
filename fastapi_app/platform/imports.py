"""Operational workbook import. Preview writes no accepted records."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy import text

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
from .import_models import (
    IndustrialImportBatch,
    IndustrialImportFile,
    IndustrialImportMapping,
    IndustrialImportRevision,
    IndustrialSourceValue,
)
from .industrial_models import IndustrialEquipment, IndustrialEquipmentStatus, IndustrialMeter
from .production_models import (
    IndustrialMaterial,
    IndustrialMaterialMovement,
    IndustrialOperationalNote,
    IndustrialProduct,
    IndustrialProductionRecord,
)
from .workbook_import import (
    MAX_FILE_BYTES,
    RECORD_FIELDS,
    RECORD_TYPES,
    WorkbookRejected,
    _as_date,
    _committable,
    _period_of,
    build_preview,
    headers_for_row,
    inspect_workbook,
    parse_mapping,
    worksheet_summary,
    _fuel_objects,
    _monthly_objects,
    _movement_dicts,
    _reading_objects,
)

router = APIRouter(tags=["industrial-operations"])
MODULE = "industrial_operations"
_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}

CATEGORIES = {"boiler", "gas_turbine", "generator", "reactor", "crystallizer", "other"}
STATUSES = {"operating", "standby", "offline", "retired", "unknown"}
MEDIA = {"gas", "steam", "electricity", "liquid", "concentration", "level", "flow", "temperature", "power", "other"}
MEASUREMENTS = {"interval_quantity", "cumulative_register", "concentration", "level", "flow", "temperature", "power", "status", "other"}
TRANSMITTERS = {"installed", "unknown"}
MATERIAL_CATEGORIES = {"feedstock", "chemical", "catalyst", "packaging", "other"}
MOVEMENT_TYPES = {
    "receipt", "consumption", "opening_stock", "closing_stock",
    "transfer_in", "transfer_out", "adjustment_increase", "adjustment_decrease",
}
FEED_CLASSES = {"fresh", "recycled", "unknown", "not_applicable"}
FUEL_FAMILIES = {"natural_gas", "diesel", "other"}
RECORD_CLASSES = {"consumption", "purchase", "stock_issued"}
ENERGY_BASES = {"hhv_gcv", "ncv", "unknown"}
ELECTRICITY_ROLES = {"purchased", "onsite_generated", "export"}
READING_BANDS = {"total", "on_peak", "off_peak"}
OPERATING_KINDS = {"steam_generation", "operating_hours"}
FUEL_STATES = {"reported", "explicit_zero", "missing", "unknown", "not_applicable", "token_unresolved"}
PRODUCTION_STATES = {"reported", "explicit_zero", "missing", "unknown", "not_applicable"}
QUANTITY_FIELDS = {"quantity", "volume", "mass", "calorific", "energy"}
UNIT_FOR = {
    "quantity": "unit",
    "volume": "volume_unit",
    "mass": "mass_unit",
    "calorific": "calorific_unit",
    "energy": "energy_unit",
}


class MappingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    record_type: str
    sheet_name: str = Field(min_length=1, max_length=120)
    header_row: int = Field(default=1, ge=1, le=2000)
    start_row: Optional[int] = Field(default=None, ge=1, le=2000)
    end_row: Optional[int] = Field(default=None, ge=1, le=2000)
    columns: dict[str, str] = Field(default_factory=dict)
    constants: dict[str, str] = Field(default_factory=dict)


class HeaderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_id: uuid.UUID
    sheet_name: str = Field(min_length=1, max_length=120)
    header_row: int = Field(default=1, ge=1, le=2000)


class PreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_id: uuid.UUID
    facility_id: uuid.UUID
    mapping: Optional[MappingIn] = None
    mappings: Optional[list[MappingIn]] = Field(default=None, max_length=24)


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=8, max_length=500)


def _process_lock(key: str) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _advisory(db: Session, key: str) -> None:
    bind = db.get_bind() if hasattr(db, "get_bind") else getattr(db, "bind", None)
    if bind is None or getattr(getattr(bind, "dialect", None), "name", "") != "postgresql":
        return
    lock_key = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def _rejected(exc: WorkbookRejected) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.detail)


def _file_row(db: Session, organization_id: uuid.UUID, file_id: uuid.UUID) -> IndustrialImportFile:
    row = (
        db.query(IndustrialImportFile)
        .filter(IndustrialImportFile.id == file_id, IndustrialImportFile.organization_id == organization_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workbook not found")
    return row


def _canonical(mapping: MappingIn) -> dict:
    return {
        "record_type": mapping.record_type,
        "sheet_name": mapping.sheet_name,
        "header_row": mapping.header_row,
        "start_row": mapping.start_row,
        "end_row": mapping.end_row,
        "columns": {key: value for key, value in sorted(mapping.columns.items())},
        "constants": {key: value for key, value in sorted(mapping.constants.items())},
    }


def _mapping_payload(mapping: MappingIn) -> dict:
    if mapping.record_type not in RECORD_TYPES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a record type")
    known = RECORD_FIELDS[mapping.record_type]
    unknown = [key for key in [*mapping.columns, *mapping.constants] if key not in known]
    if unknown or not mapping.columns:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a column mapping")
    if any(key in mapping.constants for key in mapping.columns):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="A field cannot use both a column and a fixed value")
    return {
        "record_type": mapping.record_type,
        "sheet_name": mapping.sheet_name,
        "header_row": mapping.header_row,
        "start_row": mapping.start_row,
        "end_row": mapping.end_row,
        "columns": mapping.columns,
        "constants": mapping.constants,
    }


def _requested_mappings(body: PreviewIn) -> list[MappingIn]:
    if body.mapping is not None and body.mappings:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Send one mapping or a list of mappings")
    selected = body.mappings if body.mappings else ([body.mapping] if body.mapping is not None else [])
    if not selected:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a mapping")
    names = [item.name.strip() for item in selected]
    if len(names) != len(set(names)):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Each mapping needs its own name")
    return selected


CHOICE_FIELDS = {
    "equipment": {"category": CATEGORIES, "operating_status": STATUSES},
    "meter": {"medium": MEDIA, "measurement_type": MEASUREMENTS, "transmitter_state": TRANSMITTERS},
    "material_movement": {
        "category": MATERIAL_CATEGORIES,
        "movement_type": MOVEMENT_TYPES,
        "feed_class": FEED_CLASSES,
    },
    "fuel": {"fuel_family": FUEL_FAMILIES, "record_class": RECORD_CLASSES, "energy_basis": ENERGY_BASES},
    "electricity": {"electricity_role": ELECTRICITY_ROLES, "reading_band": READING_BANDS},
    "meter_reading": {"reading_band": READING_BANDS},
    "operating": {"record_kind": OPERATING_KINDS},
}


def _text(fields: dict, key: str) -> Optional[str]:
    field = fields.get(key)
    if field is None or field.get("state") != "reported":
        return None
    value = field.get("original_text")
    return None if value is None else str(value).strip()


def _measure(fields: dict, name: str, unit_name: str, allowed: set[str]) -> tuple[str, Optional[Decimal], Optional[str]]:
    cell = fields.get(name)
    if cell is None:
        return "missing", None, None
    state = cell["state"]
    unit_cell = fields.get(unit_name)
    unit = unit_cell.get("original_text") if unit_cell and unit_cell.get("state") == "reported" else None
    if unit is not None and (len(unit.strip()) < 1 or len(unit.strip()) > 40):
        return "invalid", None, None
    if state in {"reported", "explicit_zero"}:
        if not unit or state not in allowed:
            return "invalid", None, None
        return state, Decimal(cell["quantity"]), unit.strip()
    if state not in allowed:
        return "invalid", None, None
    return state, None, unit.strip() if isinstance(unit, str) else None


def _row_allowed(record_type: str, fields: dict) -> bool:
    if not _committable(record_type, fields) or _period_of(fields) is None and record_type not in {"equipment", "meter"}:
        return False

    def one_of(key: str, choices: set[str]) -> bool:
        value = _text(fields, key)
        return value in choices

    if record_type == "equipment":
        return one_of("category", CATEGORIES) and one_of("operating_status", STATUSES) and _as_date(_text(fields, "effective_on")) is not None
    if record_type == "meter":
        return one_of("medium", MEDIA) and one_of("measurement_type", MEASUREMENTS) and one_of("transmitter_state", TRANSMITTERS)
    if record_type == "material_movement":
        return one_of("category", MATERIAL_CATEGORIES) and one_of("movement_type", MOVEMENT_TYPES) and one_of("feed_class", FEED_CLASSES)
    if record_type == "fuel":
        return one_of("fuel_family", FUEL_FAMILIES) and one_of("record_class", RECORD_CLASSES) and one_of("energy_basis", ENERGY_BASES)
    if record_type == "electricity":
        return one_of("electricity_role", ELECTRICITY_ROLES) and one_of("reading_band", READING_BANDS)
    if record_type == "meter_reading":
        return one_of("reading_band", READING_BANDS) and _as_date(_text(fields, "read_on")) is not None
    if record_type == "operating":
        return one_of("record_kind", OPERATING_KINDS)
    return record_type == "production"


def _ensure_product(db: Session, org: uuid.UUID, user_id, fields: dict) -> IndustrialProduct:
    code = _text(fields, "product_code") or ""
    row = (
        db.query(IndustrialProduct)
        .filter(IndustrialProduct.organization_id == org, IndustrialProduct.code == code)
        .first()
    )
    if row is not None:
        return row
    row = IndustrialProduct(
        organization_id=org,
        code=code,
        name=_text(fields, "product_name") or code,
        production_unit=_text(fields, "unit") or "",
        created_by=user_id,
    )
    db.add(row)
    db.flush()
    return row


def _ensure_material(db: Session, org: uuid.UUID, user_id, fields: dict) -> IndustrialMaterial:
    code = _text(fields, "material_code") or ""
    row = (
        db.query(IndustrialMaterial)
        .filter(IndustrialMaterial.organization_id == org, IndustrialMaterial.code == code)
        .first()
    )
    if row is not None:
        return row
    row = IndustrialMaterial(
        organization_id=org,
        code=code,
        name=_text(fields, "material_name") or code,
        category=_text(fields, "category") or "",
        measurement_unit=_text(fields, "unit") or "",
        created_by=user_id,
    )
    db.add(row)
    db.flush()
    return row


def _meter_for_key(db: Session, org: uuid.UUID, facility_id: uuid.UUID, source_key: str) -> Optional[IndustrialMeter]:
    return (
        db.query(IndustrialMeter)
        .filter(
            IndustrialMeter.organization_id == org,
            IndustrialMeter.facility_id == facility_id,
            IndustrialMeter.source_key == source_key,
        )
        .first()
    )


def _create_operational(db: Session, org: uuid.UUID, facility_id: uuid.UUID, user_id, row: dict):
    fields = row["fields"]
    record_type = row["record_type"]
    if not _row_allowed(record_type, fields):
        return None
    period = _period_of(fields)
    reference = f"{row['sheet_name']}!{row['row_number']}"
    if record_type == "equipment":
        code = _text(fields, "code") or ""
        existing = (
            db.query(IndustrialEquipment)
            .filter(
                IndustrialEquipment.organization_id == org,
                IndustrialEquipment.facility_id == facility_id,
                IndustrialEquipment.code == code,
            )
            .first()
        )
        if existing is not None:
            return existing
        equipment = IndustrialEquipment(
            organization_id=org,
            facility_id=facility_id,
            code=code,
            name=_text(fields, "name") or "",
            category=_text(fields, "category") or "",
            equipment_type=_text(fields, "equipment_type") or "",
            operating_status=_text(fields, "operating_status") or "",
            source_reference=reference,
            created_by=user_id,
        )
        db.add(equipment)
        db.flush()
        db.add(IndustrialEquipmentStatus(
            organization_id=org,
            equipment_id=equipment.id,
            operating_status=equipment.operating_status,
            effective_on=_as_date(_text(fields, "effective_on")),
            source_reference=reference,
            created_by=user_id,
        ))
        return equipment
    if record_type == "meter":
        source_key = _text(fields, "source_key") or ""
        existing = _meter_for_key(db, org, facility_id, source_key)
        if existing is not None:
            return existing
        meter = IndustrialMeter(
            organization_id=org,
            facility_id=facility_id,
            source_key=source_key,
            name=_text(fields, "name") or "",
            medium=_text(fields, "medium") or "",
            measurement_type=_text(fields, "measurement_type") or "",
            unit=_text(fields, "unit") or "",
            transmitter_state=_text(fields, "transmitter_state") or "",
            source_reference=reference,
            created_by=user_id,
        )
        db.add(meter)
        return meter
    if period is None:
        return None
    start, end = period
    if record_type == "production":
        state, quantity, unit = _measure(fields, "quantity", "unit", PRODUCTION_STATES)
        if state == "invalid":
            return None
        product = _ensure_product(db, org, user_id, fields)
        record = IndustrialProductionRecord(
            organization_id=org,
            facility_id=facility_id,
            product_id=product.id,
            period_start=start,
            period_end=end,
            quantity_state=state,
            quantity=quantity,
            unit=unit,
            source_reference=reference,
            quality_status="as_reported",
            selected=False,
            created_by=user_id,
        )
        db.add(record)
        return record
    if record_type == "material_movement":
        state, quantity, unit = _measure(fields, "quantity", "unit", PRODUCTION_STATES)
        if state == "invalid":
            return None
        material = _ensure_material(db, org, user_id, fields)
        record = IndustrialMaterialMovement(
            organization_id=org,
            facility_id=facility_id,
            material_id=material.id,
            period_start=start,
            period_end=end,
            movement_type=_text(fields, "movement_type") or "",
            feed_class=_text(fields, "feed_class") or "",
            quantity_state=state,
            quantity=quantity,
            unit=unit,
            quantity_origin="reported",
            inventory_boundary=_text(fields, "inventory_boundary") or "",
            source_reference=reference,
            quality_status="as_reported",
            created_by=user_id,
        )
        db.add(record)
        return record
    if record_type == "fuel":
        measures = {
            name: _measure(fields, name, unit_name, FUEL_STATES)
            for name, unit_name in (
                ("volume", "volume_unit"),
                ("mass", "mass_unit"),
                ("calorific", "calorific_unit"),
                ("energy", "energy_unit"),
            )
        }
        if any(item[0] == "invalid" for item in measures.values()):
            return None
        record = IndustrialFuelRecord(
            organization_id=org,
            facility_id=facility_id,
            period_start=start,
            period_end=end,
            source_series=_text(fields, "source_series") or "",
            fuel_code=_text(fields, "fuel_code") or "",
            fuel_name=_text(fields, "fuel_name") or "",
            fuel_family=_text(fields, "fuel_family") or "",
            record_class=_text(fields, "record_class") or "",
            energy_basis=_text(fields, "energy_basis") or "",
            volume_state=measures["volume"][0],
            volume_quantity=measures["volume"][1],
            volume_unit=measures["volume"][2],
            mass_state=measures["mass"][0],
            mass_quantity=measures["mass"][1],
            mass_unit=measures["mass"][2],
            calorific_state=measures["calorific"][0],
            calorific_quantity=measures["calorific"][1],
            calorific_unit=measures["calorific"][2],
            energy_state=measures["energy"][0],
            energy_quantity=measures["energy"][1],
            energy_unit=measures["energy"][2],
            source_reference=reference,
            quality_status="as_reported",
            created_by=user_id,
        )
        db.add(record)
        return record
    if record_type == "electricity":
        state, quantity, unit = _measure(fields, "quantity", "unit", FUEL_STATES)
        if state == "invalid":
            return None
        record = IndustrialElectricityRecord(
            organization_id=org,
            facility_id=facility_id,
            period_start=start,
            period_end=end,
            source_series=_text(fields, "source_series") or "",
            electricity_role=_text(fields, "electricity_role") or "",
            reading_band=_text(fields, "reading_band") or "",
            supplier=_text(fields, "supplier"),
            generation_source=_text(fields, "generation_source"),
            quantity_state=state,
            quantity=quantity,
            unit=unit,
            source_reference=reference,
            quality_status="as_reported",
            created_by=user_id,
        )
        db.add(record)
        return record
    if record_type == "meter_reading":
        state, quantity, unit = _measure(fields, "quantity", "unit", FUEL_STATES)
        meter = _meter_for_key(db, org, facility_id, _text(fields, "meter_source_key") or "")
        read_on = _as_date(_text(fields, "read_on"))
        if state == "invalid" or meter is None or read_on is None:
            return None
        record = IndustrialMeterReading(
            organization_id=org,
            facility_id=facility_id,
            meter_id=meter.id,
            period_start=start,
            period_end=end,
            read_on=read_on,
            source_series=_text(fields, "source_series") or "",
            reading_band=_text(fields, "reading_band") or "",
            quantity_state=state,
            quantity=quantity,
            unit=unit,
            source_reference=reference,
            quality_status="as_reported",
            created_by=user_id,
        )
        db.add(record)
        return record
    state, quantity, unit = _measure(fields, "quantity", "unit", FUEL_STATES)
    if state == "invalid":
        return None
    record = IndustrialOperatingRecord(
        organization_id=org,
        facility_id=facility_id,
        period_start=start,
        period_end=end,
        source_series=_text(fields, "source_series") or "",
        record_kind=_text(fields, "record_kind") or "",
        quantity_state=state,
        quantity=quantity,
        unit=unit,
        source_reference=reference,
        quality_status="as_reported",
        created_by=user_id,
    )
    db.add(record)
    return record


def _same_cell(existing: IndustrialSourceValue, cell: dict, unit: Optional[str]) -> bool:
    quantity = None if cell.get("quantity") is None else Decimal(cell["quantity"])
    existing_quantity = None if existing.parsed_quantity is None else Decimal(str(existing.parsed_quantity))
    return (
        existing.original_text == cell.get("original_text")
        and existing.formula_text == cell.get("formula_text")
        and existing.parsed_state == cell.get("state")
        and existing_quantity == quantity
        and existing.parsed_unit == unit
    )


def _source_unit(fields: dict, field: str, cell: dict) -> Optional[str]:
    if field in UNIT_FOR.values() and cell.get("state") == "reported":
        text_value = cell.get("original_text")
        return None if text_value is None else str(text_value).strip()
    sibling = UNIT_FOR.get(field)
    if sibling is None:
        return None
    return _text(fields, sibling)


def _find_source(db: Session, org, facility_id, mapping_name, record_type, sheet_name, cell_ref, field_key):
    return (
        db.query(IndustrialSourceValue)
        .filter(
            IndustrialSourceValue.organization_id == org,
            IndustrialSourceValue.facility_id == facility_id,
            IndustrialSourceValue.mapping_name == mapping_name,
            IndustrialSourceValue.record_type == record_type,
            IndustrialSourceValue.sheet_name == sheet_name,
            IndustrialSourceValue.cell_ref == cell_ref,
            IndustrialSourceValue.field_key == field_key,
        )
        .first()
    )


def _pending(db: Session, org, source_id):
    return (
        db.query(IndustrialImportRevision)
        .filter(
            IndustrialImportRevision.organization_id == org,
            IndustrialImportRevision.source_value_id == source_id,
            IndustrialImportRevision.status == "pending",
        )
        .first()
    )


def _save_mapping(db: Session, org, user_id, mapping: MappingIn) -> IndustrialImportMapping:
    definition = _canonical(mapping)
    rows = (
        db.query(IndustrialImportMapping)
        .filter(IndustrialImportMapping.organization_id == org, IndustrialImportMapping.name == mapping.name.strip())
        .all()
    )
    for row in rows:
        stored = row.definition if isinstance(row.definition, dict) else json.loads(row.definition)
        if stored == definition and row.record_type == mapping.record_type:
            return row
    version = 1 if not rows else max(int(row.version) for row in rows) + 1
    row = IndustrialImportMapping(
        organization_id=org,
        name=mapping.name.strip(),
        version=version,
        record_type=mapping.record_type,
        definition=definition,
        created_by=user_id,
    )
    db.add(row)
    db.flush()
    return row


IDENTITY_FIELDS = {
    "equipment": ("code",),
    "meter": ("source_key",),
    "production": ("product_code", "period"),
    "material_movement": ("material_code", "period", "movement_type", "feed_class", "inventory_boundary"),
    "fuel": ("source_series", "fuel_code", "period"),
    "electricity": ("source_series", "electricity_role", "reading_band", "period"),
    "meter_reading": ("meter_source_key", "source_series", "reading_band", "read_on"),
    "operating": ("source_series", "record_kind", "period"),
}


def _base_key(record_type: str, fields: dict) -> Optional[str]:
    parts = []
    incomplete = False
    for field in IDENTITY_FIELDS.get(record_type, ()):
        cell = fields.get(field) or {}
        text = str(cell.get("original_text") or "").strip()
        state = cell.get("state")
        if not text or state in {"missing", "invalid", "formula_uncached"}:
            return None
        if state == "token_unresolved":
            incomplete = True
        parts.append(text.casefold())
    if not parts:
        return None
    key = "|".join(parts)
    return f"incomplete:{key}" if incomplete else key


def _value_signature(fields: dict) -> tuple:
    return tuple(sorted(
        (
            field,
            (cell or {}).get("original_text"),
            (cell or {}).get("state"),
            (cell or {}).get("quantity"),
        )
        for field, cell in fields.items()
    ))


def _source_groups(sources: list[IndustrialSourceValue], record_type: str) -> list[dict]:
    buckets: dict[str, list[IndustrialSourceValue]] = {}
    for source in sources:
        buckets.setdefault(source.row_key, []).append(source)
    groups = []
    for key, items in buckets.items():
        fields = _fields_from_sources(items)
        groups.append({
            "row_key": key,
            "sources": {item.field_key: item for item in items},
            "fields": fields,
            "base": _base_key(record_type, fields),
            "record_id": next((item.record_id for item in items if item.record_id is not None), None),
        })
    return groups


def _plan_rows(record_type: str, rows: list[dict], groups: list[dict], other_bases: set[str], revised: bool) -> list[dict]:
    incoming_by_base: dict[str, list[dict]] = {}
    ordered = []
    for row in rows:
        base = _base_key(record_type, row["fields"])
        row["base_key"] = base
        ordered.append(row)
        if base is not None:
            incoming_by_base.setdefault(base, []).append(row)
    decisions = {}
    for base, incoming in incoming_by_base.items():
        linked = [group for group in groups if group["base"] == base and group["record_id"] is not None]
        unlinked = [group for group in groups if group["base"] == base and group["record_id"] is None]
        if len(incoming) == 1 and len(linked) == 1:
            decisions[id(incoming[0])] = {"action": "match", "group": linked[0], "row_key": linked[0]["row_key"]}
            continue
        if len(incoming) == 1 and not linked and len(unlinked) == 1:
            decisions[id(incoming[0])] = {"action": "match", "group": unlinked[0], "row_key": unlinked[0]["row_key"]}
            continue
        if not linked and not unlinked and not revised and base not in other_bases:
            for index, row in enumerate(incoming, start=1):
                row_key = base if len(incoming) == 1 else f"{base}#{index}"
                decisions[id(row)] = {"action": "create", "group": None, "row_key": row_key}
            continue
        if len(linked) > 1 and len(linked) == len(incoming):
            available = list(linked)
            paired = []
            unmatched = []
            for row in incoming:
                signature = _value_signature(row["fields"])
                matches = [group for group in available if _value_signature(group["fields"]) == signature]
                if len(matches) == 1:
                    available.remove(matches[0])
                    paired.append((row, matches[0]))
                else:
                    unmatched.append(row)
            for row, group in paired:
                decisions[id(row)] = {"action": "match", "group": group, "row_key": group["row_key"]}
            for row in unmatched:
                decisions[id(row)] = {"action": "ambiguous", "group": None, "row_key": f"review:{uuid.uuid4()}"}
            continue
        for row in incoming:
            decisions[id(row)] = {"action": "ambiguous", "group": None, "row_key": f"review:{uuid.uuid4()}"}
    planned = []
    for row in ordered:
        decision = decisions.get(id(row))
        if decision is None:
            decision = {"action": "ambiguous", "group": None, "row_key": f"review:{uuid.uuid4()}"}
        planned.append({**decision, "row": row})
    return planned


def _mapping_revised(saved: IndustrialImportMapping, sources: list[IndustrialSourceValue]) -> bool:
    if not sources:
        return False
    return int(saved.version) > max(int(source.mapping_version) for source in sources)


def _identity_issues(record_type: str, planned: list[dict]) -> list[dict]:
    issues = []
    for item in planned:
        if item["action"] != "ambiguous":
            continue
        fields = item["row"]["fields"]
        cell = next((fields[name]["cell_ref"] for name in IDENTITY_FIELDS.get(record_type, ()) if name in fields), None)
        issues.append({
            "kind": "ambiguous_identity",
            "cell": cell,
            "message": "This row is not matched to an accepted record. It needs review before any accepted quantity changes.",
        })
    return issues


def _new_source(ctx, facility_id, mapping_name, mapping_version, row, field, cell, unit, file_id, row_key, record_id):
    quantity = cell.get("quantity")
    return IndustrialSourceValue(
        organization_id=ctx.organization_id,
        facility_id=facility_id,
        mapping_name=mapping_name,
        mapping_version=mapping_version,
        record_type=row["record_type"],
        sheet_name=row["sheet_name"],
        cell_ref=cell["cell_ref"],
        row_key=row_key,
        row_number=row["row_number"],
        field_key=field,
        original_text=cell.get("original_text"),
        formula_text=cell.get("formula_text"),
        cached_text=cell.get("cached_text"),
        parsed_state=cell.get("state"),
        parsed_quantity=None if quantity is None else Decimal(quantity),
        parsed_unit=unit,
        file_id=file_id,
        record_kind=row["record_type"] if record_id is not None else None,
        record_id=record_id,
        created_by=ctx.user.id,
    )


def _open_revision(ctx, source, cell, unit, file_id, effect: str) -> IndustrialImportRevision:
    previous_quantity = None if effect == "unlinked" or source is None else source.parsed_quantity
    return IndustrialImportRevision(
        organization_id=ctx.organization_id,
        source_value_id=source.id,
        file_id=file_id,
        previous_text=None if effect == "unlinked" else source.original_text,
        proposed_text=cell.get("original_text"),
        previous_state="missing" if effect == "unlinked" else source.parsed_state,
        proposed_state=cell.get("state"),
        previous_quantity=previous_quantity,
        proposed_quantity=None if cell.get("quantity") is None else Decimal(cell["quantity"]),
        previous_unit=None if effect == "unlinked" else source.parsed_unit,
        proposed_unit=unit,
        effect=effect,
        status="pending",
        created_by=ctx.user.id,
    )


def persist_import(db: Session, ctx: OrgContext, stored: IndustrialImportFile, facility_id: uuid.UUID, mapping: MappingIn) -> dict:
    parsed = parse_mapping(bytes(stored.content), _mapping_payload(mapping))
    saved_mapping = _save_mapping(db, ctx.organization_id, ctx.user.id, mapping)
    mapping_name = mapping.name.strip()
    stored_sources = (
        db.query(IndustrialSourceValue)
        .filter(
            IndustrialSourceValue.organization_id == ctx.organization_id,
            IndustrialSourceValue.facility_id == facility_id,
            IndustrialSourceValue.record_type == mapping.record_type,
            IndustrialSourceValue.sheet_name == mapping.sheet_name,
        )
        .all()
    )
    mine = [source for source in stored_sources if source.mapping_name == mapping_name]
    other_bases = {
        group["base"]
        for group in _source_groups(
            [source for source in stored_sources if source.mapping_name != mapping_name],
            mapping.record_type,
        )
        if group["base"] is not None and group["record_id"] is not None
    }
    planned = _plan_rows(
        mapping.record_type,
        parsed["rows"],
        _source_groups(mine, mapping.record_type),
        other_bases,
        _mapping_revised(saved_mapping, mine),
    )
    created = 0
    skipped = 0
    revisions = 0
    created_ids = set()
    for item in planned:
        row = item["row"]
        record_id = None
        if item["action"] == "create" and _row_allowed(row["record_type"], row["fields"]):
            record = _create_operational(db, ctx.organization_id, facility_id, ctx.user.id, row)
            if record is not None:
                pending = getattr(db, "_pending", None)
                new_rows = getattr(db, "new", None)
                is_new = (pending is not None and record in pending) or (new_rows is not None and record in new_rows)
                db.flush()
                if is_new and record.id not in created_ids:
                    created_ids.add(record.id)
                    created += 1
                record_id = record.id
        if item["action"] == "match":
            record_id = item["group"]["record_id"]
        review_source = None
        for field, cell in row["fields"].items():
            unit = _source_unit(row["fields"], field, cell)
            existing = None if item["group"] is None else item["group"]["sources"].get(field)
            if existing is not None:
                if _same_cell(existing, cell, unit) or _pending(db, ctx.organization_id, existing.id) is not None:
                    skipped += 1
                    continue
                db.add(_open_revision(ctx, existing, cell, unit, stored.id, "replace"))
                revisions += 1
                continue
            source = _new_source(
                ctx, facility_id, mapping_name, saved_mapping.version, row, field, cell, unit,
                stored.id, item["row_key"], record_id,
            )
            db.add(source)
            if item["action"] == "ambiguous" and (review_source is None or field in {"quantity", "volume", "mass", "energy"}):
                if review_source is None or field in {"quantity", "volume", "mass", "energy"} and review_source.field_key not in {"quantity", "volume", "mass", "energy"}:
                    review_source = source
        if item["action"] == "ambiguous" and review_source is not None:
            db.flush()
            cell = row["fields"][review_source.field_key]
            db.add(_open_revision(
                ctx, review_source, cell, _source_unit(row["fields"], review_source.field_key, cell), stored.id, "unlinked",
            ))
            revisions += 1
    batch = IndustrialImportBatch(
        organization_id=ctx.organization_id,
        facility_id=facility_id,
        file_id=stored.id,
        mapping_id=saved_mapping.id,
        status="committed",
        created_count=created,
        skipped_count=skipped,
        revision_count=revisions,
        created_by=ctx.user.id,
    )
    db.add(batch)
    db.flush()
    return {
        "batch_id": batch.id,
        "file_id": stored.id,
        "mapping_id": saved_mapping.id,
        "mapping_version": saved_mapping.version,
        "created_count": created,
        "skipped_count": skipped,
        "revision_count": revisions,
    }


def _existing_context(db: Session, org, facility_id: uuid.UUID) -> dict:
    meters = {
        row.id: row
        for row in db.query(IndustrialMeter).filter(
            IndustrialMeter.organization_id == org,
            IndustrialMeter.facility_id == facility_id,
        ).all()
    }
    readings = []
    for row in db.query(IndustrialMeterReading).filter(
        IndustrialMeterReading.organization_id == org,
        IndustrialMeterReading.facility_id == facility_id,
    ).all():
        meter = meters.get(row.meter_id)
        readings.append(type("Reading", (), {
            "id": row.id,
            "facility_id": facility_id,
            "meter_id": meter.source_key if meter is not None else row.meter_id,
            "source_series": row.source_series,
            "reading_band": row.reading_band,
            "quantity_state": row.quantity_state,
            "quantity": row.quantity,
            "unit": row.unit,
            "read_on": row.read_on,
        })())
    monthly = []
    for row in db.query(IndustrialElectricityRecord).filter(
        IndustrialElectricityRecord.organization_id == org,
        IndustrialElectricityRecord.facility_id == facility_id,
    ).all():
        monthly.append(type("Monthly", (), {
            "facility_id": facility_id,
            "meter_id": row.source_series,
            "source_series": row.source_series,
            "reading_band": row.reading_band,
            "electricity_role": row.electricity_role,
            "quantity_state": row.quantity_state,
            "quantity": row.quantity,
            "unit": row.unit,
            "period_end": row.period_end,
        })())
    fuel = db.query(IndustrialFuelRecord).filter(
        IndustrialFuelRecord.organization_id == org,
        IndustrialFuelRecord.facility_id == facility_id,
    ).all()
    movements = []
    for row in db.query(IndustrialMaterialMovement).filter(
        IndustrialMaterialMovement.organization_id == org,
        IndustrialMaterialMovement.facility_id == facility_id,
    ).all():
        movements.append({
            "facility_id": str(facility_id),
            "material_id": str(row.material_id),
            "period_start": row.period_start.isoformat(),
            "period_end": row.period_end.isoformat(),
            "inventory_boundary": row.inventory_boundary,
            "unit": row.unit or "",
            "movement_type": row.movement_type,
            "feed_class": row.feed_class,
            "quantity_state": row.quantity_state,
            "quantity": None if row.quantity is None else format(Decimal(str(row.quantity)), "f"),
            "quantity_origin": row.quantity_origin,
        })
    return {"fuel": fuel, "readings": readings, "monthly": monthly, "movements": movements}


def _choice_issues(record_type: str, rows: list[dict]) -> list[dict]:
    issues = []
    for row in rows:
        for field, choices in CHOICE_FIELDS.get(record_type, {}).items():
            cell = row["fields"].get(field)
            if cell is None or cell.get("state") != "reported":
                continue
            if str(cell.get("original_text") or "").strip() not in choices:
                issues.append({
                    "kind": "invalid",
                    "cell": cell.get("cell_ref"),
                    "message": "This value is not an accepted choice.",
                })
    return issues


def _public_preview(preview: dict) -> dict:
    rows = []
    for row in preview["rows"]:
        rows.append({
            "record_type": row["record_type"],
            "sheet_name": row["sheet_name"],
            "row_number": row["row_number"],
            "committable": row["committable"] and _row_allowed(row["record_type"], row["fields"]),
            "period_start": row["period_start"],
            "period_end": row["period_end"],
            "fields": row["fields"],
        })
    choice = _choice_issues(rows[0]["record_type"] if rows else "", rows)
    issues = [*preview["issues"], *choice]
    return {
        **preview,
        "rows": rows,
        "issues": issues,
        "requires_review": int(preview["requires_review"]) + len(choice),
        "accepted_writes": 0,
    }


def _apply_accepted_quantity(record, field_key: str, source: IndustrialSourceValue) -> None:
    quantity = None if source.parsed_quantity is None else Decimal(str(source.parsed_quantity))
    if field_key == "quantity":
        record.quantity_state = source.parsed_state
        record.quantity = quantity
        record.unit = source.parsed_unit
        return
    prefix = {"volume": "volume", "mass": "mass", "calorific": "calorific", "energy": "energy"}.get(field_key)
    if prefix is None:
        return
    setattr(record, f"{prefix}_state", source.parsed_state)
    setattr(record, f"{prefix}_quantity", quantity)
    setattr(record, f"{prefix}_unit", source.parsed_unit)


def _record_for_source(db: Session, source: IndustrialSourceValue):
    models = {
        "equipment": IndustrialEquipment,
        "meter": IndustrialMeter,
        "production": IndustrialProductionRecord,
        "material_movement": IndustrialMaterialMovement,
        "fuel": IndustrialFuelRecord,
        "electricity": IndustrialElectricityRecord,
        "meter_reading": IndustrialMeterReading,
        "operating": IndustrialOperatingRecord,
    }
    model = models.get(source.record_kind or source.record_type)
    if model is None or source.record_id is None:
        return None
    return (
        db.query(model)
        .filter(model.id == source.record_id, model.organization_id == source.organization_id)
        .first()
    )


def _note(db: Session, org, user_id, kind: str, subject_id, reason: str) -> None:
    if kind not in {"production", "material_movement", "fuel", "electricity", "meter_reading", "operating"}:
        return
    db.add(IndustrialOperationalNote(
        organization_id=org,
        subject_kind=kind,
        subject_id=subject_id,
        remark=reason,
        created_by=user_id,
    ))


@router.get("/operations/imports/fields")
def list_import_fields(
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="view")
    return {"record_types": {key: list(value) for key, value in RECORD_FIELDS.items()}}


@router.post("/operations/imports/files")
def upload_workbook(
    file: UploadFile = File(...),
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="edit")
    content = file.file.read(MAX_FILE_BYTES + 1)
    try:
        filename = inspect_workbook(file.filename or "", content)
        sheets = worksheet_summary(content)
    except WorkbookRejected as exc:
        raise _rejected(exc) from exc
    digest = hashlib.sha256(content).hexdigest()
    existing = (
        db.query(IndustrialImportFile)
        .filter(IndustrialImportFile.organization_id == ctx.organization_id, IndustrialImportFile.content_sha256 == digest)
        .first()
    )
    if existing is None:
        existing = IndustrialImportFile(
            organization_id=ctx.organization_id,
            content_sha256=digest,
            original_filename=filename,
            byte_size=len(content),
            content=content,
            created_by=ctx.user.id,
        )
        db.add(existing)
        db.commit()
    return {
        "file_id": existing.id,
        "original_filename": existing.original_filename,
        "content_sha256": existing.content_sha256,
        "byte_size": existing.byte_size,
        "worksheets": sheets,
    }


def _created_bases(record_type: str, planned: list[dict]) -> set[str]:
    bases = set()
    for item in planned:
        base = item["row"].get("base_key")
        if item["action"] == "create" and base and _row_allowed(record_type, item["row"]["fields"]):
            bases.add(base)
    return bases


def _with_identity(db: Session, ctx: OrgContext, facility_id: uuid.UUID, mapping: MappingIn, public: dict, extra_bases: set[str]) -> set[str]:
    stored_sources = (
        db.query(IndustrialSourceValue)
        .filter(
            IndustrialSourceValue.organization_id == ctx.organization_id,
            IndustrialSourceValue.facility_id == facility_id,
            IndustrialSourceValue.record_type == mapping.record_type,
            IndustrialSourceValue.sheet_name == mapping.sheet_name,
        )
        .all()
    )
    mapping_name = mapping.name.strip()
    mine = [source for source in stored_sources if source.mapping_name == mapping_name]
    saved_rows = (
        db.query(IndustrialImportMapping)
        .filter(
            IndustrialImportMapping.organization_id == ctx.organization_id,
            IndustrialImportMapping.name == mapping_name,
        )
        .all()
    )
    definition = _canonical(mapping)
    current = next((
        row for row in saved_rows
        if row.record_type == mapping.record_type and (
            row.definition if isinstance(row.definition, dict) else json.loads(row.definition)
        ) == definition
    ), None)
    revised = current is None and bool(mine)
    other_bases = {
        group["base"]
        for group in _source_groups(
            [source for source in stored_sources if source.mapping_name != mapping_name],
            mapping.record_type,
        )
        if group["base"] is not None and group["record_id"] is not None
    }
    other_bases.update(extra_bases)
    planned = _plan_rows(
        mapping.record_type,
        public["rows"],
        _source_groups(mine, mapping.record_type),
        other_bases,
        revised,
    )
    identity = _identity_issues(mapping.record_type, planned)
    public["mapping_name"] = mapping_name
    public["issues"] = [*public["issues"], *identity]
    public["requires_review"] = int(public["requires_review"]) + len(identity)
    return _created_bases(mapping.record_type, planned)


@router.post("/operations/imports/headers")
def import_headers(
    body: HeaderIn,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="edit")
    stored = _file_row(db, ctx.organization_id, body.file_id)
    try:
        return headers_for_row(bytes(stored.content), body.sheet_name, body.header_row)
    except WorkbookRejected as exc:
        raise _rejected(exc) from exc


@router.post("/operations/imports/preview")
def preview_workbook(
    body: PreviewIn,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="edit")
    facility_for_org(db, ctx.organization_id, body.facility_id)
    selected = _requested_mappings(body)
    stored = _file_row(db, ctx.organization_id, body.file_id)
    existing = _existing_context(db, ctx.organization_id, body.facility_id)
    previews = []
    claimed: dict[tuple[str, str], set[str]] = {}
    try:
        for mapping in selected:
            preview = build_preview(bytes(stored.content), _mapping_payload(mapping), str(body.facility_id), existing)
            facility_key = str(body.facility_id)
            existing = {
                "fuel": [*existing["fuel"], *_fuel_objects(preview["rows"], facility_key)],
                "readings": [*existing["readings"], *_reading_objects(preview["rows"], facility_key)],
                "monthly": [*existing["monthly"], *_monthly_objects(preview["rows"], facility_key)],
                "movements": [*existing["movements"], *_movement_dicts(preview["rows"], facility_key)],
            }
            public = _public_preview(preview)
            scope = (mapping.record_type, mapping.sheet_name)
            created = _with_identity(db, ctx, body.facility_id, mapping, public, claimed.get(scope, set()))
            claimed.setdefault(scope, set()).update(created)
            previews.append(public)
    except WorkbookRejected as exc:
        raise _rejected(exc) from exc
    if body.mapping is not None and not body.mappings:
        return previews[0]
    return {
        "accepted_writes": 0,
        "requires_review": sum(int(item["requires_review"]) for item in previews),
        "mappings": previews,
    }


@router.post("/operations/imports/commit")
def commit_workbook(
    body: PreviewIn,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="edit")
    facility_for_org(db, ctx.organization_id, body.facility_id)
    selected = _requested_mappings(body)
    stored = _file_row(db, ctx.organization_id, body.file_id)
    names = ",".join(sorted(item.name.strip() for item in selected))
    lock_key = f"{ctx.organization_id}:{body.facility_id}:{names}"
    try:
        with _process_lock(lock_key):
            _advisory(db, lock_key)
            results = [persist_import(db, ctx, stored, body.facility_id, mapping) for mapping in selected]
            db.commit()
    except WorkbookRejected as exc:
        db.rollback()
        raise _rejected(exc) from exc
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This import matches a record saved at the same time") from exc
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="The import could not be saved") from exc
    if body.mapping is not None and not body.mappings:
        return results[0]
    return {
        "created_count": sum(int(item["created_count"]) for item in results),
        "skipped_count": sum(int(item["skipped_count"]) for item in results),
        "revision_count": sum(int(item["revision_count"]) for item in results),
        "results": results,
    }


@router.get("/operations/imports")
def list_imports(
    facility_id: Optional[uuid.UUID] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialImportBatch).filter(IndustrialImportBatch.organization_id == ctx.organization_id)
    if facility_id is not None:
        facility_for_org(db, ctx.organization_id, facility_id)
        query = query.filter(IndustrialImportBatch.facility_id == facility_id)
    rows = query.all()
    return [
        {
            "id": row.id,
            "facility_id": row.facility_id,
            "file_id": row.file_id,
            "mapping_id": row.mapping_id,
            "status": row.status,
            "created_count": row.created_count,
            "skipped_count": row.skipped_count,
            "revision_count": row.revision_count,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.get("/operations/imports/revisions")
def list_revisions(
    status_filter: Optional[str] = None,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="view")
    query = db.query(IndustrialImportRevision).filter(IndustrialImportRevision.organization_id == ctx.organization_id)
    if status_filter is not None:
        query = query.filter(IndustrialImportRevision.status == status_filter)
    return [_revision_out(row) for row in query.all()]


def _revision_out(row: IndustrialImportRevision) -> dict:
    return {
        "id": row.id,
        "source_value_id": row.source_value_id,
        "file_id": row.file_id,
        "previous_text": row.previous_text,
        "proposed_text": row.proposed_text,
        "previous_state": row.previous_state,
        "proposed_state": row.proposed_state,
        "previous_quantity": None if row.previous_quantity is None else format(Decimal(str(row.previous_quantity)), "f"),
        "proposed_quantity": None if row.proposed_quantity is None else format(Decimal(str(row.proposed_quantity)), "f"),
        "previous_unit": row.previous_unit,
        "proposed_unit": row.proposed_unit,
        "effect": row.effect or "replace",
        "status": row.status,
        "reason": row.reason,
        "reviewer_id": row.reviewer_id,
        "reviewed_at": row.reviewed_at,
        "created_at": row.created_at,
    }


def _fields_from_sources(sources: list[IndustrialSourceValue]) -> dict:
    fields = {}
    for source in sources:
        fields[source.field_key] = {
            "cell_ref": source.cell_ref,
            "origin": "constant" if str(source.cell_ref).startswith("constant:") else "cell",
            "original_text": source.original_text,
            "formula_text": source.formula_text,
            "cached_text": source.cached_text,
            "state": source.parsed_state,
            "quantity": None if source.parsed_quantity is None else format(Decimal(str(source.parsed_quantity)), "f"),
            "unit": source.parsed_unit,
        }
    return fields


@router.post("/operations/imports/revisions/{revision_id}/accept")
def accept_revision(
    revision_id: uuid.UUID,
    body: ReviewIn,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="edit")
    revision = _review_target(db, ctx, revision_id)
    source = (
        db.query(IndustrialSourceValue)
        .filter(
            IndustrialSourceValue.id == revision.source_value_id,
            IndustrialSourceValue.organization_id == ctx.organization_id,
        )
        .first()
    )
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source value not found")
    effect = revision.effect or "replace"
    record = None if effect == "unlinked" else _record_for_source(db, source)
    if effect != "unlinked" and source.record_id is not None and (
        record is None or record.facility_id != source.facility_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The imported source is not linked to an operational record for this facility",
        )
    if record is not None and source.field_key in QUANTITY_FIELDS:
        allowed = FUEL_STATES if source.record_type in {"fuel", "electricity", "meter_reading", "operating"} else PRODUCTION_STATES
        if revision.proposed_state not in allowed:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The reviewed value cannot replace the accepted record")
    source.original_text = revision.proposed_text
    source.parsed_state = revision.proposed_state
    source.parsed_quantity = revision.proposed_quantity
    source.parsed_unit = revision.proposed_unit
    source.file_id = revision.file_id
    if record is not None and source.field_key in QUANTITY_FIELDS:
        _apply_accepted_quantity(record, source.field_key, source)
        _note(db, ctx.organization_id, ctx.user.id, source.record_type, record.id, body.reason.strip())
    elif record is None:
        siblings = db.query(IndustrialSourceValue).filter(
            IndustrialSourceValue.organization_id == ctx.organization_id,
            IndustrialSourceValue.facility_id == source.facility_id,
            IndustrialSourceValue.mapping_name == source.mapping_name,
            IndustrialSourceValue.record_type == source.record_type,
            IndustrialSourceValue.sheet_name == source.sheet_name,
            IndustrialSourceValue.row_key == source.row_key,
        ).all()
        fields = _fields_from_sources(siblings)
        created = _create_operational(db, ctx.organization_id, source.facility_id, ctx.user.id, {
            "record_type": source.record_type,
            "sheet_name": source.sheet_name,
            "row_number": source.row_number,
            "fields": fields,
        })
        if created is not None:
            db.flush()
            for sibling in siblings:
                if sibling.record_id is None:
                    sibling.record_id = created.id
                    sibling.record_kind = source.record_type
    revision.status = "accepted"
    revision.reason = body.reason.strip()
    revision.reviewer_id = ctx.user.id
    revision.reviewed_at = datetime.now(timezone.utc)
    db.commit()
    return _revision_out(revision)


@router.post("/operations/imports/revisions/{revision_id}/reject")
def reject_revision(
    revision_id: uuid.UUID,
    body: ReviewIn,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="edit")
    revision = _review_target(db, ctx, revision_id)
    revision.status = "rejected"
    revision.reason = body.reason.strip()
    revision.reviewer_id = ctx.user.id
    revision.reviewed_at = datetime.now(timezone.utc)
    db.commit()
    return _revision_out(revision)


def _review_target(db: Session, ctx: OrgContext, revision_id: uuid.UUID) -> IndustrialImportRevision:
    revision = (
        db.query(IndustrialImportRevision)
        .filter(IndustrialImportRevision.id == revision_id, IndustrialImportRevision.organization_id == ctx.organization_id)
        .first()
    )
    if revision is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Revision not found")
    if revision.status != "pending":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This revision has already been reviewed")
    return revision


@router.get("/operations/imports/files/{file_id}")
def read_workbook(
    file_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
):
    require_module_access(db, ctx, MODULE, action="view")
    stored = _file_row(db, ctx.organization_id, file_id)
    return Response(
        content=bytes(stored.content),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{stored.original_filename}"'},
    )


@router.delete("/operations/imports/files/{file_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_file_delete(
    file_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    _file_row(db, ctx.organization_id, file_id)
    raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, detail="Industrial register rows are retained")


@router.delete("/operations/imports/revisions/{revision_id}", status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
def reject_revision_delete(
    revision_id: uuid.UUID,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> None:
    require_module_access(db, ctx, MODULE, action="edit")
    revision = (
        db.query(IndustrialImportRevision)
        .filter(IndustrialImportRevision.id == revision_id, IndustrialImportRevision.organization_id == ctx.organization_id)
        .first()
    )
    if revision is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Revision not found")
    raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, detail="Industrial register rows are retained")
