"""
Category 3 Activity A — Upstream (WTT) fuels (DESNZ 2026).

Quantity × WTT-only factor = kg CO2e. Scope 1 combustion factors are never used.
Geography is United Kingdom only. Gross vs Net CV is never inferred.
"""

from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from ..factor_models import FactorDataset, FactorRow
from ..ghg_models import EmissionActivity
from .scope3_period import parse_period_month
from .scope3_verified_calc import ACCOUNTING_VERSION, _ok_calc

CATEGORY = "fuel_energy_activities"
ACTIVITY_A = "A"
BOUNDARY = "wtt_fuels"
FACTOR_CATEGORY = "fuel_energy_wtt_fuels"
METHOD = "category3_a_wtt_fuels"

# Canonical DESNZ Level-3 names prepared in SQL 011 (65 fuel/unit pairs).
DESNZ_WTT_FUELS = (
    "Burning oil",
    "Butane",
    "CNG",
    "Coal (domestic)",
    "Coal (industrial)",
    "Coking coal",
    "Diesel (100% mineral diesel)",
    "Diesel (average biofuel blend)",
    "Fuel oil",
    "Gas oil",
    "LNG",
    "LPG",
    "Natural gas",
    "Natural gas (100% mineral blend)",
    "Petrol (100% mineral petrol)",
    "Petrol (average biofuel blend)",
    "Propane",
)

# Explicit 1:1 aliases only. Ambiguous EPA names are listed separately and rejected.
FUEL_ALIASES: Dict[str, str] = {
    "natural gas": "Natural gas",
    "lpg": "LPG",
    "liquefied petroleum gases": "LPG",
    "liquefied petroleum gases (lpg)": "LPG",
    "cng": "CNG",
    "compressed natural gas": "CNG",
    "compressed natural gas (cng)": "CNG",
    "lng": "LNG",
    "liquefied natural gas": "LNG",
    "liquefied natural gas (lng)": "LNG",
    "propane": "Propane",
    "butane": "Butane",
    "gas oil": "Gas oil",
    "fuel oil": "Fuel oil",
    "burning oil": "Burning oil",
    "coking coal": "Coking coal",
    "coal (industrial)": "Coal (industrial)",
    "coal (domestic)": "Coal (domestic)",
    "diesel (average biofuel blend)": "Diesel (average biofuel blend)",
    "diesel (100% mineral diesel)": "Diesel (100% mineral diesel)",
    "petrol (average biofuel blend)": "Petrol (average biofuel blend)",
    "petrol (100% mineral petrol)": "Petrol (100% mineral petrol)",
    "natural gas (100% mineral blend)": "Natural gas (100% mineral blend)",
}

# EPA / common names that match more than one DESNZ L3 fuel — never auto-map.
AMBIGUOUS_FUELS: Dict[str, str] = {
    "diesel fuel": "Ambiguous: choose 'Diesel (average biofuel blend)' or 'Diesel (100% mineral diesel)'.",
    "diesel": "Ambiguous: choose 'Diesel (average biofuel blend)' or 'Diesel (100% mineral diesel)'.",
    "motor gasoline": "Ambiguous: choose 'Petrol (average biofuel blend)' or 'Petrol (100% mineral petrol)'.",
    "gasoline": "Ambiguous: choose 'Petrol (average biofuel blend)' or 'Petrol (100% mineral petrol)'.",
    "petrol": "Ambiguous: choose 'Petrol (average biofuel blend)' or 'Petrol (100% mineral petrol)'.",
    "distillate fuel oil no. 2": "Ambiguous: choose 'Gas oil' or an explicit diesel DESNZ name.",
    "distillate fuel oil no 2": "Ambiguous: choose 'Gas oil' or an explicit diesel DESNZ name.",
    "anthracite": "No single DESNZ WTT coal alias; choose Coal (industrial), Coal (domestic), or Coking coal.",
    "mixed (industrial sector)": "No DESNZ WTT mapping for mixed industrial coal.",
    "wood and wood residuals": "Bioenergy WTT not imported for Activity A.",
    "peat": "No DESNZ WTT peat factor in the prepared 011 set.",
    "municipal solid waste": "No DESNZ WTT MSW factor in the prepared 011 set.",
    "biodiesel (100%)": "Bioenergy WTT not imported for Activity A.",
    "ethanol (100%)": "Bioenergy WTT not imported for Activity A.",
    "b20": "Blend WTT not imported; ambiguous vs average biofuel diesel.",
    "e85": "Blend WTT not imported; ambiguous vs average biofuel petrol.",
}

