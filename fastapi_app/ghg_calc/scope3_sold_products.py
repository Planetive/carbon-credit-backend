"""
Verified Scope 3 Categories 10 & 11 — processing and use of sold products.

Category 10: downstream processing of intermediate products only.
Category 11: use-phase of final products; lifetime emissions of products sold
in the reporting period are attributed to that period (GHG Protocol Cat 11).

Does not invent factors, reuse UAE/Pakistan placeholders, or copy Scope 1/2 totals.
"""

from __future__ import annotations

import uuid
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
from .scope3_period import parse_period_month
from .scope3_verified_calc import ACCOUNTING_VERSION, _ok_calc
from .stationary_combustion import calculate_stationary_combustion

CATEGORY_10 = "processing_sold_products"
CATEGORY_11 = "use_of_sold_products"

CAT10_METHODS = {
    "processing_fuel",
    "processing_electricity",
    "processing_heat_steam",
    "average_data",
}
CAT11_METHODS = {
    "fuel_combustion_use",
    "electricity_use_lifetime",
    "refrigerant_leakage_use",
    "documented_use_phase",
    "average_data",
}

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


def normalize_sold_products_category(value: Any) -> Optional[str]:
    key = _norm(value)
    if key in {"10", "processing", "processing_sold", "processing_sold_products"}:
        return CATEGORY_10
    if key in {"11", "use", "use_sold", "use_of_sold_products"}:
        return CATEGORY_11
    return None


def normalize_product_classification(value: Any) -> Optional[str]:
    key = _norm(value)
    if key in {"intermediate", "intermediate_product", "semi_finished"}:
        return "intermediate"
    if key in {"final", "final_product", "finished", "end_product"}:
        return "final"
    return None


def normalize_use_phase(value: Any) -> Optional[str]:
    key = _norm(value)
    if key in {"direct", "direct_use", "direct_use_phase"}:
        return "direct"
    if key in {"indirect", "indirect_use", "indirect_use_phase"}:
        return "indirect"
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


def screen_sold_products_eligibility(
    *,
    category: str,
    product_classification: Any,
    already_in_scope_1_or_2: Any = "no",
    already_in_other_scope3: Any = "no",
    processing_activity: Any = None,
    use_phase_type: Any = None,
) -> Dict[str, Any]:
    target = normalize_sold_products_category(category)
    if target is None:
        return {
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "ineligible",
            "error": "category must be processing_sold_products (10) or use_of_sold_products (11)",
        }

    classification = normalize_product_classification(product_classification)
    already12 = _norm(already_in_scope_1_or_2) or "no"
    if already12 in {"true", "1"}:
        already12 = "yes"
    if already12 in {"false", "0"}:
        already12 = "no"
    already_other = _norm(already_in_other_scope3) or "no"
    if already_other in {"true", "1"}:
        already_other = "yes"
    if already_other in {"false", "0"}:
        already_other = "no"

    if classification is None:
        return {
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "needs_review",
            "error": "product_classification must be intermediate or final",
            "category": target,
        }

    base = {
        "ok": True,
        "category": target,
        "ghg_number": 10 if target == CATEGORY_10 else 11,
        "product_classification": classification,
        "already_in_scope_1_or_2": already12,
        "already_in_other_scope3": already_other,
    }

    if already12 == "yes":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "scope_1_or_2",
            "error": (
                "These emissions are already included in Scope 1 or 2 and must not be "
                "counted again in Category 10 or 11."
            ),
        }
    if already12 == "unknown":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "needs_review",
            "error": "Whether emissions are already in Scope 1/2 is unknown; verified saving is blocked.",
        }
    if already_other == "yes":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "double_count",
            "error": (
                "These emissions are already counted in another Scope 3 category "
                "(for example leased assets or fuel-energy activities)."
            ),
        }

    if target == CATEGORY_10:
        if classification != "intermediate":
            return {
                **base,
                "ok": False,
                "eligible": False,
                "save_allowed": False,
                "outcome": "classification_mismatch",
                "error": (
                    "Category 10 applies only to intermediate products sold for further "
                    "processing. Final products belong in Category 11 (use of sold products)."
                ),
            }
        activity = _text(processing_activity)
        if not activity:
            return {
                **base,
                "ok": False,
                "eligible": False,
                "save_allowed": False,
                "outcome": "needs_review",
                "error": (
                    "processing_activity is required. Do not assume all sold intermediate "
                    "products undergo the same downstream processing."
                ),
            }
        return {
            **base,
            "eligible": True,
            "save_allowed": True,
            "outcome": "eligible",
            "error": None,
            "processing_activity": activity,
            "explanation": (
                f"Eligible for Category 10: intermediate product with explicit "
                f"processing activity '{activity}'."
            ),
        }

    # Category 11 — use-phase emissions (not downstream processing).
    # Final products: direct or indirect use-phase.
    # Qualifying intermediate products (e.g. fuels, feedstocks): direct use-phase only.
    # Intermediate products sold only for further processing remain Category 10.
    phase = normalize_use_phase(use_phase_type)
    if phase is None:
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "needs_review",
            "error": "use_phase_type must be direct or indirect",
        }

    if classification == "intermediate" and phase != "direct":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "classification_mismatch",
            "error": (
                "Intermediate products enter Category 11 only when they have direct "
                "use-phase emissions (for example fuels or feedstocks combusted or "
                "released in use). Indirect use-phase requires final products. "
                "Intermediate products sold for further processing belong in Category 10."
            ),
            "use_phase_type": phase,
        }

    if classification not in {"final", "intermediate"}:
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "classification_mismatch",
            "error": "product_classification must be intermediate or final",
        }

    explanation = (
        f"Eligible for Category 11 ({phase} use-phase) for {classification} products."
        if classification == "final"
        else (
            "Eligible for Category 11 direct use-phase for a qualifying intermediate "
            "product (for example fuel or feedstock). Processing emissions stay in Category 10."
        )
    )
    return {
        **base,
        "eligible": True,
        "save_allowed": True,
        "outcome": "eligible",
        "error": None,
        "use_phase_type": phase,
        "explanation": explanation,
    }


