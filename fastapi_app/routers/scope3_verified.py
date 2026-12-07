"""Verified Scope 3 calc + persist routes (server-authoritative)."""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..auth_org import OrgContext, require_org_context
from ..db import get_db
from ..ghg_calc.scope3_category3 import (
    calculate_category3_complete_set,
    calculate_category3_fuel_energy,
    find_existing_category3_linkage,
    linkage_client_entry_id,
)
from ..ghg_calc.scope3_category3_activity_a import (
    find_existing_activity_a_linkage,
    linkage_client_entry_id as activity_a_linkage_client_entry_id,
)
from ..ghg_calc.scope3_leased_assets import (
    calculate_verified_leased_asset,
    find_existing_leased_linkage,
    linkage_client_entry_id as leased_linkage_client_entry_id,
    normalize_category as normalize_leased_category,
)
from ..ghg_calc.scope3_leased_eligibility import screen_leased_asset_eligibility
from ..ghg_calc.scope3_sold_products import (
    calculate_verified_sold_products,
    find_existing_sold_products_linkage,
    linkage_client_entry_id as sold_products_linkage_client_entry_id,
    normalize_sold_products_category,
    screen_sold_products_eligibility,
)
from ..ghg_calc.scope3_records import save_scope3_record
from ..platform.access.gates import require_module
from ..ghg_calc.scope3_verified_calc import (
    calculate_verified_business_travel,
    calculate_verified_employee_commuting,
    calculate_verified_freight,
    calculate_verified_spend,
    calculate_verified_waste,
)

router = APIRouter(
    prefix="/calc/scope3",
    tags=["scope3-verified"],
    dependencies=[Depends(require_module("corporate_scope3"))],
)


def _raise(result: Dict[str, Any]) -> Dict[str, Any]:
    if not result.get("ok"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=result.get("error") or "Scope 3 calculation failed",
        )
    return result


class FreightRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    vehicle_type: str
    distance_km: float
    weight_kg: float = 0
    period: str
    # Ignored if sent by clients
    co2_factor: Optional[float] = None
    emissions: Optional[float] = None
    emissions_kg: Optional[float] = None


class FreightSaveRequest(FreightRequest):
    assessment_id: uuid.UUID
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None
    category: str = Field(
        default="upstream_transportation",
        description="upstream_transportation or downstream_transportation",
    )


class TravelRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    vehicle_type: str
    distance_km: float
    period: str
    co2_factor: Optional[float] = None
    emissions: Optional[float] = None


class TravelSaveRequest(TravelRequest):
    assessment_id: uuid.UUID
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None


class CommuteRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    vehicle_type: str
    distance_km: float
    employees: float
    period: str
    distance_basis: Optional[str] = "annual_total"
    working_days_per_year: Optional[float] = None
    co2_factor: Optional[float] = None
    emissions: Optional[float] = None


class CommuteSaveRequest(CommuteRequest):
    assessment_id: uuid.UUID
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None


class WasteRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    material: str
    disposal_method: str
    mass_kg: float
    period: str
    factor: Optional[float] = None
    emissions: Optional[float] = None


class WasteSaveRequest(WasteRequest):
    assessment_id: uuid.UUID
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None
    category: str = Field(
        default="waste_generated",
        description="waste_generated or end_of_life",
    )


class SpendRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    amount: float
    period: str
    supplier_id: Optional[str] = None
    supplier_code: Optional[str] = None
    activity_currency: str = "USD"
    activity_price_year: int = 2022
    category: str = "purchased_goods"
    emission_factor: Optional[float] = None
    emissions: Optional[float] = None


class SpendSaveRequest(SpendRequest):
    assessment_id: uuid.UUID
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None


