"""
Verified Scope 3 Categories 8 & 13 — leased assets (shared engine).

Methods:
  A fuel_combustion — EPA stationary sheets (client factors ignored)
  B purchased_electricity — UK/location generation factors from ref.factor_rows
  C purchased_heat_steam — UK DESNZ heat/steam when available
  D refrigerant_leakage — EPA refrigerant engine (client GWP ignored)
  E documented_allocation — documented third-party emissions × allocation %
  F average_data — blocked until verified intensity datasets exist

Does not copy Scope 1/2 emission totals. Screening must pass before save_allowed.
"""

from __future__ import annotations

import calendar
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..factor_service import (
    factor_row_to_legacy_record,
    fetch_all_rows_for_dataset,
    resolve_dataset,
)
from .refrigerant_leakage import calculate_refrigerant_leakage, load_refrigerant_factor_sheets
from .scope2_uk_electricity import calculate_uk_location_electricity
from .scope2_uk_heat_steam import calculate_uk_purchased_heat_steam
from .scope3_leased_eligibility import (
    CATEGORY_13,
    CATEGORY_8,
    screen_leased_asset_eligibility,
)
from .scope3_period import parse_period_month
from .scope3_verified_calc import ACCOUNTING_VERSION, _ok_calc
from .stationary_combustion import calculate_stationary_combustion

METHODS = {
    "fuel_combustion",
    "purchased_electricity",
    "purchased_heat_steam",
    "refrigerant_leakage",
    "documented_allocation",
    "average_data",
}

# actual_consumption: quantity/leakage measured for the leased period already —
# do not apply lease-day proration again.
# longer_period_total: source covers a longer span (e.g. annual); scale to the
# lease-active portion of the reporting month.
ACTIVITY_DATA_BASES = {"actual_consumption", "longer_period_total"}

_STATIONARY_DATASETS = (
    {"codes": ["fuel_epa_1", "fuel_epa1"], "hints": ["Fuel EPA 1"]},
    {"codes": ["fuel_epa_2", "fuel_epa2"], "hints": ["Fuel EPA 2"]},
    {"codes": ["fuel_epa_3", "fuel_epa3"], "hints": ["Fuel EPA 3"]},
)

_TONNE = Decimal("1000")
_QUANT = Decimal("0.00000001")


def _text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().split())


def _norm(value: Any) -> str:
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def _decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return number


def _quantize(value: Decimal) -> str:
    return format(value.quantize(_QUANT), "f")


def _fail(error: str, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": False,
        "save_allowed": False,
        "status": extra.pop("status", "error"),
        "error": error,
        "emissions_kg": None,
        "total_kg_co2e": None,
        "total_t_co2e": None,
        "emissions_tco2e": None,
    }
    out.update(extra)
    return out


def _parse_iso_date(value: Any) -> Optional[date]:
    text = _text(value)
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _stationary_factor_sheets(db: Session) -> List[Dict[str, Any]]:
    sheets: List[Dict[str, Any]] = []
    for spec in _STATIONARY_DATASETS:
        dataset = resolve_dataset(db, spec["codes"], spec["hints"])
        if dataset is None:
            continue
        rows = fetch_all_rows_for_dataset(db, dataset.id)
        sheets.append(
            {
                "publisher": dataset.publisher,
                "dataset_code": dataset.code,
                "dataset_title": dataset.title,
                "version_label": dataset.version_label,
                "dataset_id": str(dataset.id),
                "source_notes": dataset.source_notes,
                "rows": [
                    {
                        **factor_row_to_legacy_record(row),
                        "_factor_row_id": str(row.id),
                        "_factor_dataset_id": str(dataset.id),
                    }
                    for row in rows
                ],
            }
        )
    return sheets