def linkage_client_entry_id(
    *,
    category: str,
    product_id: str,
    method: str,
    period: str,
) -> str:
    return f"cat10-11-link:{category}:{product_id}:{method}:{period}"


def find_existing_sold_products_linkage(
    db: Session,
    *,
    organization_id: uuid.UUID,
    category: str,
    product_id: str,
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
            _text(inputs.get("product_id")) == _text(product_id)
            and _norm(inputs.get("method")) == _norm(method)
            and _text(inputs.get("period")) == _text(period)
        ):
            return row
    return None


def calculate_verified_sold_products(
    db: Session,
    *,
    category: str,
    method: str,
    period: str,
    product_classification: Any,
    product_name: Any,
    product_id: Any,
    country: Any,
    quantity_sold: Any = None,
    quantity_unit: Any = None,
    processing_activity: Any = None,
    use_phase_type: Any = None,
    already_in_scope_1_or_2: Any = "no",
    already_in_other_scope3: Any = "no",
    grid_region: Any = "national",
    energy_form: Any = "purchased_heat",
    fuel: Any = None,
    fuel_category: Any = None,
    energy_quantity: Any = None,
    energy_unit: Any = None,
    lifetime_years: Any = None,
    annual_energy_quantity: Any = None,
    refrigerant_gas: Any = None,
    leakage_kg_per_unit_lifetime: Any = None,
    documented_emissions_kg: Any = None,
    source_document: Any = None,
    emissions: Any = None,
    emission_factor: Any = None,
    **_: Any,
) -> Dict[str, Any]:
    del emissions, emission_factor

    target = normalize_sold_products_category(category)
    if target is None:
        return _fail("category must be processing_sold_products or use_of_sold_products")

    method_key = _norm(method)
    allowed = CAT10_METHODS if target == CATEGORY_10 else CAT11_METHODS
    if method_key not in allowed:
        return _fail(f"Unsupported method '{method}' for {target}")

    screening = screen_sold_products_eligibility(
        category=target,
        product_classification=product_classification,
        already_in_scope_1_or_2=already_in_scope_1_or_2,
        already_in_other_scope3=already_in_other_scope3,
        processing_activity=processing_activity,
        use_phase_type=use_phase_type,
    )
    if not screening.get("eligible"):
        return _fail(
            screening.get("error") or "Not eligible for verified Category 10/11",
            status=screening.get("outcome") or "ineligible",
            screening=screening,
            category=target,
        )

    if parse_period_month(period) is None:
        return _fail("period must be YYYY-MM")
    product = _text(product_id)
    if not product:
        return _fail("product_id is required")
    name = _text(product_name) or product
    geo = _text(country)
    if not geo:
        return _fail("country/location is required")

    if method_key == "average_data":
        return _fail(
            "Average-data sold-product intensity factors are not mounted. "
            "Use activity-based fuel, electricity, heat/steam, refrigerant, or documented methods.",
            status="missing_factor",
            screening=screening,
            category=target,
        )

    sold_qty = _decimal(quantity_sold)
    if sold_qty is None or sold_qty < 0:
        return _fail("quantity_sold must be a non-negative number")
    sold_unit = _text(quantity_unit) or "units"

    quantity_out: float
    unit_out: str
    factor_meta: Dict[str, Any]
    emissions_kg: Decimal
    lifetime_note: Optional[str] = None

    if method_key in {"processing_fuel", "fuel_combustion_use"}:
        sheets = _stationary_factor_sheets(db)
        if not sheets:
            return _fail(
                "EPA stationary combustion factor sheets are unavailable.",
                status="missing_factor",
                screening=screening,
            )
        qty = _decimal(energy_quantity)
        if qty is None or qty < 0:
            return _fail("energy_quantity (fuel quantity) is required")
        # For fuels sold (Cat 11 direct): energy_quantity is total fuel sold/combusted for
        # products sold in the period — attributed wholly to the sale period.
        result = calculate_stationary_combustion(
            fuel=str(fuel or ""),
            quantity=qty,
            unit=str(energy_unit or ""),
            sheets=sheets,
            category=fuel_category,
        )
        if not result.get("success"):
            return _fail(
                result.get("error") or "Fuel combustion calculation failed",
                status="missing_factor" if "factor" in _norm(result.get("error")) else "error",
                screening=screening,
            )
        kg = _decimal(result.get("total_kg_co2e"))
        if kg is None:
            return _fail("Fuel combustion produced no emissions", screening=screening)
        emissions_kg = kg
        quantity_out = float(qty)
        unit_out = str(result.get("unit") or energy_unit or "")
        source = result.get("factor_source") or {}
        # End-use combustion only: fuel_epa_1/2/3 stationary sheets. Never WTT / Cat 3 upstream.
        factor_meta = {
            "method": method_key,
            "dataset_code": source.get("dataset_code") or "epa_stationary_combustion",
            "publisher": source.get("publisher") or "EPA",
            "factor_row_id": source.get("factor_row_id"),
            "dataset_id": source.get("dataset_id"),
            "source_document": (
                "EPA Emission Factors Hub — stationary combustion (end-use CO2/CH4/N2O). "
                "Not well-to-tank / upstream fuel factors."
            ),
            "boundary": "sold_product_fuel_combustion",
            "emissions_boundary": "end_use_combustion",
            "excludes_wtt": True,
            "gwp_version": source.get("gwp_version") or "AR5",
            "not_scope1_inventory": True,
        }
        if target == CATEGORY_11:
            lifetime_note = (
                "End-use combustion of fuels/products sold in the reporting period is attributed "
                "to that period (GHG Protocol Cat 11). Factors are EPA stationary combustion, "
                "not DESNZ/EPA well-to-tank upstream factors."
            )

    elif method_key in {"processing_electricity", "electricity_use_lifetime"}:
        if method_key == "electricity_use_lifetime":
            years = _decimal(lifetime_years)
            annual = _decimal(annual_energy_quantity)
            if years is None or years <= 0:
                return _fail("lifetime_years must be > 0 for electricity use-phase lifetime method")
            if annual is None or annual < 0:
                return _fail("annual_energy_quantity (kWh per unit per year) is required")
            # Lifetime kWh for all units sold in the reporting period.
            total_kwh = sold_qty * annual * years
            lifetime_note = (
                "Category 11 lifetime electricity use of products sold in the reporting period "
                "is attributed in full to that period (GHG Protocol), not only the sale month's usage."
            )
            display_unit = "kWh lifetime"
        else:
            total_energy = _decimal(energy_quantity)
            if total_energy is None or total_energy < 0:
                return _fail("energy_quantity (processing electricity) is required")
            total_kwh = total_energy
            display_unit = str(energy_unit or "kWh")

        result = calculate_uk_location_electricity(
            db,
            country=geo,
            quantity=total_kwh,
            unit="kWh" if method_key == "electricity_use_lifetime" else str(energy_unit or "kWh"),
            period=period,
            grid_region=str(grid_region or "national"),
        )
        if not result.get("ok"):
            return _fail(
                result.get("error") or "Electricity factor unavailable",
                status=result.get("status") or "missing_factor",
                screening=screening,
                category=target,
            )
        kg = _decimal(result.get("total_kg_co2e"))
        if kg is None:
            return _fail("Electricity calculation produced no emissions", screening=screening)
        emissions_kg = kg
        quantity_out = float(total_kwh)
        unit_out = display_unit
        provenance = result.get("factor") or {}
        factor_meta = {
            "method": method_key,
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

    elif method_key == "processing_heat_steam":
        qty = _decimal(energy_quantity)
        if qty is None or qty < 0:
            return _fail("energy_quantity (heat/steam) is required")
        result = calculate_uk_purchased_heat_steam(
            db,
            country=geo,
            energy_form=str(energy_form or "purchased_heat"),
            quantity=qty,
            unit=str(energy_unit or "kWh"),
            period=period,
        )
        if not result.get("ok"):
            return _fail(
                result.get("error") or "Purchased heat/steam factor unavailable",
                status=result.get("status") or "missing_factor",
                screening=screening,
                category=target,
            )
        kg = _decimal(result.get("total_kg_co2e"))
        if kg is None:
            return _fail("Heat/steam calculation produced no emissions", screening=screening)
        emissions_kg = kg
        quantity_out = float(qty)
        unit_out = str(result.get("unit") or energy_unit or "kWh")
        provenance = result.get("factor") or {}
        factor_meta = {
            "method": method_key,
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

    elif method_key == "refrigerant_leakage_use":
        if screening.get("use_phase_type") != "direct":
            return _fail(
                "refrigerant_leakage_use is a direct use-phase method. Set use_phase_type=direct."
            )
        sheets = load_refrigerant_factor_sheets(db)
        if not sheets:
            return _fail(
                "EPA refrigerant factor sheets are unavailable.",
                status="missing_factor",
                screening=screening,
            )
        leak_per = _decimal(leakage_kg_per_unit_lifetime)
        if leak_per is None or leak_per < 0:
            return _fail("leakage_kg_per_unit_lifetime is required")
        total_leak = sold_qty * leak_per
        result = calculate_refrigerant_leakage(
            method="leakage_record",
            gas=refrigerant_gas,
            sheets=sheets,
            leakage_kg=float(total_leak),
        )
        if not result.get("success"):
            return _fail(
                result.get("error") or "Refrigerant calculation failed",
                status="missing_factor" if "factor" in _norm(result.get("error")) else "error",
                screening=screening,
            )
        kg = _decimal(result.get("emissions_kg_co2e"))
        if kg is None:
            return _fail("Refrigerant calculation produced no emissions", screening=screening)
        emissions_kg = kg
        quantity_out = float(total_leak)
        unit_out = "kg refrigerant lifetime"
        lifetime_note = (
            "Expected lifetime refrigerant leakage of products sold in the reporting period "
            "is attributed to that period."
        )
        factor_meta = {
            "method": method_key,
            "publisher": "EPA/IPCC",
            "dataset_code": result.get("dataset_code") or "epa_refrigerant",
            "source_document": result.get("factor_provenance")
            or "EPA refrigerant factors (sold-product use-phase)",
            "boundary": "sold_product_refrigerant_use",
            "factor_row_id": result.get("factor_row_id"),
            "dataset_id": result.get("dataset_id"),
            "factor_value": float(result["gwp"]) if result.get("gwp") is not None else None,
            "factor_unit": "kg CO2e / kg refrigerant",
            "not_scope1_inventory": True,
        }

    elif method_key == "documented_use_phase":
        doc = _text(source_document)
        if not doc:
            return _fail(
                "documented_use_phase requires source_document for the verified use-phase "
                "emissions evidence and boundary."
            )
        documented = _decimal(documented_emissions_kg)
        if documented is None or documented < 0:
            return _fail("documented_emissions_kg must be a non-negative number")
        emissions_kg = documented
        quantity_out = float(documented)
        unit_out = "kg CO2e documented lifetime"
        lifetime_note = (
            "Documented lifetime use-phase emissions for products sold in the reporting "
            "period are attributed to that period."
        )
        factor_meta = {
            "method": method_key,
            "factor_value": 1.0,
            "factor_unit": "documented_kg_co2e",
            "source_document": doc,
            "publisher": "counterparty_documented",
            "boundary": "sold_product_documented_use_phase",
            "dataset_id": None,
            "factor_row_id": None,
            "not_invented_emission_factor": True,
        }

    else:
        return _fail(f"Unsupported method '{method_key}'")

    # Method/use-phase consistency for Cat 11 electricity
    if target == CATEGORY_11 and method_key == "electricity_use_lifetime":
        if screening.get("use_phase_type") != "indirect":
            return _fail(
                "electricity_use_lifetime is an indirect use-phase method. Set use_phase_type=indirect."
            )
    if target == CATEGORY_11 and method_key == "fuel_combustion_use":
        if screening.get("use_phase_type") != "direct":
            return _fail(
                "fuel_combustion_use is a direct use-phase method. Set use_phase_type=direct."
            )

    inputs = {
        "ghg_protocol_category": target,
        "method": method_key,
        "period": period,
        "product_classification": screening["product_classification"],
        "product_name": name,
        "product_id": product,
        "quantity_sold": float(sold_qty),
        "quantity_unit": sold_unit,
        "processing_activity": screening.get("processing_activity"),
        "use_phase_type": screening.get("use_phase_type"),
        "country": geo,
        "grid_region": _text(grid_region) or "national",
        "lifetime_years": float(_decimal(lifetime_years)) if _decimal(lifetime_years) is not None else None,
        "annual_energy_quantity": float(_decimal(annual_energy_quantity))
        if _decimal(annual_energy_quantity) is not None
        else None,
        "energy_quantity": float(_decimal(energy_quantity)) if _decimal(energy_quantity) is not None else None,
        "energy_unit": _text(energy_unit) or None,
        "fuel": _text(fuel) or None,
        "scope1_2_emissions_excluded": True,
        "other_scope3_excluded": True,
        "lifetime_attribution": lifetime_note,
        "screening_outcome": screening.get("outcome"),
        "quantity": quantity_out,
        "unit": unit_out,
    }

    factor = {
        "factor_value": factor_meta.get("factor_value"),
        "factor_unit": factor_meta.get("factor_unit"),
        "factor_row_id": factor_meta.get("factor_row_id"),
        "dataset_id": factor_meta.get("dataset_id"),
        "dataset_code": factor_meta.get("dataset_code"),
        "publisher": factor_meta.get("publisher"),
        "source_document": factor_meta.get("source_document"),
        "boundary": factor_meta.get("boundary"),
        "emissions_boundary": factor_meta.get("emissions_boundary"),
        "excludes_wtt": factor_meta.get("excludes_wtt"),
        "gwp_version": factor_meta.get("gwp_version"),
        "method": method_key,
        "country": geo,
        "reporting_year": int(period[:4]),
    }

    ghg_number = 10 if target == CATEGORY_10 else 11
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
                "lifetime_emissions_attributed_to_sale_period": bool(lifetime_note),
                "lifetime_note": lifetime_note,
            },
        },
    )
    out["total_kg_co2e"] = _quantize(emissions_kg)
    out["total_t_co2e"] = _quantize(emissions_kg / _TONNE)
    out["emissions_tco2e"] = out["total_t_co2e"]
    out["save_allowed"] = True
    return out