UNSUPPORTED_UNITS = {
    "mmbtu",
    "mbtu",
    "btu",
    "gallon",
    "gallons",
    "gal",
    "scf",
    "ccf",
    "mcf",
    "mmscf",
    "mile",
    "miles",
    "km",
    "kilometre",
    "kilometer",
    "short ton",
    "short tons",
    "us ton",
}

_TONNE = Decimal("1000")
_QUANT = Decimal("0.00000001")
_MATCH = Decimal("0.00001")
UK_NAMES = {"uk", "u.k.", "united kingdom", "great britain", "britain", "gb"}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().split())


def _norm(value: Any) -> str:
    return _text(value).lower().replace(".", "")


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


def _same(left: Decimal, right: Decimal) -> bool:
    return left.quantize(_MATCH) == right.quantize(_MATCH)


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
        "category": CATEGORY,
        "ghg_protocol_activity": ACTIVITY_A,
    }
    out.update(extra)
    return out


def _missing(error: str, **extra: Any) -> Dict[str, Any]:
    return _fail(error, status="missing_factor", **extra)


def _year_attr(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool):
        year = value
    else:
        text = _text(value)
        if len(text) != 4 or not text.isdigit():
            return None
        year = int(text)
    if year < 1990 or year > 2200:
        return None
    return year


def _country_kind(country: str) -> str:
    key = _norm(country)
    if key in UK_NAMES:
        return "uk"
    if any(
        token in key
        for token in (
            "pakistan",
            "emirates",
            "dubai",
            "uae",
            "united states",
            "usa",
        )
    ):
        return "blocked"
    return "other"


def normalize_desnz_fuel(fuel: Any) -> Dict[str, Any]:
    raw = _text(fuel)
    if not raw:
        return _fail("fuel_type is required for Activity A")
    key = _norm(raw)
    if key in AMBIGUOUS_FUELS:
        return _fail(AMBIGUOUS_FUELS[key], status="ambiguous_fuel", fuel=raw)
    # Exact canonical match (case-insensitive)
    for name in DESNZ_WTT_FUELS:
        if _norm(name) == key:
            return {"ok": True, "desnz_fuel": name, "source_fuel": raw}
    if key in FUEL_ALIASES:
        return {"ok": True, "desnz_fuel": FUEL_ALIASES[key], "source_fuel": raw}
    return _fail(
        f"No explicit DESNZ WTT mapping for fuel '{raw}'. "
        "Use an exact DESNZ Level-3 name from the 2026 WTT-fuels set.",
        status="unsupported_fuel",
        fuel=raw,
    )


def normalize_activity_unit(unit: Any) -> Dict[str, Any]:
    """
    Normalize to a DESNZ activity_uom. Never invent Gross/Net CV.
    Plain 'kWh' / 'MWh' without CV qualifier is rejected.
    """
    raw = _text(unit)
    if not raw:
        return _fail("unit is required for Activity A")
    compact = _norm(raw).replace(" ", "")
    if compact in UNSUPPORTED_UNITS or any(u in compact for u in ("mmbtu", "gallon", "scf", "mile")):
        return _fail(
            f"Unit '{raw}' is not compatible with DESNZ WTT fuel factors and is not converted.",
            status="unsupported_unit",
            unit=raw,
        )
    # CV-qualified energy
    if "kwh" in compact or "kilowatthour" in compact:
        if "gross" in compact:
            return {"ok": True, "activity_uom": "kWh (Gross CV)", "display_unit": "kWh (Gross CV)"}
        if "net" in compact:
            return {"ok": True, "activity_uom": "kWh (Net CV)", "display_unit": "kWh (Net CV)"}
        return _fail(
            "kWh requires an explicit Gross CV or Net CV qualifier. "
            "Calorific value is not inferred.",
            status="calorific_value_required",
            unit=raw,
        )
    if compact in {"litres", "liter", "liters", "l"}:
        return {"ok": True, "activity_uom": "litres", "display_unit": "litres"}
    if compact in {"tonnes", "tonne", "metricton", "metrictons", "t"}:
        return {"ok": True, "activity_uom": "tonnes", "display_unit": "tonnes"}
    if compact in {
        "cubicmetres",
        "cubicmeters",
        "cubicmetre",
        "cubicmeter",
        "m3",
        "m³",
    }:
        return {"ok": True, "activity_uom": "cubic metres", "display_unit": "cubic metres"}
    if compact in {"kg", "kilogram", "kilograms"}:
        return _fail(
            "kg is not in the prepared DESNZ 2026 Activity A priority unit set for these fuels.",
            status="unsupported_unit",
            unit=raw,
        )
    return _fail(
        f"Unit '{raw}' does not match a DESNZ WTT activity unit "
        "(litres, tonnes, cubic metres, kWh (Gross CV), kWh (Net CV)).",
        status="unsupported_unit",
        unit=raw,
    )