def lease_month_fraction(
    *,
    period: str,
    lease_start: Any,
    lease_end: Any,
) -> Dict[str, Any]:
    """Fraction of the reporting month overlapping [lease_start, lease_end]."""
    if parse_period_month(period) is None:
        return _fail("period must be YYYY-MM")
    year = int(period[:4])
    month = int(period[5:7])
    month_start = date(year, month, 1)
    month_end = date(year, month, calendar.monthrange(year, month)[1])
    days_in_month = (month_end - month_start).days + 1

    start = _parse_iso_date(lease_start)
    end = _parse_iso_date(lease_end)
    if lease_start and start is None:
        return _fail("lease_start must be YYYY-MM-DD")
    if lease_end and end is None:
        return _fail("lease_end must be YYYY-MM-DD")
    if start is None and end is None:
        return {
            "ok": True,
            "fraction": Decimal("1"),
            "days_active": days_in_month,
            "days_in_month": days_in_month,
        }
    if start is None:
        start = month_start
    if end is None:
        end = month_end
    if end < start:
        return _fail("lease_end must be on or after lease_start")

    overlap_start = max(start, month_start)
    overlap_end = min(end, month_end)
    if overlap_end < overlap_start:
        return {
            "ok": True,
            "fraction": Decimal("0"),
            "days_active": 0,
            "days_in_month": days_in_month,
            "note": "Lease does not overlap the reporting month",
        }
    days_active = (overlap_end - overlap_start).days + 1
    return {
        "ok": True,
        "fraction": Decimal(days_active) / Decimal(days_in_month),
        "days_active": days_active,
        "days_in_month": days_in_month,
    }


def normalize_activity_data_basis(value: Any) -> Optional[str]:
    key = _norm(value)
    aliases = {
        "actual_consumption": "actual_consumption",
        "actual": "actual_consumption",
        "actual_period": "actual_consumption",
        "measured": "actual_consumption",
        "longer_period_total": "longer_period_total",
        "longer_period": "longer_period_total",
        "annual": "longer_period_total",
        "annual_total": "longer_period_total",
    }
    return aliases.get(key)


def resolve_quantity_scale(
    *,
    activity_data_basis: Any,
    lease_fraction: Decimal,
) -> Dict[str, Any]:
    """
    Apply lease-day scaling only when the source activity covers a longer period.

    Actual consumption already measured during the leased reporting window must
    not be prorated again.
    """
    basis = normalize_activity_data_basis(activity_data_basis)
    if basis is None:
        return _fail(
            "activity_data_basis must be actual_consumption or longer_period_total. "
            "Actual metered/measured activity for the lease period must use "
            "actual_consumption so it is not lease-prorated again."
        )
    if basis == "actual_consumption":
        return {
            "ok": True,
            "basis": basis,
            "scale": Decimal("1"),
            "lease_proration_applied": False,
        }
    return {
        "ok": True,
        "basis": basis,
        "scale": lease_fraction,
        "lease_proration_applied": float(lease_fraction) < 1.0,
    }


def documented_allocation_scale(
    *,
    period: str,
    source_period: Any,
    activity_data_basis: Any,
    lease_fraction: Decimal,
    days_active: int,
) -> Dict[str, Any]:
    """
    Scale documented counterparty emissions to the reporting month without
    double-prorating monthly source totals.
    """
    basis = normalize_activity_data_basis(activity_data_basis)
    if basis is None:
        return _fail(
            "documented_allocation requires activity_data_basis "
            "(actual_consumption|longer_period_total)"
        )
    source = _text(source_period)
    if not source:
        return _fail(
            "documented_allocation requires source_period (YYYY or YYYY-MM) for the "
            "documented emissions total."
        )

    if len(source) == 7 and source[4] == "-" and parse_period_month(source) is not None:
        if source != period:
            return _fail(
                f"Documented source_period {source} does not match reporting period {period}. "
                "Provide the monthly total for this reporting month, or an annual YYYY source."
            )
        if basis == "longer_period_total":
            return _fail(
                "Double-proration rejected: documented source_period already matches the "
                "reporting month. Use activity_data_basis=actual_consumption (allocation % "
                "only), not longer_period_total lease-day scaling.",
                status="double_proration",
            )
        return {
            "ok": True,
            "basis": basis,
            "scale": Decimal("1"),
            "lease_proration_applied": False,
            "source_period": source,
            "source_period_kind": "month",
        }

    if len(source) == 4 and source.isdigit():
        year = int(source)
        if year != int(period[:4]):
            return _fail(
                f"Documented annual source_period {source} does not match reporting year "
                f"{period[:4]}."
            )
        if basis != "longer_period_total":
            return _fail(
                "Annual documented emissions must use activity_data_basis=longer_period_total "
                "so the total is scaled to the lease-active days in the reporting month."
            )
        days_in_year = 366 if calendar.isleap(year) else 365
        if days_active <= 0:
            return _fail(
                "Lease does not overlap the reporting month; no Category 8/13 emissions "
                "for this period.",
                status="no_overlap",
            )
        return {
            "ok": True,
            "basis": basis,
            "scale": Decimal(days_active) / Decimal(days_in_year),
            "lease_proration_applied": True,
            "source_period": source,
            "source_period_kind": "year",
            "days_in_source_year": days_in_year,
        }

    return _fail("source_period must be YYYY (annual) or YYYY-MM (monthly)")