class Category3Request(BaseModel):
    model_config = ConfigDict(extra="ignore")

    activity: str = Field(description="GHG Protocol Category 3 activity: A, B or C")
    purchased_energy_type: Optional[str] = Field(
        default=None,
        description="electricity | district_heat_steam | onsite_heat_steam (B/C; derived when Scope 2 is linked)",
    )
    fuel_type: Optional[str] = Field(
        default=None,
        description="DESNZ Level-3 fuel name or explicit alias (Activity A)",
    )
    quantity: Optional[float] = None
    unit: Optional[str] = "kWh"
    period: Optional[str] = None
    country: Optional[str] = "United Kingdom"
    grid_region: Optional[str] = "national"
    factor_boundary: Optional[str] = None
    linked_scope2_activity_id: Optional[str] = None
    linked_scope1_activity_id: Optional[str] = None
    assessment_id: Optional[uuid.UUID] = None
    # Ignored if sent by clients
    emissions: Optional[float] = None
    emission_factor: Optional[float] = None


class Category3SaveRequest(Category3Request):
    assessment_id: uuid.UUID  # type: ignore[assignment]
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None


class Category3CompleteRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    purchased_energy_type: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = "kWh"
    period: Optional[str] = None
    country: Optional[str] = "United Kingdom"
    grid_region: Optional[str] = "national"
    linked_scope2_activity_id: Optional[str] = None
    assessment_id: Optional[uuid.UUID] = None