def map_fuel_and_unit(*, fuel_type: Any, unit: Any) -> Dict[str, Any]:
    fuel = normalize_desnz_fuel(fuel_type)
    if not fuel.get("ok"):
        return fuel
    uom = normalize_activity_unit(unit)
    if not uom.get("ok"):
        return uom
    # Natural gas cubic metres only on natural gas family
    if uom["activity_uom"] == "cubic metres" and fuel["desnz_fuel"] not in {
        "Natural gas",
        "Natural gas (100% mineral blend)",
    }:
        return _fail(
            f"cubic metres is not a prepared WTT unit for '{fuel['desnz_fuel']}'.",
            status="unsupported_unit",
        )
    return {
        "ok": True,
        "desnz_fuel": fuel["desnz_fuel"],
        "source_fuel": fuel["source_fuel"],
        "activity_uom": uom["activity_uom"],
        "display_unit": uom["display_unit"],
    }


def linkage_client_entry_id(
    *,
    linked_scope1_activity_id: str,
    desnz_fuel: str,
    activity_uom: str,
    period: str,
) -> str:
    return f"cat3-a-link:{linked_scope1_activity_id}:{desnz_fuel}:{activity_uom}:{period}"


def _row_pairs(db: Session) -> Sequence[Tuple[FactorRow, FactorDataset]]:
    return (
        db.query(FactorRow, FactorDataset)
        .join(FactorDataset, FactorDataset.id == FactorRow.dataset_id)
        .all()
    )


def _covers_year(dataset: FactorDataset, year: int) -> bool:
    if dataset.effective_from is not None and year < dataset.effective_from.year:
        return False
    if dataset.effective_to is not None and year > dataset.effective_to.year:
        return False
    return True


def _unit_matches(row: FactorRow, activity_uom: str) -> Optional[Decimal]:
    attrs = row.attributes or {}
    row_uom = _norm(attrs.get("activity_uom") or "")
    want = _norm(activity_uom)
    if row_uom and row_uom == want:
        return _decimal(row.kg_co2e)
    # Fall back to factor unit suffix after kg CO2e/
    unit = _norm(row.unit).replace(" ", "")
    suffix = want.replace(" ", "")
    if unit in {f"kgco2e/{suffix}", f"kgco2eper{suffix}"}:
        return _decimal(row.kg_co2e)
    return None