def normalize_category(value: Any) -> Optional[str]:
    key = _norm(value)
    if key in {"8", "upstream", "upstream_leased", "upstream_leased_assets"}:
        return CATEGORY_8
    if key in {"13", "downstream", "downstream_leased", "downstream_leased_assets"}:
        return CATEGORY_13
    return None


def linkage_client_entry_id(
    *,
    category: str,
    asset_id: str,
    method: str,
    period: str,
) -> str:
    return f"cat8-13-link:{category}:{asset_id}:{method}:{period}"


def find_existing_leased_linkage(
    db: Session,
    *,
    organization_id: uuid.UUID,
    category: str,
    asset_id: str,
    method: str,
    period: str,
    exclude_activity_id: Optional[uuid.UUID] = None,
):
    from ..ghg_models import EmissionActivity

    rows = (
        db.query(EmissionActivity)
        .filter(
            EmissionActivity.organization_id == organization_id,
            EmissionActivity.scope == 3,
            EmissionActivity.category == category,
            EmissionActivity.legacy_source == ACCOUNTING_VERSION,
        )
        .all()
    )
    for row in rows:
        if exclude_activity_id is not None and row.id == exclude_activity_id:
            continue
        inputs = (row.raw or {}).get("inputs") or {}
        if (
            _text(inputs.get("asset_id")) == _text(asset_id)
            and _norm(inputs.get("method")) == _norm(method)
            and _text(inputs.get("period")) == _text(period)
        ):
            return row
    return None