@router.post("/freight")
def calc_freight(
    body: FreightRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _ = ctx
    return _raise(
        calculate_verified_freight(
            db,
            vehicle_type=body.vehicle_type,
            distance_km=body.distance_km,
            weight_kg=body.weight_kg,
            period=body.period,
            client_co2_factor=body.co2_factor,
            client_emissions=body.emissions or body.emissions_kg,
        )
    )


@router.post("/freight/records", status_code=status.HTTP_201_CREATED)
def save_freight(
    body: FreightSaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_verified_freight(
        db,
        vehicle_type=body.vehicle_type,
        distance_km=body.distance_km,
        weight_kg=body.weight_kg,
        period=body.period,
        client_co2_factor=body.co2_factor,
        client_emissions=body.emissions or body.emissions_kg,
    )
    if body.category not in ("upstream_transportation", "downstream_transportation"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="category must be upstream_transportation or downstream_transportation",
        )
    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=body.activity_id,
        client_entry_id=body.client_entry_id,
        category_override=body.category,
    )


@router.post("/business-travel")
def calc_travel(
    body: TravelRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _ = ctx
    return _raise(
        calculate_verified_business_travel(
            db,
            vehicle_type=body.vehicle_type,
            distance_km=body.distance_km,
            period=body.period,
            client_co2_factor=body.co2_factor,
            client_emissions=body.emissions,
        )
    )


@router.post("/business-travel/records", status_code=status.HTTP_201_CREATED)
def save_travel(
    body: TravelSaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_verified_business_travel(
        db,
        vehicle_type=body.vehicle_type,
        distance_km=body.distance_km,
        period=body.period,
        client_co2_factor=body.co2_factor,
        client_emissions=body.emissions,
    )
    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=body.activity_id,
        client_entry_id=body.client_entry_id,
    )


@router.post("/employee-commuting")
def calc_commute(
    body: CommuteRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _ = ctx
    return _raise(
        calculate_verified_employee_commuting(
            db,
            vehicle_type=body.vehicle_type,
            distance_km=body.distance_km,
            employees=body.employees,
            period=body.period,
            distance_basis=body.distance_basis,
            working_days_per_year=body.working_days_per_year,
            client_co2_factor=body.co2_factor,
            client_emissions=body.emissions,
        )
    )


@router.post("/employee-commuting/records", status_code=status.HTTP_201_CREATED)
def save_commute(
    body: CommuteSaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_verified_employee_commuting(
        db,
        vehicle_type=body.vehicle_type,
        distance_km=body.distance_km,
        employees=body.employees,
        period=body.period,
        distance_basis=body.distance_basis,
        working_days_per_year=body.working_days_per_year,
        client_co2_factor=body.co2_factor,
        client_emissions=body.emissions,
    )
    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=body.activity_id,
        client_entry_id=body.client_entry_id,
    )


@router.post("/waste")
def calc_waste(
    body: WasteRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _ = ctx
    return _raise(
        calculate_verified_waste(
            db,
            material=body.material,
            disposal_method=body.disposal_method,
            mass_kg=body.mass_kg,
            period=body.period,
            client_factor=body.factor,
            client_emissions=body.emissions,
        )
    )


@router.post("/waste/records", status_code=status.HTTP_201_CREATED)
def save_waste(
    body: WasteSaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_verified_waste(
        db,
        material=body.material,
        disposal_method=body.disposal_method,
        mass_kg=body.mass_kg,
        period=body.period,
        client_factor=body.factor,
        client_emissions=body.emissions,
    )
    if body.category not in ("waste_generated", "end_of_life"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="category must be waste_generated or end_of_life",
        )
    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=body.activity_id,
        client_entry_id=body.client_entry_id,
        category_override=body.category,
    )


@router.post("/spend")
def calc_spend(
    body: SpendRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _ = ctx
    return _raise(
        calculate_verified_spend(
            db,
            amount=body.amount,
            period=body.period,
            category=body.category,
            supplier_id=body.supplier_id,
            supplier_code=body.supplier_code,
            activity_currency=body.activity_currency,
            activity_price_year=body.activity_price_year,
            client_emission_factor=body.emission_factor,
            client_emissions=body.emissions,
        )
    )


@router.post("/spend/records", status_code=status.HTTP_201_CREATED)
def save_spend(
    body: SpendSaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_verified_spend(
        db,
        amount=body.amount,
        period=body.period,
        category=body.category,
        supplier_id=body.supplier_id,
        supplier_code=body.supplier_code,
        activity_currency=body.activity_currency,
        activity_price_year=body.activity_price_year,
        client_emission_factor=body.emission_factor,
        client_emissions=body.emissions,
    )
    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=body.activity_id,
        client_entry_id=body.client_entry_id,
        category_override=body.category,
    )


@router.post("/fuel-energy")
def calc_category3(
    body: Category3Request,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return _raise(
        calculate_category3_fuel_energy(
            db,
            activity=body.activity,
            purchased_energy_type=body.purchased_energy_type,
            fuel_type=body.fuel_type,
            quantity=body.quantity,
            unit=body.unit,
            period=body.period,
            country=body.country,
            grid_region=body.grid_region,
            factor_boundary=body.factor_boundary,
            linked_scope2_activity_id=body.linked_scope2_activity_id,
            linked_scope1_activity_id=body.linked_scope1_activity_id,
            organization_id=ctx.organization_id,
            assessment_id=body.assessment_id,
            client_emissions=body.emissions,
            client_factor=body.emission_factor,
        )
    )


@router.post("/fuel-energy/complete")
def calc_category3_complete(
    body: Category3CompleteRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """All applicable B/C components for one purchased-energy quantity (preview; not a single save)."""
    return _raise(
        calculate_category3_complete_set(
            db,
            purchased_energy_type=body.purchased_energy_type,
            quantity=body.quantity,
            unit=body.unit,
            period=body.period,
            country=body.country,
            grid_region=body.grid_region,
            linked_scope2_activity_id=body.linked_scope2_activity_id,
            organization_id=ctx.organization_id,
            assessment_id=body.assessment_id,
        )
    )


@router.post("/fuel-energy/records", status_code=status.HTTP_201_CREATED)
def save_category3(
    body: Category3SaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_category3_fuel_energy(
        db,
        activity=body.activity,
        purchased_energy_type=body.purchased_energy_type,
        fuel_type=body.fuel_type,
        quantity=body.quantity,
        unit=body.unit,
        period=body.period,
        country=body.country,
        grid_region=body.grid_region,
        factor_boundary=body.factor_boundary,
        linked_scope2_activity_id=body.linked_scope2_activity_id,
        linked_scope1_activity_id=body.linked_scope1_activity_id,
        organization_id=ctx.organization_id,
        assessment_id=body.assessment_id,
        client_emissions=body.emissions,
        client_factor=body.emission_factor,
    )
    if not calc.get("ok"):
        return _raise(calc)

    client_entry_id = body.client_entry_id
    activity_id = body.activity_id
    inputs = calc.get("inputs") or {}
    period = inputs.get("period") or body.period

    linked_scope1 = body.linked_scope1_activity_id or inputs.get("linked_scope1_activity_id")
    if linked_scope1 and ctx.organization_id is not None:
        desnz_fuel = str(inputs.get("desnz_fuel") or body.fuel_type or "")
        activity_uom = str(inputs.get("activity_uom") or body.unit or "")
        if desnz_fuel and activity_uom and period:
            client_entry_id = activity_a_linkage_client_entry_id(
                linked_scope1_activity_id=str(linked_scope1),
                desnz_fuel=desnz_fuel,
                activity_uom=activity_uom,
                period=str(period),
            )
            existing = find_existing_activity_a_linkage(
                db,
                organization_id=ctx.organization_id,
                linked_scope1_activity_id=str(linked_scope1),
                desnz_fuel=desnz_fuel,
                activity_uom=activity_uom,
                period=str(period),
                exclude_activity_id=body.activity_id,
            )
            if existing is not None:
                activity_id = existing.id
    else:
        linked_id = body.linked_scope2_activity_id or inputs.get("linked_scope2_activity_id")
        boundary = inputs.get("factor_boundary") or body.factor_boundary
        if linked_id and boundary and period and ctx.organization_id is not None:
            client_entry_id = linkage_client_entry_id(
                linked_scope2_activity_id=str(linked_id),
                factor_boundary=str(boundary),
                period=str(period),
            )
            existing = find_existing_category3_linkage(
                db,
                organization_id=ctx.organization_id,
                linked_scope2_activity_id=str(linked_id),
                factor_boundary=str(boundary),
                period=str(period),
                exclude_activity_id=body.activity_id,
            )
            if existing is not None:
                activity_id = existing.id

    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=activity_id,
        client_entry_id=client_entry_id,
        category_override="fuel_energy_activities",
    )


class LeasedScreenRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str
    reporting_role: str
    consolidation_approach: str
    asset_control_holder: str
    already_in_scope_1_or_2: str
    lease_type: Optional[str] = None


class LeasedAssetRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str = Field(description="upstream_leased_assets or downstream_leased_assets")
    method: str
    period: str
    reporting_role: str
    consolidation_approach: str
    asset_control_holder: str
    already_in_scope_1_or_2: str
    asset_type: str
    asset_id: str
    country: str
    lease_type: Optional[str] = None
    lease_start: Optional[str] = None
    lease_end: Optional[str] = None
    activity_data_basis: Optional[str] = Field(
        default=None,
        description="actual_consumption | longer_period_total",
    )
    grid_region: Optional[str] = "national"
    energy_form: Optional[str] = "purchased_heat"
    fuel: Optional[str] = None
    fuel_category: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None
    refrigerant_gas: Optional[str] = None
    leakage_kg: Optional[float] = None
    charge_kg: Optional[float] = None
    leakage_rate_percent: Optional[float] = None
    equipment_type: Optional[str] = None
    documented_emissions_kg: Optional[float] = None
    allocation_percent: Optional[float] = None
    source_document: Optional[str] = None
    source_period: Optional[str] = Field(
        default=None,
        description="Documented emissions source period: YYYY or YYYY-MM",
    )
    # Ignored if sent by clients
    emissions: Optional[float] = None
    emission_factor: Optional[float] = None


class LeasedAssetSaveRequest(LeasedAssetRequest):
    assessment_id: uuid.UUID
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None


def _leased_kwargs(body: LeasedAssetRequest) -> Dict[str, Any]:
    return {
        "category": body.category,
        "method": body.method,
        "period": body.period,
        "reporting_role": body.reporting_role,
        "consolidation_approach": body.consolidation_approach,
        "asset_control_holder": body.asset_control_holder,
        "already_in_scope_1_or_2": body.already_in_scope_1_or_2,
        "asset_type": body.asset_type,
        "asset_id": body.asset_id,
        "country": body.country,
        "lease_type": body.lease_type,
        "lease_start": body.lease_start,
        "lease_end": body.lease_end,
        "activity_data_basis": body.activity_data_basis,
        "grid_region": body.grid_region,
        "energy_form": body.energy_form,
        "fuel": body.fuel,
        "fuel_category": body.fuel_category,
        "quantity": body.quantity,
        "unit": body.unit,
        "refrigerant_gas": body.refrigerant_gas,
        "leakage_kg": body.leakage_kg,
        "charge_kg": body.charge_kg,
        "leakage_rate_percent": body.leakage_rate_percent,
        "equipment_type": body.equipment_type,
        "documented_emissions_kg": body.documented_emissions_kg,
        "allocation_percent": body.allocation_percent,
        "source_document": body.source_document,
        "source_period": body.source_period,
        "emissions": body.emissions,
        "emission_factor": body.emission_factor,
    }


@router.post("/leased-assets/screen")
def screen_leased_assets(
    body: LeasedScreenRequest,
    ctx: OrgContext = Depends(require_org_context),
) -> Dict[str, Any]:
    _ = ctx
    return screen_leased_asset_eligibility(
        category=body.category,
        reporting_role=body.reporting_role,
        consolidation_approach=body.consolidation_approach,
        asset_control_holder=body.asset_control_holder,
        already_in_scope_1_or_2=body.already_in_scope_1_or_2,
        lease_type=body.lease_type,
    )


@router.post("/leased-assets")
def calc_leased_assets(
    body: LeasedAssetRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _ = ctx
    return _raise(calculate_verified_leased_asset(db, **_leased_kwargs(body)))


@router.post("/leased-assets/records", status_code=status.HTTP_201_CREATED)
def save_leased_assets(
    body: LeasedAssetSaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_verified_leased_asset(db, **_leased_kwargs(body))
    if not calc.get("ok"):
        return _raise(calc)

    category = normalize_leased_category(body.category) or calc.get("category")
    if category not in ("upstream_leased_assets", "downstream_leased_assets"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="category must be upstream_leased_assets or downstream_leased_assets",
        )

    client_entry_id = body.client_entry_id
    activity_id = body.activity_id
    inputs = calc.get("inputs") or {}
    asset_id = str(inputs.get("asset_id") or body.asset_id or "")
    method = str(inputs.get("method") or body.method or "")
    period = str(inputs.get("period") or body.period or "")
    if asset_id and method and period and ctx.organization_id is not None:
        client_entry_id = client_entry_id or leased_linkage_client_entry_id(
            category=category,
            asset_id=asset_id,
            method=method,
            period=period,
        )
        existing = find_existing_leased_linkage(
            db,
            organization_id=ctx.organization_id,
            category=category,
            asset_id=asset_id,
            method=method,
            period=period,
            exclude_activity_id=body.activity_id,
        )
        if existing is not None:
            activity_id = existing.id

    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=activity_id,
        client_entry_id=client_entry_id,
        category_override=category,
    )


class SoldProductsScreenRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str
    product_classification: str
    already_in_scope_1_or_2: str = "no"
    already_in_other_scope3: str = "no"
    processing_activity: Optional[str] = None
    use_phase_type: Optional[str] = None


class SoldProductsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str
    method: str
    period: str
    product_classification: str
    product_name: str
    product_id: str
    country: str
    quantity_sold: float
    quantity_unit: Optional[str] = "units"
    processing_activity: Optional[str] = None
    use_phase_type: Optional[str] = None
    already_in_scope_1_or_2: Optional[str] = "no"
    already_in_other_scope3: Optional[str] = "no"
    grid_region: Optional[str] = "national"
    energy_form: Optional[str] = "purchased_heat"
    fuel: Optional[str] = None
    fuel_category: Optional[str] = None
    energy_quantity: Optional[float] = None
    energy_unit: Optional[str] = None
    lifetime_years: Optional[float] = None
    annual_energy_quantity: Optional[float] = None
    refrigerant_gas: Optional[str] = None
    leakage_kg_per_unit_lifetime: Optional[float] = None
    documented_emissions_kg: Optional[float] = None
    source_document: Optional[str] = None
    emissions: Optional[float] = None
    emission_factor: Optional[float] = None


class SoldProductsSaveRequest(SoldProductsRequest):
    assessment_id: uuid.UUID
    counterparty_id: Optional[uuid.UUID] = None
    activity_id: Optional[uuid.UUID] = None
    client_entry_id: Optional[str] = None


def _sold_products_kwargs(body: SoldProductsRequest) -> Dict[str, Any]:
    return {
        "category": body.category,
        "method": body.method,
        "period": body.period,
        "product_classification": body.product_classification,
        "product_name": body.product_name,
        "product_id": body.product_id,
        "country": body.country,
        "quantity_sold": body.quantity_sold,
        "quantity_unit": body.quantity_unit,
        "processing_activity": body.processing_activity,
        "use_phase_type": body.use_phase_type,
        "already_in_scope_1_or_2": body.already_in_scope_1_or_2,
        "already_in_other_scope3": body.already_in_other_scope3,
        "grid_region": body.grid_region,
        "energy_form": body.energy_form,
        "fuel": body.fuel,
        "fuel_category": body.fuel_category,
        "energy_quantity": body.energy_quantity,
        "energy_unit": body.energy_unit,
        "lifetime_years": body.lifetime_years,
        "annual_energy_quantity": body.annual_energy_quantity,
        "refrigerant_gas": body.refrigerant_gas,
        "leakage_kg_per_unit_lifetime": body.leakage_kg_per_unit_lifetime,
        "documented_emissions_kg": body.documented_emissions_kg,
        "source_document": body.source_document,
        "emissions": body.emissions,
        "emission_factor": body.emission_factor,
    }


@router.post("/sold-products/screen")
def screen_sold_products(
    body: SoldProductsScreenRequest,
    ctx: OrgContext = Depends(require_org_context),
) -> Dict[str, Any]:
    _ = ctx
    return screen_sold_products_eligibility(
        category=body.category,
        product_classification=body.product_classification,
        already_in_scope_1_or_2=body.already_in_scope_1_or_2,
        already_in_other_scope3=body.already_in_other_scope3,
        processing_activity=body.processing_activity,
        use_phase_type=body.use_phase_type,
    )


@router.post("/sold-products")
def calc_sold_products(
    body: SoldProductsRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _ = ctx
    return _raise(calculate_verified_sold_products(db, **_sold_products_kwargs(body)))


@router.post("/sold-products/records", status_code=status.HTTP_201_CREATED)
def save_sold_products(
    body: SoldProductsSaveRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    calc = calculate_verified_sold_products(db, **_sold_products_kwargs(body))
    if not calc.get("ok"):
        return _raise(calc)

    category = normalize_sold_products_category(body.category) or calc.get("category")
    if category not in ("processing_sold_products", "use_of_sold_products"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="category must be processing_sold_products or use_of_sold_products",
        )

    client_entry_id = body.client_entry_id
    activity_id = body.activity_id
    inputs = calc.get("inputs") or {}
    product_id = str(inputs.get("product_id") or body.product_id or "")
    method = str(inputs.get("method") or body.method or "")
    period = str(inputs.get("period") or body.period or "")
    if product_id and method and period and ctx.organization_id is not None:
        client_entry_id = client_entry_id or sold_products_linkage_client_entry_id(
            category=category,
            product_id=product_id,
            method=method,
            period=period,
        )
        existing = find_existing_sold_products_linkage(
            db,
            organization_id=ctx.organization_id,
            category=category,
            product_id=product_id,
            method=method,
            period=period,
            exclude_activity_id=body.activity_id,
        )
        if existing is not None:
            activity_id = existing.id

    return save_scope3_record(
        db,
        ctx,
        calculation=calc,
        assessment_id=body.assessment_id,
        counterparty_id=body.counterparty_id,
        activity_id=activity_id,
        client_entry_id=client_entry_id,
        category_override=category,
    )