def resolve_wtt_fuel_factor(
    db: Session,
    *,
    desnz_fuel: str,
    activity_uom: str,
    country: str,
    reporting_year: int,
) -> Dict[str, Any]:
    kind = _country_kind(country)
    if not _text(country):
        return _missing("Fuel geography / country is required.")
    if kind == "blocked":
        return _missing(
            "UK DESNZ WTT fuel factors must not be applied to Pakistan, UAE, or US "
            f"operations (requested country: {_text(country)})."
        )
    if kind != "uk":
        return _missing(
            f"No verified Category 3 Activity A WTT fuel factor is available for "
            f"country '{_text(country)}'. Only United Kingdom is supported."
        )
    if reporting_year != 2026:
        return _missing(
            f"No DESNZ Category 3 WTT-fuels edition is confirmed for reporting year "
            f"{reporting_year}. Install/use the 2026 WTT fuel rows (SQL 011)."
        )

    candidates: List[Tuple[FactorRow, FactorDataset, Decimal]] = []
    soft: List[str] = []
    for row, dataset in _row_pairs(db):
        if not dataset.is_active or not _covers_year(dataset, reporting_year):
            continue
        if _norm(row.category) != _norm(FACTOR_CATEGORY):
            continue
        attrs = row.attributes or {}
        if _norm(attrs.get("verification")) != "verified":
            continue
        if _norm(attrs.get("boundary")) != _norm(BOUNDARY):
            continue
        tagged = _norm(attrs.get("scope3_activity"))
        if tagged and tagged != "a":
            continue
        publisher = _norm(dataset.publisher)
        if "desnz" not in publisher and "energy security" not in publisher:
            soft.append("non-DESNZ publisher skipped")
            continue
        if _year_attr(attrs.get("reporting_year")) != reporting_year:
            continue
        if _norm(attrs.get("country")) not in UK_NAMES and "united kingdom" not in _norm(
            attrs.get("country")
        ):
            continue
        fuel_name = _text(attrs.get("fuel_or_energy") or attrs.get("desnz_level3") or "")
        if _norm(fuel_name) != _norm(desnz_fuel):
            # Also accept label containing the fuel
            if _norm(desnz_fuel) not in _norm(row.label):
                continue
            if _norm(fuel_name) and _norm(fuel_name) != _norm(desnz_fuel):
                continue
        factor = _unit_matches(row, activity_uom)
        if factor is None:
            soft.append("unit mismatch")
            continue
        candidates.append((row, dataset, factor))

    if not candidates:
        detail = soft[0] if soft else "no matching verified row"
        return _missing(
            "Category 3 Activity A factor unavailable: verified DESNZ 2026 WTT-fuels "
            f"rows are not mounted for '{desnz_fuel}' / '{activity_uom}'. ({detail})",
            desnz_fuel=desnz_fuel,
            activity_uom=activity_uom,
        )
    if len(candidates) > 1:
        return _fail(
            "Ambiguous Category 3 Activity A WTT fuel factors matched. "
            "Resolve duplicate factor rows before calculating.",
            status="ambiguous_factor",
            match_count=len(candidates),
        )

    row, dataset, factor = candidates[0]
    attrs = row.attributes or {}
    return {
        "ok": True,
        "factor": {
            "factor_value": float(factor),
            "factor_unit": f"kg CO2e/{activity_uom}",
            "factor_row_id": str(row.id),
            "dataset_id": str(dataset.id),
            "dataset_code": dataset.code,
            "publisher": dataset.publisher,
            "label": row.label,
            "boundary": BOUNDARY,
            "flat_file_id": attrs.get("flat_file_id"),
            "source_document": attrs.get("source_document"),
            "reporting_year": reporting_year,
            "publication_year": _year_attr(attrs.get("publication_year")),
            "country": "United Kingdom",
            "gas_coverage": attrs.get("gas_coverage")
            or "CO2, CH4, and N2O, reported as kg CO2e",
            "scope3_activity": ACTIVITY_A,
            "fuel_or_energy": desnz_fuel,
            "activity_uom": activity_uom,
            "geography": "United Kingdom",
            "not_for_scope1_combustion": True,
        },
    }