def calculate_verified_leased_asset(
    db: Session,
    *,
    category: str,
    method: str,
    period: str,
    reporting_role: Any,
    consolidation_approach: Any,
    asset_control_holder: Any,
    already_in_scope_1_or_2: Any,
    asset_type: Any,
    asset_id: Any,
    country: Any,
    lease_type: Any = None,
    lease_start: Any = None,
    lease_end: Any = None,
    activity_data_basis: Any = None,
    grid_region: Any = "national",
    energy_form: Any = "purchased_heat",
    fuel: Any = None,
    fuel_category: Any = None,
    quantity: Any = None,
    unit: Any = None,
    refrigerant_gas: Any = None,
    leakage_kg: Any = None,
    charge_kg: Any = None,
    leakage_rate_percent: Any = None,
    equipment_type: Any = None,
    documented_emissions_kg: Any = None,
    allocation_percent: Any = None,
    source_document: Any = None,
    source_period: Any = None,
    emissions: Any = None,
    emission_factor: Any = None,
    **_: Any,
) -> Dict[str, Any]:
    del emissions, emission_factor

    target = normalize_category(category)
    if target is None:
        return _fail("category must be upstream_leased_assets or downstream_leased_assets")

    method_key = _norm(method)
    if method_key not in METHODS:
        return _fail(
            "method must be one of: fuel_combustion, purchased_electricity, "
            "purchased_heat_steam, refrigerant_leakage, documented_allocation, average_data"
        )

    screening = screen_leased_asset_eligibility(
        category=target,
        reporting_role=reporting_role,
        consolidation_approach=consolidation_approach,
        asset_control_holder=asset_control_holder,
        already_in_scope_1_or_2=already_in_scope_1_or_2,
        lease_type=lease_type,
    )
    if not screening.get("eligible"):
        return _fail(
            screening.get("error") or "Leased asset is not eligible for verified Category 8/13",
            status=screening.get("outcome") or "ineligible",
            screening=screening,
            category=target,
        )

    if parse_period_month(period) is None:
        return _fail("period must be YYYY-MM")
    asset = _text(asset_id)
    if not asset:
        return _fail("asset_id is required")
    asset_kind = _text(asset_type) or "unspecified"
    geo = _text(country)
    if not geo:
        return _fail("country/location is required")

    prorate = lease_month_fraction(period=period, lease_start=lease_start, lease_end=lease_end)
    if not prorate.get("ok"):
        return prorate
    lease_fraction = Decimal(str(prorate["fraction"]))
    days_active = int(prorate.get("days_active") or 0)
    if lease_fraction <= 0 or days_active <= 0:
        return _fail(
            "Lease does not overlap the reporting month; no Category 8/13 emissions for this period.",
            status="no_overlap",
            screening=screening,
        )

    quantity_out: float
    unit_out: str
    factor_meta: Dict[str, Any]
    emissions_kg: Decimal
    scale_meta: Dict[str, Any]

    if method_key == "average_data":
        return _fail(
            "Average-data leased-asset intensity factors are not mounted. "
            "Use fuel, electricity, heat/steam, refrigerant, or documented allocation.",
            status="missing_factor",
            screening=screening,
            category=target,
        )

    if method_key == "documented_allocation":
        scale_meta = documented_allocation_scale(
            period=period,
            source_period=source_period,
            activity_data_basis=activity_data_basis,
            lease_fraction=lease_fraction,
            days_active=days_active,
        )
    else:
        # Estimated refrigerant rates are annual-style longer-period totals by default.
        inferred_basis = activity_data_basis
        if not inferred_basis and method_key == "refrigerant_leakage":
            if _decimal(leakage_kg) is not None:
                inferred_basis = "actual_consumption"
            elif _decimal(charge_kg) is not None and _decimal(leakage_rate_percent) is not None:
                inferred_basis = "longer_period_total"
        scale_meta = resolve_quantity_scale(
            activity_data_basis=inferred_basis,
            lease_fraction=lease_fraction,
        )
    if not scale_meta.get("ok"):
        return {**scale_meta, "screening": screening, "category": target}
    scale = Decimal(str(scale_meta["scale"]))
    data_basis = scale_meta["basis"]

    if method_key == "fuel_combustion":
        sheets = _stationary_factor_sheets(db)
        if not sheets:
            return _fail(
                "EPA stationary combustion factor sheets are unavailable for leased fuel method.",
                status="missing_factor",
                screening=screening,
            )
        qty = _decimal(quantity)
        if qty is None or qty < 0:
            return _fail("fuel quantity must be a non-negative number")
        adjusted = qty * scale
        result = calculate_stationary_combustion(
            fuel=str(fuel or ""),
            quantity=adjusted,
            unit=str(unit or ""),
            sheets=sheets,
            category=fuel_category,
        )
        if not result.get("success"):
            return _fail(
                result.get("error") or "Fuel combustion calculation failed",
                status="missing_factor" if "factor" in _norm(result.get("error")) else "error",
                screening=screening,
                review_required=result.get("review_required"),
            )
        kg = _decimal(result.get("total_kg_co2e"))
        if kg is None:
            return _fail("Fuel combustion produced no emissions", screening=screening)
        emissions_kg = kg
        quantity_out = float(adjusted)
        unit_out = str(result.get("unit") or unit or "")
        source = result.get("factor_source") or {}
        # End-use combustion only: fuel_epa_1/2/3. Never WTT / Cat 3 upstream.
        factor_meta = {
            "method": "fuel_combustion",
            "dataset_code": source.get("dataset_code") or "epa_stationary_combustion",
            "publisher": source.get("publisher") or "EPA",
            "factor_row_id": source.get("factor_row_id"),
            "dataset_id": source.get("dataset_id"),
            "source_document": (
                "EPA Emission Factors Hub — stationary combustion (end-use CO2/CH4/N2O). "
                "Not well-to-tank / upstream fuel factors."
            ),
            "boundary": "leased_asset_fuel_combustion",
            "emissions_boundary": "end_use_combustion",
            "excludes_wtt": True,
            "gwp_version": source.get("gwp_version") or "AR5",
            "factor_unit": unit_out,
            "not_scope1_inventory": True,
        }

    elif method_key == "purchased_electricity":
        qty = _decimal(quantity)
        if qty is None:
            return _fail("electricity quantity is required")
        result = calculate_uk_location_electricity(
            db,
            country=geo,
            quantity=qty * scale,
            unit=str(unit or "kWh"),
            period=period,
            grid_region=str(grid_region or "national"),
        )
        if not result.get("ok"):
            return _fail(
                result.get("error") or "Purchased electricity factor unavailable",
                status=result.get("status") or "missing_factor",
                screening=screening,
                category=target,
            )
        kg = _decimal(result.get("total_kg_co2e") or result.get("emissions_kg"))
        if kg is None:
            return _fail("Electricity calculation produced no emissions", screening=screening)
        emissions_kg = kg
        quantity_out = float(qty * scale)
        unit_out = str(result.get("unit") or unit or "kWh")
        provenance = result.get("factor") or {}
        factor_meta = {
            "method": "purchased_electricity",
            "factor_value": float(provenance["value"]) if provenance.get("value") is not None else None,
            "factor_unit": provenance.get("unit") or "kg CO2e/kWh",
            "factor_row_id": provenance.get("factor_row_id"),
            "dataset_id": provenance.get("dataset_id"),
            "dataset_code": provenance.get("dataset_code"),
            "publisher": provenance.get("publisher") or "DESNZ",
            "source_document": provenance.get("source_document")
            or "Verified location-based electricity generation factor",
            "boundary": provenance.get("boundary") or "electricity_generated",
            "reporting_year": int(period[:4]),
            "country": geo,
            "grid_region": str(grid_region or "national"),
            "not_scope2_inventory": True,
        }

    elif method_key == "purchased_heat_steam":
        qty = _decimal(quantity)
        if qty is None:
            return _fail("heat/steam quantity is required")
        form = _text(energy_form) or "purchased_heat"
        result = calculate_uk_purchased_heat_steam(
            db,
            country=geo,
            energy_form=form,
            quantity=qty * scale,
            unit=str(unit or "kWh"),
            period=period,
        )
        if not result.get("ok"):
            return _fail(
                result.get("error") or "Purchased heat/steam factor unavailable",
                status=result.get("status") or "missing_factor",
                screening=screening,
                category=target,
            )
        kg = _decimal(result.get("total_kg_co2e") or result.get("emissions_kg"))
        if kg is None:
            return _fail("Heat/steam calculation produced no emissions", screening=screening)
        emissions_kg = kg
        quantity_out = float(qty * scale)
        unit_out = str(result.get("unit") or unit or "kWh")
        provenance = result.get("factor") or {}
        factor_meta = {
            "method": "purchased_heat_steam",
            "factor_row_id": provenance.get("factor_row_id"),
            "dataset_id": provenance.get("dataset_id"),
            "dataset_code": provenance.get("dataset_code"),
            "factor_value": float(provenance["value"]) if provenance.get("value") is not None else None,
            "factor_unit": provenance.get("unit") or "kg CO2e/kWh",
            "publisher": provenance.get("publisher") or "DESNZ",
            "source_document": provenance.get("source_document") or "Verified purchased heat/steam factor",
            "boundary": provenance.get("boundary") or "purchased_heat_steam",
            "not_scope2_inventory": True,
        }

    elif method_key == "refrigerant_leakage":
        sheets = load_refrigerant_factor_sheets(db)
        if not sheets:
            return _fail(
                "EPA refrigerant factor sheets are unavailable.",
                status="missing_factor",
                screening=screening,
            )
        leak = _decimal(leakage_kg)
        charge = _decimal(charge_kg)
        rate = _decimal(leakage_rate_percent)
        if leak is not None:
            refrig_method = "leakage_record"
            result = calculate_refrigerant_leakage(
                method=refrig_method,
                gas=refrigerant_gas,
                sheets=sheets,
                leakage_kg=float(leak * scale),
                equipment_type=equipment_type,
            )
            quantity_out = float(leak * scale)
        elif charge is not None and rate is not None:
            # Estimated annual leakage rate: scale the rate by the quantity scale
            # (actual monthly rate uses scale=1; annual longer-period uses lease fraction).
            refrig_method = "estimated_leakage"
            result = calculate_refrigerant_leakage(
                method=refrig_method,
                gas=refrigerant_gas,
                sheets=sheets,
                charge_kg=float(charge),
                leakage_rate_percent=float(rate * scale),
                equipment_type=equipment_type,
            )
            quantity_out = float(charge)
        else:
            return _fail(
                "refrigerant_leakage requires leakage_kg, or charge_kg with leakage_rate_percent"
            )
        if not result.get("success"):
            return _fail(
                result.get("error") or "Refrigerant calculation failed",
                status="missing_factor" if "factor" in _norm(result.get("error")) else "error",
                screening=screening,
            )
        kg = _decimal(result.get("emissions_kg_co2e") or result.get("total_kg_co2e"))
        if kg is None:
            return _fail("Refrigerant calculation produced no emissions", screening=screening)
        emissions_kg = kg
        unit_out = "kg"
        factor_meta = {
            "method": "refrigerant_leakage",
            "publisher": "EPA/IPCC",
            "dataset_code": result.get("dataset_code") or "epa_refrigerant",
            "source_document": result.get("factor_provenance")
            or "EPA refrigerant leakage factors (leased-asset boundary)",
            "boundary": "leased_asset_refrigerant",
            "factor_row_id": result.get("factor_row_id"),
            "dataset_id": result.get("dataset_id"),
            "factor_value": float(result["gwp"]) if result.get("gwp") is not None else None,
            "factor_unit": "kg CO2e / kg refrigerant",
            "not_scope1_inventory": True,
        }

    elif method_key == "documented_allocation":
        doc = _text(source_document)
        if not doc:
            return _fail(
                "documented_allocation requires source_document describing the verified "
                "lessor/lessee-specific emissions source and organizational boundary."
            )
        documented = _decimal(documented_emissions_kg)
        alloc = _decimal(allocation_percent)
        if documented is None or documented < 0:
            return _fail("documented_emissions_kg must be a non-negative number")
        if alloc is None or alloc <= 0 or alloc > 100:
            return _fail("allocation_percent must be in (0, 100]")
        emissions_kg = documented * (alloc / Decimal("100")) * scale
        quantity_out = float(documented)
        unit_out = "kg CO2e documented"
        factor_meta = {
            "method": "documented_allocation",
            "factor_value": float(alloc / Decimal("100")),
            "factor_unit": "allocation_fraction",
            "source_document": doc,
            "source_period": scale_meta.get("source_period") or _text(source_period),
            "publisher": "counterparty_documented",
            "boundary": "leased_asset_documented_allocation",
            "dataset_id": None,
            "factor_row_id": None,
            "not_invented_emission_factor": True,
        }

    else:
        return _fail(f"Unsupported method '{method_key}'")

    inputs = {
        "ghg_protocol_category": target,
        "method": method_key,
        "period": period,
        "reporting_role": screening["reporting_role"],
        "consolidation_approach": screening["consolidation_approach"],
        "asset_control_holder": screening["asset_control_holder"],
        "already_in_scope_1_or_2": screening["already_in_scope_1_or_2"],
        "lease_type": screening.get("lease_type"),
        "lease_start": _text(lease_start) or None,
        "lease_end": _text(lease_end) or None,
        "activity_data_basis": data_basis,
        "quantity_scale": float(scale),
        "lease_month_fraction": float(lease_fraction),
        "days_active": days_active,
        "source_period": scale_meta.get("source_period") or (_text(source_period) or None),
        "asset_type": asset_kind,
        "asset_id": asset,
        "country": geo,
        "grid_region": _text(grid_region) or "national",
        "energy_form": _text(energy_form) or None,
        "fuel": _text(fuel) or None,
        "fuel_category": _text(fuel_category) or None,
        "refrigerant_gas": _text(refrigerant_gas) or None,
        "quantity": quantity_out,
        "unit": unit_out,
        "allocation_percent": float(_decimal(allocation_percent)) if _decimal(allocation_percent) is not None else None,
        "scope1_2_emissions_excluded": True,
        "screening_outcome": screening.get("outcome"),
    }

    factor = {
        "factor_value": factor_meta.get("factor_value"),
        "factor_unit": factor_meta.get("factor_unit"),
        "factor_row_id": factor_meta.get("factor_row_id"),
        "dataset_id": factor_meta.get("dataset_id"),
        "dataset_code": factor_meta.get("dataset_code"),
        "publisher": factor_meta.get("publisher"),
        "source_document": factor_meta.get("source_document"),
        "source_period": factor_meta.get("source_period"),
        "boundary": factor_meta.get("boundary"),
        "emissions_boundary": factor_meta.get("emissions_boundary"),
        "excludes_wtt": factor_meta.get("excludes_wtt"),
        "gwp_version": factor_meta.get("gwp_version"),
        "method": method_key,
        "country": geo,
        "reporting_year": int(period[:4]),
    }

    ghg_number = 8 if target == CATEGORY_8 else 13
    out = _ok_calc(
        emissions_kg=float(emissions_kg),
        period=period,
        category=target,
        method=f"category_{ghg_number}_{method_key}",
        quantity=quantity_out,
        unit=unit_out,
        inputs=inputs,
        factor=factor,
        extra={
            "status": "ok",
            "screening": screening,
            "accounting": {
                "version": ACCOUNTING_VERSION,
                "scope3_category": ghg_number,
                "boundary": factor_meta.get("boundary"),
                "excludes_scope1_2_totals": True,
                "activity_data_basis": data_basis,
                "lease_proration_applied": bool(scale_meta.get("lease_proration_applied")),
            },
        },
    )
    out["total_kg_co2e"] = _quantize(emissions_kg)
    out["total_t_co2e"] = _quantize(emissions_kg / _TONNE)
    out["emissions_tco2e"] = out["total_t_co2e"]
    out["save_allowed"] = True
    return out
