"""Fuel, electricity, meter-reading, and operating records. Migration 0031."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Numeric, Text, text
from sqlalchemy.dialects.postgresql import UUID

from ..db import Base

_QUALITY = "quality_status IN ('as_reported', 'suspected_duplicate', 'pending_review', 'accepted')"
_STATES = "('missing', 'unknown', 'not_applicable', 'no_operation_confirmed', 'token_unresolved')"


def _quantity_check(prefix: str) -> str:
    quantity = "quantity" if prefix == "" else f"{prefix}_quantity"
    state = "quantity_state" if prefix == "" else f"{prefix}_state"
    unit = "unit" if prefix == "" else f"{prefix}_unit"
    return (
        f"(({state} = 'reported' AND {quantity} IS NOT NULL AND {quantity} >= 0 "
        f"AND {unit} IS NOT NULL) OR ({state} = 'explicit_zero' AND {quantity} = 0 "
        f"AND {unit} IS NOT NULL) OR ({state} IN {_STATES} AND {quantity} IS NULL))"
    )


class IndustrialFuelRecord(Base):
    __tablename__ = "industrial_fuel_records"
    __table_args__ = (
        CheckConstraint("period_end >= period_start", name="industrial_fuel_records_period_check"),
        CheckConstraint("fuel_family IN ('natural_gas', 'diesel', 'other')", name="industrial_fuel_records_family_check"),
        CheckConstraint("record_class IN ('consumption', 'purchase', 'stock_issued')", name="industrial_fuel_records_class_check"),
        CheckConstraint("energy_basis IN ('hhv_gcv', 'ncv', 'unknown')", name="industrial_fuel_records_basis_check"),
        CheckConstraint(_QUALITY, name="industrial_fuel_records_quality_check"),
        CheckConstraint(_quantity_check("volume"), name="industrial_fuel_records_volume_check"),
        CheckConstraint(_quantity_check("mass"), name="industrial_fuel_records_mass_check"),
        CheckConstraint(_quantity_check("calorific"), name="industrial_fuel_records_calorific_check"),
        CheckConstraint(_quantity_check("energy"), name="industrial_fuel_records_energy_check"),
        ForeignKeyConstraint(["facility_id", "organization_id"], ["facilities.id", "facilities.organization_id"], name="industrial_fuel_records_facility_same_org_fkey"),
        ForeignKeyConstraint(["equipment_id", "organization_id"], ["industrial_equipment.id", "industrial_equipment.organization_id"], name="industrial_fuel_records_equipment_same_org_fkey"),
        ForeignKeyConstraint(["meter_id", "organization_id"], ["industrial_meters.id", "industrial_meters.organization_id"], name="industrial_fuel_records_meter_same_org_fkey"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    facility_id = Column(UUID(as_uuid=True), nullable=False)
    equipment_id = Column(UUID(as_uuid=True))
    meter_id = Column(UUID(as_uuid=True))
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    source_series = Column(Text, nullable=False)
    fuel_code = Column(Text, nullable=False)
    fuel_name = Column(Text, nullable=False)
    fuel_family = Column(Text, nullable=False)
    record_class = Column(Text, nullable=False)
    volume_state = Column(Text, nullable=False)
    volume_quantity = Column(Numeric)
    volume_unit = Column(Text)
    mass_state = Column(Text, nullable=False)
    mass_quantity = Column(Numeric)
    mass_unit = Column(Text)
    calorific_state = Column(Text, nullable=False)
    calorific_quantity = Column(Numeric)
    calorific_unit = Column(Text)
    energy_basis = Column(Text, nullable=False)
    energy_state = Column(Text, nullable=False)
    energy_quantity = Column(Numeric)
    energy_unit = Column(Text)
    source_reference = Column(Text)
    remark = Column(Text)
    quality_status = Column(Text, nullable=False, server_default=text("'as_reported'"))
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)


class IndustrialElectricityRecord(Base):
    __tablename__ = "industrial_electricity_records"
    __table_args__ = (
        CheckConstraint("period_end >= period_start", name="industrial_electricity_records_period_check"),
        CheckConstraint("electricity_role IN ('purchased', 'onsite_generated', 'export')", name="industrial_electricity_records_role_check"),
        CheckConstraint("reading_band IN ('total', 'on_peak', 'off_peak')", name="industrial_electricity_records_band_check"),
        CheckConstraint(_QUALITY, name="industrial_electricity_records_quality_check"),
        CheckConstraint(_quantity_check(""), name="industrial_electricity_records_quantity_check"),
        ForeignKeyConstraint(["facility_id", "organization_id"], ["facilities.id", "facilities.organization_id"], name="industrial_electricity_records_facility_same_org_fkey"),
        ForeignKeyConstraint(["equipment_id", "organization_id"], ["industrial_equipment.id", "industrial_equipment.organization_id"], name="industrial_electricity_records_equipment_same_org_fkey"),
        ForeignKeyConstraint(["meter_id", "organization_id"], ["industrial_meters.id", "industrial_meters.organization_id"], name="industrial_electricity_records_meter_same_org_fkey"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    facility_id = Column(UUID(as_uuid=True), nullable=False)
    equipment_id = Column(UUID(as_uuid=True))
    meter_id = Column(UUID(as_uuid=True))
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    source_series = Column(Text, nullable=False)
    electricity_role = Column(Text, nullable=False)
    reading_band = Column(Text, nullable=False)
    supplier = Column(Text)
    generation_source = Column(Text)
    quantity_state = Column(Text, nullable=False)
    quantity = Column(Numeric)
    unit = Column(Text)
    source_reference = Column(Text)
    remark = Column(Text)
    quality_status = Column(Text, nullable=False, server_default=text("'as_reported'"))
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)


class IndustrialMeterReading(Base):
    __tablename__ = "industrial_meter_readings"
    __table_args__ = (
        CheckConstraint("period_end >= period_start", name="industrial_meter_readings_period_check"),
        CheckConstraint("reading_band IN ('total', 'on_peak', 'off_peak')", name="industrial_meter_readings_band_check"),
        CheckConstraint(_QUALITY, name="industrial_meter_readings_quality_check"),
        CheckConstraint(_quantity_check(""), name="industrial_meter_readings_quantity_check"),
        ForeignKeyConstraint(["facility_id", "organization_id"], ["facilities.id", "facilities.organization_id"], name="industrial_meter_readings_facility_same_org_fkey"),
        ForeignKeyConstraint(["meter_id", "organization_id"], ["industrial_meters.id", "industrial_meters.organization_id"], name="industrial_meter_readings_meter_same_org_fkey"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    facility_id = Column(UUID(as_uuid=True), nullable=False)
    meter_id = Column(UUID(as_uuid=True), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    read_on = Column(Date, nullable=False)
    source_series = Column(Text, nullable=False)
    reading_band = Column(Text, nullable=False)
    quantity_state = Column(Text, nullable=False)
    quantity = Column(Numeric)
    unit = Column(Text)
    source_reference = Column(Text)
    remark = Column(Text)
    quality_status = Column(Text, nullable=False, server_default=text("'as_reported'"))
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)


class IndustrialOperatingRecord(Base):
    __tablename__ = "industrial_operating_records"
    __table_args__ = (
        CheckConstraint("period_end >= period_start", name="industrial_operating_records_period_check"),
        CheckConstraint("record_kind IN ('steam_generation', 'operating_hours')", name="industrial_operating_records_kind_check"),
        CheckConstraint(_QUALITY, name="industrial_operating_records_quality_check"),
        CheckConstraint(_quantity_check(""), name="industrial_operating_records_quantity_check"),
        ForeignKeyConstraint(["facility_id", "organization_id"], ["facilities.id", "facilities.organization_id"], name="industrial_operating_records_facility_same_org_fkey"),
        ForeignKeyConstraint(["equipment_id", "organization_id"], ["industrial_equipment.id", "industrial_equipment.organization_id"], name="industrial_operating_records_equipment_same_org_fkey"),
        ForeignKeyConstraint(["meter_id", "organization_id"], ["industrial_meters.id", "industrial_meters.organization_id"], name="industrial_operating_records_meter_same_org_fkey"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    facility_id = Column(UUID(as_uuid=True), nullable=False)
    equipment_id = Column(UUID(as_uuid=True))
    meter_id = Column(UUID(as_uuid=True))
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    source_series = Column(Text, nullable=False)
    record_kind = Column(Text, nullable=False)
    quantity_state = Column(Text, nullable=False)
    quantity = Column(Numeric)
    unit = Column(Text)
    source_reference = Column(Text)
    remark = Column(Text)
    quality_status = Column(Text, nullable=False, server_default=text("'as_reported'"))
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