def _load_linked_scope1(
    db: Session,
    *,
    organization_id: Optional[uuid.UUID],
    linked_scope1_activity_id: Optional[str],
    assessment_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    if not linked_scope1_activity_id:
        return {"ok": True, "linked": None}
    try:
        activity_uuid = uuid.UUID(str(linked_scope1_activity_id))
    except (ValueError, TypeError):
        return _fail("linked_scope1_activity_id must be a UUID")
    if organization_id is None:
        return _fail("Organization context is required to link a Scope 1 activity")
    row = db.query(EmissionActivity).filter(EmissionActivity.id == activity_uuid).first()
    if row is None:
        return _fail("Linked Scope 1 activity was not found")
    if row.organization_id != organization_id:
        return _fail(
            "Linked Scope 1 activity belongs to a different organization and was rejected"
        )
    if assessment_id is not None and row.assessment_id != assessment_id:
        return _fail(
            "Linked Scope 1 activity belongs to a different assessment and was rejected"
        )
    if int(row.scope or 0) != 1:
        return _fail("Linked activity must be Scope 1 stationary or mobile combustion")
    if _norm(row.category) not in {"stationary_combustion", "mobile_combustion"}:
        return _fail(
            "Linked Scope 1 activity must be stationary_combustion or mobile_combustion"
        )

    raw = row.raw or {}
    meta = raw.get("activity_meta") or {}
    inputs = raw.get("inputs") or {}
    period = _text(meta.get("period") or inputs.get("period"))
    if parse_period_month(period) is None:
        return _fail(
            "Linked Scope 1 activity has no valid reporting period (YYYY-MM) to derive"
        )

    if _norm(row.category) == "stationary_combustion":
        fuel = _text(inputs.get("fuel"))
        quantity = inputs.get("quantity", row.quantity)
        unit = _text(inputs.get("unit") or row.unit)
    else:
        fuel = _text(inputs.get("fuel") or inputs.get("fuel_type"))
        quantity = inputs.get("fuel_quantity", row.quantity)
        unit = _text(inputs.get("fuel_unit") or row.unit)

    if not fuel:
        return _fail("Linked Scope 1 activity has no fuel name to derive")
    if quantity is None:
        return _fail("Linked Scope 1 activity has no quantity to derive")

    mapped = map_fuel_and_unit(fuel_type=fuel, unit=unit)
    if not mapped.get("ok"):
        # Preserve mapping failure details for linked EPA fuels/units.
        return mapped

    return {
        "ok": True,
        "linked": {
            "id": str(row.id),
            "assessment_id": str(row.assessment_id),
            "organization_id": str(row.organization_id),
            "category": row.category,
            "source_fuel": fuel,
            "desnz_fuel": mapped["desnz_fuel"],
            "quantity": float(quantity),
            "unit": mapped["display_unit"],
            "activity_uom": mapped["activity_uom"],
            "period": period,
            "country": "United Kingdom",
            "emissions_tco2e_ignored": True,
        },
    }


def find_existing_activity_a_linkage(
    db: Session,
    *,
    organization_id: uuid.UUID,
    linked_scope1_activity_id: str,
    desnz_fuel: str,
    activity_uom: str,
    period: str,
    exclude_activity_id: Optional[uuid.UUID] = None,
) -> Optional[EmissionActivity]:
    rows = (
        db.query(EmissionActivity)
        .filter(
            EmissionActivity.organization_id == organization_id,
            EmissionActivity.scope == 3,
            EmissionActivity.category == CATEGORY,
            EmissionActivity.legacy_source == ACCOUNTING_VERSION,
        )
        .all()
    )
    for row in rows:
        if exclude_activity_id is not None and row.id == exclude_activity_id:
            continue
        inputs = (row.raw or {}).get("inputs") or {}
        if (
            _text(inputs.get("linked_scope1_activity_id")) == _text(linked_scope1_activity_id)
            and _norm(inputs.get("desnz_fuel")) == _norm(desnz_fuel)
            and _norm(inputs.get("activity_uom")) == _norm(activity_uom)
            and _text(inputs.get("period")) == _text(period)
            and _norm(inputs.get("ghg_protocol_activity")) == "a"
        ):
            return row
    return None


def calculate_category3_activity_a(
    db: Optional[Session] = None,
    *,
    fuel_type: Optional[str] = None,
    quantity: Optional[float] = None,
    unit: Optional[str] = None,
    period: Optional[str] = None,
    country: Optional[str] = None,
    linked_scope1_activity_id: Optional[str] = None,
    organization_id: Optional[uuid.UUID] = None,
    assessment_id: Optional[uuid.UUID] = None,
    client_emissions: Optional[float] = None,
    client_factor: Optional[float] = None,
    **_: Any,
) -> Dict[str, Any]:
    """Server-authoritative Activity A: quantity × WTT-only DESNZ factor."""
    _ = client_emissions, client_factor

    linked_meta = None
    if linked_scope1_activity_id:
        if db is None:
            return _fail("Database session required to validate linked Scope 1 activity")
        linked = _load_linked_scope1(
            db,
            organization_id=organization_id,
            linked_scope1_activity_id=linked_scope1_activity_id,
            assessment_id=assessment_id,
        )
        if not linked.get("ok"):
            return linked
        linked_meta = linked["linked"]
        assert linked_meta is not None
        # Reject conflicting manual overrides.
        if fuel_type and _norm(fuel_type) not in {
            _norm(linked_meta["source_fuel"]),
            _norm(linked_meta["desnz_fuel"]),
        }:
            return _fail(
                "fuel_type must match the linked Scope 1 fuel when a source record is linked"
            )
        if quantity is not None and _decimal(quantity) is not None:
            if not _same(Decimal(str(quantity)), Decimal(str(linked_meta["quantity"]))):
                return _fail(
                    "quantity must match the linked Scope 1 activity when a source record is linked"
                )
        if unit and _norm(unit) not in {
            _norm(linked_meta["unit"]),
            _norm(linked_meta["activity_uom"]),
        }:
            # Allow only exact mapped unit forms.
            check = normalize_activity_unit(unit)
            if not check.get("ok") or check["activity_uom"] != linked_meta["activity_uom"]:
                return _fail(
                    "unit must match the linked Scope 1 activity when a source record is linked"
                )
        if period and _text(period) != _text(linked_meta["period"]):
            return _fail(
                f"period {period} does not match linked Scope 1 period {linked_meta['period']}"
            )
        fuel_type = linked_meta["desnz_fuel"]
        quantity = linked_meta["quantity"]
        unit = linked_meta["activity_uom"]
        period = linked_meta["period"]
        country = linked_meta["country"]

    mapped = map_fuel_and_unit(fuel_type=fuel_type, unit=unit)
    if not mapped.get("ok"):
        return mapped

    amount = _decimal(quantity)
    if amount is None or amount < 0:
        return _fail("quantity must be a non-negative number")
    if parse_period_month(period) is None:
        return _fail("period must be YYYY-MM matching a valid calendar month")
    assert period is not None
    reporting_year = int(period[:4])
    geo = country or "United Kingdom"

    if db is None:
        return _missing(
            "Category 3 Activity A unavailable: factor database session is required."
        )

    resolved = resolve_wtt_fuel_factor(
        db,
        desnz_fuel=mapped["desnz_fuel"],
        activity_uom=mapped["activity_uom"],
        country=geo,
        reporting_year=reporting_year,
    )
    if not resolved.get("ok"):
        return resolved

    factor = resolved["factor"]
    emissions_kg = amount * Decimal(str(factor["factor_value"]))
    inputs = {
        "ghg_protocol_activity": ACTIVITY_A,
        "fuel_type": mapped["source_fuel"],
        "desnz_fuel": mapped["desnz_fuel"],
        "activity_uom": mapped["activity_uom"],
        "factor_boundary": BOUNDARY,
        "component_label": f"WTT fuels — {mapped['desnz_fuel']}",
        "quantity": float(amount),
        "unit": mapped["display_unit"],
        "period": period,
        "country": "United Kingdom",
        "linked_scope1_activity_id": linked_scope1_activity_id,
        "linkage_key": (
            linkage_client_entry_id(
                linked_scope1_activity_id=str(linked_scope1_activity_id),
                desnz_fuel=mapped["desnz_fuel"],
                activity_uom=mapped["activity_uom"],
                period=period,
            )
            if linked_scope1_activity_id
            else None
        ),
        "scope1_combustion_emissions_excluded": True,
    }
    result = _ok_calc(
        emissions_kg=float(emissions_kg),
        period=period,
        category=CATEGORY,
        method=METHOD,
        quantity=float(amount),
        unit=mapped["display_unit"],
        inputs=inputs,
        factor=factor,
        extra={
            "status": "ok",
            "ghg_protocol_activity": ACTIVITY_A,
            "factor_boundary": BOUNDARY,
            "component_label": inputs["component_label"],
            "accounting": {
                "version": ACCOUNTING_VERSION,
                "boundary": BOUNDARY,
                "scope3_category": 3,
                "ghg_protocol_activity": ACTIVITY_A,
                "excludes_scope1_combustion": True,
                "wtt_only": True,
            },
            "linked_scope1": linked_meta,
        },
    )
    result["total_kg_co2e"] = _quantize(emissions_kg)
    result["total_t_co2e"] = _quantize(emissions_kg / _TONNE)
    result["emissions_tco2e"] = result["total_t_co2e"]
    return result


def supported_activity_a_catalog() -> Dict[str, Any]:
    """Documentation helper for supported/unsupported mappings."""
    return {
        "desnz_fuels": list(DESNZ_WTT_FUELS),
        "explicit_aliases": dict(FUEL_ALIASES),
        "ambiguous_rejected": dict(AMBIGUOUS_FUELS),
        "supported_units": [
            "litres",
            "tonnes",
            "cubic metres",
            "kWh (Gross CV)",
            "kWh (Net CV)",
        ],
        "unsupported_units": sorted(UNSUPPORTED_UNITS),
        "geography": "United Kingdom",
        "reporting_year": 2026,
        "factor_dependency": "SQL 011 (fuel_energy_wtt_fuels) must be installed",
    }
