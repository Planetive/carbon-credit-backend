"""
Category 3 — Fuel- and Energy-Related Activities (UK Activities A, B and C).

Activity A (WTT fuels) is implemented in scope3_category3_activity_a.py.
Activity D is not implemented.

Boundary rules (DESNZ 2026 / GHG Protocol Cat 3):
- Activity A uses only WTT-fuels factor rows (SQL 011).
- Activity B uses only upstream WTT factor rows (generation WTT, heat WTT,
  and optional WTT of T&D / heat-distribution losses).
- Activity C uses only direct T&D / distribution-loss factor rows.
- Scope 1 combustion and Scope 2 generation factors are never used.
- WTT of T&D is not added into Activity C (avoids double-counting with direct losses).
- Non-UK geographies refuse rather than applying UK factors.

Until review-only SQL 009/010/011 is installed, factor resolution returns missing_factor.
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
METHOD_PREFIX = "category3"

ACTIVITY_A = "A"
ACTIVITY_B = "B"
ACTIVITY_C = "C"

ENERGY_ELECTRICITY = "electricity"
ENERGY_DISTRICT_HEAT = "district_heat_steam"
ENERGY_ONSITE_HEAT = "onsite_heat_steam"

BOUNDARY_WTT_ELEC_GEN = "wtt_electricity_generation"
BOUNDARY_WTT_ELEC_TD = "wtt_electricity_td"
BOUNDARY_WTT_HEAT = "wtt_heat_steam"
BOUNDARY_WTT_HEAT_DIST = "wtt_heat_distribution"
BOUNDARY_TD = "transmission_and_distribution"

FACTOR_CATEGORIES = {
    BOUNDARY_WTT_ELEC_GEN: "fuel_energy_wtt_electricity",
    BOUNDARY_WTT_ELEC_TD: "fuel_energy_wtt_electricity",
    BOUNDARY_WTT_HEAT: "fuel_energy_wtt_heat",
    BOUNDARY_WTT_HEAT_DIST: "fuel_energy_wtt_heat",
    BOUNDARY_TD: "fuel_energy_td_losses",
}

# Official DESNZ 2026 kg CO2e/kWh acceptance checks (not fallbacks).
EXPECTED_KG = {
    (BOUNDARY_WTT_ELEC_GEN, ENERGY_ELECTRICITY): Decimal("0.03682"),
    (BOUNDARY_WTT_ELEC_TD, ENERGY_ELECTRICITY): Decimal("0.00359"),
    (BOUNDARY_TD, ENERGY_ELECTRICITY): Decimal("0.01299"),
    (BOUNDARY_WTT_HEAT, ENERGY_ONSITE_HEAT): Decimal("0.03341"),
    (BOUNDARY_WTT_HEAT, ENERGY_DISTRICT_HEAT): Decimal("0.03341"),
    (BOUNDARY_WTT_HEAT_DIST, ENERGY_DISTRICT_HEAT): Decimal("0.00176"),
    (BOUNDARY_TD, ENERGY_DISTRICT_HEAT): Decimal("0.00945"),
}

FLAT_FILE_IDS = {
    (BOUNDARY_WTT_ELEC_GEN, ENERGY_ELECTRICITY): "15_917_4000_5_1",
    (BOUNDARY_WTT_ELEC_TD, ENERGY_ELECTRICITY): "15_918_4000_5_1",
    (BOUNDARY_TD, ENERGY_ELECTRICITY): "13_402_4000_5_1",
    (BOUNDARY_WTT_HEAT, ENERGY_ONSITE_HEAT): "16_919_4002_5_1",
    (BOUNDARY_WTT_HEAT, ENERGY_DISTRICT_HEAT): "16_919_4003_5_1",
    (BOUNDARY_WTT_HEAT_DIST, ENERGY_DISTRICT_HEAT): "16_920_4004_5_1",
    (BOUNDARY_TD, ENERGY_DISTRICT_HEAT): "13_403_4004_5_1",
}

UK_NAMES = {"uk", "u.k.", "united kingdom", "great britain", "britain", "gb"}
UK_GRIDS = {"national", "uk", "united kingdom", "great britain", "gb", "electricity: uk"}
NON_UK_BLOCK = {
    "pakistan",
    "pk",
    "uae",
    "u.a.e.",
    "united arab emirates",
    "dubai",
    "us",
    "u.s.",
    "usa",
    "united states",
    "united states of america",
}

_TONNE = Decimal("1000")
_QUANT = Decimal("0.00000001")
_MATCH = Decimal("0.00001")
_KWH_PER_MWH = Decimal("1000")

ALLOWED: Dict[Tuple[str, str], Tuple[str, ...]] = {
    (ACTIVITY_B, ENERGY_ELECTRICITY): (BOUNDARY_WTT_ELEC_GEN, BOUNDARY_WTT_ELEC_TD),
    (ACTIVITY_C, ENERGY_ELECTRICITY): (BOUNDARY_TD,),
    (ACTIVITY_B, ENERGY_DISTRICT_HEAT): (BOUNDARY_WTT_HEAT, BOUNDARY_WTT_HEAT_DIST),
    (ACTIVITY_C, ENERGY_DISTRICT_HEAT): (BOUNDARY_TD,),
    (ACTIVITY_B, ENERGY_ONSITE_HEAT): (BOUNDARY_WTT_HEAT,),
}

DEFAULT_BOUNDARY: Dict[Tuple[str, str], str] = {
    (ACTIVITY_B, ENERGY_ELECTRICITY): BOUNDARY_WTT_ELEC_GEN,
    (ACTIVITY_C, ENERGY_ELECTRICITY): BOUNDARY_TD,
    (ACTIVITY_B, ENERGY_DISTRICT_HEAT): BOUNDARY_WTT_HEAT,
    (ACTIVITY_C, ENERGY_DISTRICT_HEAT): BOUNDARY_TD,
    (ACTIVITY_B, ENERGY_ONSITE_HEAT): BOUNDARY_WTT_HEAT,
}

# Full additive Cat 3 packages (GHG Protocol B+C; DESNZ boundaries kept separate).
# WTT-of-losses stays under Activity B; direct losses under Activity C — never merged.
COMPLETE_COMPONENT_SET: Dict[str, Tuple[Tuple[str, str], ...]] = {
    ENERGY_ELECTRICITY: (
        (ACTIVITY_B, BOUNDARY_WTT_ELEC_GEN),
        (ACTIVITY_B, BOUNDARY_WTT_ELEC_TD),
        (ACTIVITY_C, BOUNDARY_TD),
    ),
    ENERGY_DISTRICT_HEAT: (
        (ACTIVITY_B, BOUNDARY_WTT_HEAT),
        (ACTIVITY_B, BOUNDARY_WTT_HEAT_DIST),
        (ACTIVITY_C, BOUNDARY_TD),
    ),
    ENERGY_ONSITE_HEAT: ((ACTIVITY_B, BOUNDARY_WTT_HEAT),),
}

COMPONENT_LABELS = {
    BOUNDARY_WTT_ELEC_GEN: "WTT electricity generation",
    BOUNDARY_WTT_ELEC_TD: "WTT of electricity T&D",
    BOUNDARY_TD: "Direct T&D / distribution losses",
    BOUNDARY_WTT_HEAT: "WTT heat and steam",
    BOUNDARY_WTT_HEAT_DIST: "WTT of heat distribution",
}

CATEGORY3_REQUIRED_DATASETS = (
    {
        "code": "desnz_ghg_conversion_factors_2026",
        "purpose": "DESNZ 2026 Category 3 WTT fuels / electricity / heat and T&D (SQL 009/010/011)",
        "required_fields": (
            "fuel_energy_wtt_fuels / fuel_energy_wtt_electricity / fuel_energy_wtt_heat / fuel_energy_td_losses",
            "reporting_year=2026",
            "country=United Kingdom",
            "boundary matching Activity A, B or C",
        ),
    },
)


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
    }
    out.update(extra)
    return out


def _missing(error: str, **extra: Any) -> Dict[str, Any]:
    return _fail(error, status="missing_factor", **extra)


def normalize_activity(value: Any) -> Optional[str]:
    key = _norm(value).upper().replace("ACTIVITY", "").strip()
    if key in {ACTIVITY_B, ACTIVITY_C}:
        return key
    if key in {"A", "D"}:
        return key
    return None


def normalize_energy_type(value: Any) -> Optional[str]:
    key = _norm(value).replace("-", "_").replace(" ", "_")
    aliases = {
        "electricity": ENERGY_ELECTRICITY,
        "purchased_electricity": ENERGY_ELECTRICITY,
        "uk_electricity": ENERGY_ELECTRICITY,
        "district_heat": ENERGY_DISTRICT_HEAT,
        "district_heat_steam": ENERGY_DISTRICT_HEAT,
        "purchased_heat": ENERGY_DISTRICT_HEAT,
        "purchased_steam": ENERGY_DISTRICT_HEAT,
        "heat_steam": ENERGY_DISTRICT_HEAT,
        "onsite_heat": ENERGY_ONSITE_HEAT,
        "onsite_heat_steam": ENERGY_ONSITE_HEAT,
        "onsite_steam": ENERGY_ONSITE_HEAT,
    }
    return aliases.get(key)


def normalize_boundary(value: Any) -> Optional[str]:
    key = _norm(value).replace("-", "_").replace(" ", "_")
    aliases = {
        "wtt_electricity_generation": BOUNDARY_WTT_ELEC_GEN,
        "wtt_generation": BOUNDARY_WTT_ELEC_GEN,
        "wtt_uk_electricity_generation": BOUNDARY_WTT_ELEC_GEN,
        "wtt_electricity_td": BOUNDARY_WTT_ELEC_TD,
        "wtt_td": BOUNDARY_WTT_ELEC_TD,
        "wtt_of_td": BOUNDARY_WTT_ELEC_TD,
        "wtt_heat_steam": BOUNDARY_WTT_HEAT,
        "wtt_heat": BOUNDARY_WTT_HEAT,
        "wtt_heat_distribution": BOUNDARY_WTT_HEAT_DIST,
        "wtt_district_heat_distribution": BOUNDARY_WTT_HEAT_DIST,
        "transmission_and_distribution": BOUNDARY_TD,
        "td_losses": BOUNDARY_TD,
        "t_and_d": BOUNDARY_TD,
        "distribution_losses": BOUNDARY_TD,
    }
    return aliases.get(key)


def resolve_boundary(
    *,
    activity: str,
    energy_type: str,
    factor_boundary: Optional[str],
) -> Dict[str, Any]:
    allowed = ALLOWED.get((activity, energy_type))
    if not allowed:
        if activity == ACTIVITY_C and energy_type == ENERGY_ONSITE_HEAT:
            return _fail(
                "Onsite heat and steam has no Category 3 Activity C transmission/"
                "distribution factor. Use Activity B (WTT heat) only."
            )
        return _fail(
            f"Category 3 Activity {activity} does not support energy type '{energy_type}'."
        )
    if factor_boundary:
        boundary = normalize_boundary(factor_boundary)
        if boundary is None:
            return _fail(f"Unknown factor boundary '{factor_boundary}'.")
        if boundary not in allowed:
            return _fail(
                f"Factor boundary '{boundary}' is not allowed for Activity {activity} "
                f"and energy type '{energy_type}'. Allowed: {', '.join(allowed)}."
            )
        return {"ok": True, "boundary": boundary, "allowed": allowed}
    return {
        "ok": True,
        "boundary": DEFAULT_BOUNDARY[(activity, energy_type)],
        "allowed": allowed,
    }


def quantity_to_kwh(quantity: Any, unit: Any) -> Dict[str, Any]:
    amount = _decimal(quantity)
    if amount is None or amount < 0:
        return _fail("quantity must be a non-negative number")
    unit_key = _norm(unit).replace(" ", "")
    if unit_key in {"kwh", "kw·h", "kilowatthour", "kilowatthours"}:
        kwh = amount
        display_unit = "kWh"
    elif unit_key in {"mwh", "mw·h", "megawatthour", "megawatthours"}:
        kwh = amount * _KWH_PER_MWH
        display_unit = "MWh"
    else:
        return _fail(
            "unit must be kWh or MWh for Category 3 Activities B and C. "
            "Unsupported units are not converted."
        )
    return {"ok": True, "kwh": kwh, "quantity": amount, "unit": display_unit}


def _country_kind(country: str) -> str:
    key = _norm(country)
    if key in UK_NAMES:
        return "uk"
    if key in NON_UK_BLOCK or any(token in key for token in ("pakistan", "emirates", "dubai", "united states")):
        return "blocked"
    return "other"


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


def _unit_kg_co2e_per_kwh(row: FactorRow) -> Optional[Decimal]:
    compact = _norm(row.unit).replace(" ", "")
    if compact in {"kgco2e/kwh", "kgco2eperkwh"}:
        return _decimal(row.kg_co2e)
    if compact in {"tco2e/mwh", "tco2epermwh"}:
        return _decimal(row.kg_co2e)
    return None


def _energy_tokens(energy_type: str) -> Tuple[str, ...]:
    if energy_type == ENERGY_ELECTRICITY:
        return ("electricity", "electricity: uk")
    if energy_type == ENERGY_DISTRICT_HEAT:
        return ("district heat", "district heat and steam")
    return ("onsite heat", "onsite heat and steam")


def _row_matches_energy(row: FactorRow, energy_type: str, boundary: str) -> bool:
    attrs = row.attributes or {}
    blob = " ".join(
        _norm(v)
        for v in (
            row.label,
            attrs.get("fuel_or_energy"),
            attrs.get("desnz_level2"),
            attrs.get("desnz_level3"),
        )
    )
    tokens = _energy_tokens(energy_type)
    if energy_type == ENERGY_ELECTRICITY:
        if "heat" in blob and "electricity" not in blob:
            return False
        return any(token in blob for token in tokens) or "electricity" in blob
    if energy_type == ENERGY_DISTRICT_HEAT:
        if boundary == BOUNDARY_TD:
            return "district" in blob or "distribution" in blob
        if boundary == BOUNDARY_WTT_HEAT_DIST:
            return "distribution" in blob or "district" in blob
        return "district" in blob and "onsite" not in blob
    # onsite
    return "onsite" in blob and "district" not in blob


def _rejected_source(row: FactorRow, dataset: FactorDataset) -> Optional[str]:
    attrs = row.attributes or {}
    identity = " ".join(
        _norm(v)
        for v in (
            dataset.publisher,
            dataset.code,
            dataset.title,
            row.label,
            attrs.get("source_document"),
            attrs.get("boundary"),
        )
    )
    if any(token in identity for token in ("ember", "igcep", "lifecycle", "life cycle")):
        return "Lifecycle or placeholder electricity intensities are not Category 3 DESNZ factors."
    if _norm(row.category) in {"purchased_electricity", "purchased_heat_steam"}:
        return "Scope 2 generation/purchased-energy factors cannot be used for Category 3."
    if _norm(attrs.get("not_for_scope2_generation")) in {"false", "0", "no"}:
        # Prefer rows that declare Cat 3 exclusivity when present.
        pass
    boundary = _norm(attrs.get("boundary"))
    if boundary in {"electricity_generated", "generation", "generation_only"}:
        return "Electricity generation is Scope 2 and was not used for Category 3."
    return None


def resolve_category3_factor(
    db: Session,
    *,
    activity: str,
    energy_type: str,
    boundary: str,
    country: str,
    grid_region: str,
    reporting_year: int,
) -> Dict[str, Any]:
    kind = _country_kind(country)
    region = _text(grid_region or "national")
    if not _text(country):
        return _missing("Energy supply country is required.")
    if kind == "blocked":
        return _missing(
            "UK DESNZ Category 3 factors must not be applied to Pakistan, UAE, or US "
            f"operations (requested country: {_text(country)}).",
            country=_text(country),
        )
    if kind != "uk":
        return _missing(
            f"No verified Category 3 Activity {activity} factor is available for "
            f"country '{_text(country)}'. Only United Kingdom is supported for B/C.",
            country=_text(country),
        )
    if _norm(region) not in UK_GRIDS:
        return _missing(
            "The DESNZ national Category 3 factors apply to the UK national grid. "
            f"No verified factor is stored for grid region {_text(region)}."
        )
    if reporting_year != 2026:
        return _missing(
            f"No DESNZ Category 3 edition is confirmed for reporting year {reporting_year}. "
            "Install/use the 2026 WTT/T&D factor rows."
        )

    expected_category = FACTOR_CATEGORIES[boundary]
    expected_value = EXPECTED_KG.get((boundary, energy_type))
    expected_flat = FLAT_FILE_IDS.get((boundary, energy_type))

    candidates: List[Tuple[FactorRow, FactorDataset, Decimal]] = []
    soft_failures: List[str] = []
    for row, dataset in _row_pairs(db):
        if not dataset.is_active:
            continue
        if not _covers_year(dataset, reporting_year):
            continue
        if _norm(row.category) != _norm(expected_category):
            continue
        attrs = row.attributes or {}
        if _norm(attrs.get("verification")) != "verified":
            soft_failures.append("unverified row skipped")
            continue
        if _norm(attrs.get("boundary")) != _norm(boundary):
            continue
        tagged = _norm(attrs.get("scope3_activity"))
        if tagged in {"a", "b", "c", "d"} and tagged != _norm(activity):
            continue
        publisher = _norm(dataset.publisher)
        if "desnz" not in publisher and "energy security" not in publisher:
            soft_failures.append("non-DESNZ publisher skipped")
            continue
        if _year_attr(attrs.get("reporting_year")) != reporting_year:
            continue
        if _norm(attrs.get("country")) not in UK_NAMES and "united kingdom" not in _norm(
            attrs.get("country")
        ):
            continue
        if not _row_matches_energy(row, energy_type, boundary):
            continue
        rejected = _rejected_source(row, dataset)
        if rejected:
            soft_failures.append(rejected)
            continue
        factor = _unit_kg_co2e_per_kwh(row)
        if factor is None:
            soft_failures.append("unit is not kg CO2e/kWh")
            continue
        if expected_value is not None and not _same(factor, expected_value):
            soft_failures.append(
                f"stored value {factor} does not match DESNZ 2026 expected {expected_value}"
            )
            continue
        if expected_flat and _text(attrs.get("flat_file_id")) and _text(
            attrs.get("flat_file_id")
        ) != expected_flat:
            soft_failures.append("flat_file_id mismatch")
            continue
        candidates.append((row, dataset, factor))

    if not candidates:
        detail = soft_failures[0] if soft_failures else "no matching verified row"
        return _missing(
            "Category 3 factor unavailable: verified DESNZ 2026 WTT/T&D rows are not "
            f"mounted for Activity {activity} / {energy_type} / {boundary}. ({detail})",
            required_datasets=list(CATEGORY3_REQUIRED_DATASETS),
            activity=activity,
            energy_type=energy_type,
            factor_boundary=boundary,
        )
    if len(candidates) > 1:
        return _fail(
            "Ambiguous Category 3 factors matched the same boundary. "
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
            "factor_unit": "kg CO2e/kWh",
            "factor_row_id": str(row.id),
            "dataset_id": str(dataset.id),
            "dataset_code": dataset.code,
            "publisher": dataset.publisher,
            "label": row.label,
            "boundary": boundary,
            "flat_file_id": attrs.get("flat_file_id"),
            "source_document": attrs.get("source_document"),
            "reporting_year": reporting_year,
            "publication_year": _year_attr(attrs.get("publication_year")),
            "country": "United Kingdom",
            "grid_region": "national",
            "gas_coverage": attrs.get("gas_coverage") or "CO2, CH4, and N2O, reported as kg CO2e",
            "scope3_activity": activity,
            "energy_type": energy_type,
            "geography": "United Kingdom",
        },
    }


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


def linkage_client_entry_id(
    *,
    linked_scope2_activity_id: str,
    factor_boundary: str,
    period: str,
) -> str:
    """Stable identity: one Cat 3 component per Scope 2 source and period."""
    return f"cat3-link:{linked_scope2_activity_id}:{factor_boundary}:{period}"


def _energy_from_scope2_category(category: str) -> Optional[str]:
    key = _norm(category)
    if "electricity" in key:
        return ENERGY_ELECTRICITY
    if "heat" in key or "steam" in key:
        # Verified UK district heat is the supported purchased heat path.
        return ENERGY_DISTRICT_HEAT
    return None


def _load_linked_scope2(
    db: Session,
    *,
    organization_id: Optional[uuid.UUID],
    linked_scope2_activity_id: Optional[str],
    assessment_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    if not linked_scope2_activity_id:
        return {"ok": True, "linked": None}
    try:
        activity_uuid = uuid.UUID(str(linked_scope2_activity_id))
    except (ValueError, TypeError):
        return _fail("linked_scope2_activity_id must be a UUID")
    if organization_id is None:
        return _fail("Organization context is required to link a Scope 2 activity")
    row = (
        db.query(EmissionActivity)
        .filter(EmissionActivity.id == activity_uuid)
        .first()
    )
    if row is None:
        return _fail("Linked Scope 2 activity was not found")
    if row.organization_id != organization_id:
        return _fail(
            "Linked Scope 2 activity belongs to a different organization and was rejected"
        )
    if assessment_id is not None and row.assessment_id != assessment_id:
        return _fail(
            "Linked Scope 2 activity belongs to a different assessment and was rejected"
        )
    if int(row.scope or 0) != 2:
        return _fail("Linked activity must be Scope 2 purchased energy (not Scope 1/3)")
    if _norm(row.category) not in {
        "purchased_electricity",
        "purchased_heat_steam",
        "purchased_heat",
        "purchased_steam",
    }:
        return _fail(
            "Linked Scope 2 activity must be purchased electricity or purchased heat/steam"
        )
    raw = row.raw or {}
    meta = raw.get("activity_meta") or {}
    inputs = raw.get("inputs") or {}
    period = _text(meta.get("period") or inputs.get("period"))
    if parse_period_month(period) is None:
        return _fail(
            "Linked Scope 2 activity has no valid reporting period (YYYY-MM) to derive"
        )
    country = _text(
        meta.get("country")
        or inputs.get("country")
        or (raw.get("factor") or {}).get("country")
        or "United Kingdom"
    )
    grid_region = _text(
        meta.get("grid_region")
        or inputs.get("grid_region")
        or (raw.get("factor") or {}).get("grid_region")
        or "national"
    )
    energy = _energy_from_scope2_category(row.category)
    if energy is None:
        return _fail("Linked Scope 2 category cannot be mapped to a Category 3 energy type")
    if row.quantity is None:
        return _fail("Linked Scope 2 activity has no quantity to derive")
    # Never reuse Scope 2 emissions — quantity/unit/geography/period only.
    return {
        "ok": True,
        "linked": {
            "id": str(row.id),
            "assessment_id": str(row.assessment_id),
            "organization_id": str(row.organization_id),
            "category": row.category,
            "purchased_energy_type": energy,
            "quantity": float(row.quantity),
            "unit": row.unit,
            "period": period,
            "country": country,
            "grid_region": grid_region,
            "emissions_tco2e_ignored": True,
        },
    }


def find_existing_category3_linkage(
    db: Session,
    *,
    organization_id: uuid.UUID,
    linked_scope2_activity_id: str,
    factor_boundary: str,
    period: str,
    exclude_activity_id: Optional[uuid.UUID] = None,
) -> Optional[EmissionActivity]:
    """Enforce unique (Scope 2 source, Cat 3 component, period) within the org."""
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
            _text(inputs.get("linked_scope2_activity_id")) == _text(linked_scope2_activity_id)
            and _norm(inputs.get("factor_boundary")) == _norm(factor_boundary)
            and _text(inputs.get("period")) == _text(period)
        ):
            return row
    return None


def _reject_if_conflicts_with_linked(
    *,
    linked: Dict[str, Any],
    quantity: Optional[float],
    unit: Optional[str],
    period: Optional[str],
    country: Optional[str],
    energy_type: Optional[str],
) -> Optional[Dict[str, Any]]:
    if quantity is not None and _decimal(quantity) is not None:
        if not _same(Decimal(str(quantity)), Decimal(str(linked["quantity"]))):
            return _fail(
                "quantity must match the linked Scope 2 activity when a source record is linked"
            )
    if unit is not None and _text(unit) and _norm(unit) != _norm(linked["unit"]):
        return _fail(
            "unit must match the linked Scope 2 activity when a source record is linked"
        )
    if period is not None and _text(period) and _text(period) != _text(linked["period"]):
        return _fail(
            f"period {period} does not match linked Scope 2 period {linked['period']}"
        )
    if country is not None and _text(country):
        if _country_kind(country) != _country_kind(linked["country"]):
            return _fail(
                f"country '{country}' does not match linked Scope 2 country '{linked['country']}'"
            )
    if energy_type is not None and energy_type != linked["purchased_energy_type"]:
        return _fail(
            "purchased_energy_type does not match the linked Scope 2 purchased-energy category"
        )
    return None


def calculate_category3_fuel_energy(
    db: Optional[Session] = None,
    *,
    method: Optional[str] = None,
    activity: Optional[str] = None,
    ghg_protocol_activity: Optional[str] = None,
    energy_type: Optional[str] = None,
    purchased_energy_type: Optional[str] = None,
    fuel_type: Optional[str] = None,
    quantity: Optional[float] = None,
    unit: Optional[str] = None,
    period: Optional[str] = None,
    country: Optional[str] = None,
    grid_region: Optional[str] = None,
    factor_boundary: Optional[str] = None,
    linked_scope2_activity_id: Optional[str] = None,
    linked_scope1_activity_id: Optional[str] = None,
    organization_id: Optional[uuid.UUID] = None,
    assessment_id: Optional[uuid.UUID] = None,
    client_emissions: Optional[float] = None,
    client_factor: Optional[float] = None,
    **_: Any,
) -> Dict[str, Any]:
    """
    Calculate one Category 3 A/B/C component for UK fuel or purchased energy.

    Activity A → WTT fuels. Activities B/C → WTT electricity/heat and T&D.
    Client emission/factor values are ignored.
    """
    _ = client_emissions, client_factor, method

    act = normalize_activity(activity or ghg_protocol_activity)
    if act == ACTIVITY_A:
        from .scope3_category3_activity_a import calculate_category3_activity_a

        return calculate_category3_activity_a(
            db,
            fuel_type=fuel_type,
            quantity=quantity,
            unit=unit,
            period=period,
            country=country,
            linked_scope1_activity_id=linked_scope1_activity_id,
            organization_id=organization_id,
            assessment_id=assessment_id,
            client_emissions=client_emissions,
            client_factor=client_factor,
        )
    if act == "D":
        return _fail(
            "Category 3 Activity D is not implemented yet. "
            "UK Activities A, B and C are available."
        )

    linked_meta = None
    if linked_scope2_activity_id:
        if db is None:
            return _fail("Database session required to validate linked Scope 2 activity")
        linked = _load_linked_scope2(
            db,
            organization_id=organization_id,
            linked_scope2_activity_id=linked_scope2_activity_id,
            assessment_id=assessment_id,
        )
        if not linked.get("ok"):
            return linked
        linked_meta = linked["linked"]
        assert linked_meta is not None
        conflict = _reject_if_conflicts_with_linked(
            linked=linked_meta,
            quantity=quantity,
            unit=unit,
            period=period,
            country=country,
            energy_type=normalize_energy_type(energy_type or purchased_energy_type),
        )
        if conflict:
            return conflict
        # Authoritative derivation from verified Scope 2 record.
        quantity = linked_meta["quantity"]
        unit = linked_meta["unit"]
        period = linked_meta["period"]
        country = linked_meta["country"]
        grid_region = linked_meta["grid_region"]
        purchased_energy_type = linked_meta["purchased_energy_type"]
        energy_type = linked_meta["purchased_energy_type"]

    if act not in {ACTIVITY_B, ACTIVITY_C}:
        return _fail("activity must be A (WTT fuels), B (upstream energy) or C (T&D losses)")

    energy = normalize_energy_type(energy_type or purchased_energy_type)
    if energy is None:
        return _fail(
            "purchased_energy_type must be electricity, district_heat_steam, or onsite_heat_steam"
        )

    if parse_period_month(period) is None:
        return _fail("period must be YYYY-MM matching a valid calendar month")
    assert period is not None
    reporting_year = int(period[:4])

    boundary_res = resolve_boundary(
        activity=act, energy_type=energy, factor_boundary=factor_boundary
    )
    if not boundary_res.get("ok"):
        return boundary_res
    boundary = boundary_res["boundary"]

    qty = quantity_to_kwh(quantity, unit)
    if not qty.get("ok"):
        return qty

    if db is None:
        return _missing(
            "Category 3 calculation unavailable: factor database session is required.",
            required_datasets=list(CATEGORY3_REQUIRED_DATASETS),
        )

    resolved = resolve_category3_factor(
        db,
        activity=act,
        energy_type=energy,
        boundary=boundary,
        country=country or "",
        grid_region=grid_region or "national",
        reporting_year=reporting_year,
    )
    if not resolved.get("ok"):
        return resolved

    factor = resolved["factor"]
    emissions_kg_dec = qty["kwh"] * Decimal(str(factor["factor_value"]))
    emissions_kg = float(emissions_kg_dec)
    method_name = f"{METHOD_PREFIX}_{act.lower()}_{boundary}"

    inputs = {
        "ghg_protocol_activity": act,
        "purchased_energy_type": energy,
        "factor_boundary": boundary,
        "component_label": COMPONENT_LABELS.get(boundary, boundary),
        "quantity": float(qty["quantity"]),
        "unit": qty["unit"],
        "quantity_kwh": float(qty["kwh"]),
        "period": period,
        "country": _text(country) or "United Kingdom",
        "grid_region": _text(grid_region) or "national",
        "linked_scope2_activity_id": linked_scope2_activity_id,
        "linkage_key": (
            linkage_client_entry_id(
                linked_scope2_activity_id=str(linked_scope2_activity_id),
                factor_boundary=boundary,
                period=period,
            )
            if linked_scope2_activity_id
            else None
        ),
        "scope2_emissions_excluded": True,
    }

    result = _ok_calc(
        emissions_kg=emissions_kg,
        period=period,
        category=CATEGORY,
        method=method_name,
        quantity=float(qty["quantity"]),
        unit=qty["unit"],
        inputs=inputs,
        factor=factor,
        extra={
            "status": "ok",
            "ghg_protocol_activity": act,
            "factor_boundary": boundary,
            "component_label": COMPONENT_LABELS.get(boundary, boundary),
            "accounting": {
                "version": ACCOUNTING_VERSION,
                "boundary": boundary,
                "scope3_category": 3,
                "ghg_protocol_activity": act,
                "excludes_scope2_generation": True,
                "excludes_scope2_emissions": True,
                "wtt_of_td_is_activity_b": True,
                "direct_td_is_activity_c": True,
                "components_are_additive_not_overlapping": True,
            },
            "linked_scope2": linked_meta,
        },
    )
    result["total_kg_co2e"] = _quantize(emissions_kg_dec)
    result["total_t_co2e"] = _quantize(emissions_kg_dec / _TONNE)
    result["emissions_tco2e"] = result["total_t_co2e"]
    return result


def calculate_category3_complete_set(
    db: Session,
    *,
    purchased_energy_type: Optional[str] = None,
    quantity: Optional[float] = None,
    unit: Optional[str] = "kWh",
    period: Optional[str] = None,
    country: Optional[str] = "United Kingdom",
    grid_region: Optional[str] = "national",
    linked_scope2_activity_id: Optional[str] = None,
    organization_id: Optional[uuid.UUID] = None,
    assessment_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """
    Calculate every applicable B/C component for one purchased-energy quantity.

    Components stay separate (no merged factor). Totals are the arithmetic sum of
    component kg/t and are not a substitute for Scope 2 generation emissions.
    """
    energy = normalize_energy_type(purchased_energy_type)
    if linked_scope2_activity_id and energy is None:
        # Energy type derived inside the first component calc from Scope 2.
        probe = calculate_category3_fuel_energy(
            db,
            activity=ACTIVITY_B,
            purchased_energy_type=None,
            quantity=quantity,
            unit=unit,
            period=period,
            country=country,
            grid_region=grid_region,
            factor_boundary=None,
            linked_scope2_activity_id=linked_scope2_activity_id,
            organization_id=organization_id,
            assessment_id=assessment_id,
        )
        if not probe.get("ok"):
            return probe
        energy = normalize_energy_type((probe.get("inputs") or {}).get("purchased_energy_type"))
        quantity = (probe.get("inputs") or {}).get("quantity")
        unit = probe.get("unit")
        period = probe.get("period")
        country = (probe.get("inputs") or {}).get("country")
        grid_region = (probe.get("inputs") or {}).get("grid_region")
    if energy is None:
        return _fail(
            "purchased_energy_type must be electricity, district_heat_steam, or onsite_heat_steam"
        )
    components_spec = COMPLETE_COMPONENT_SET.get(energy)
    if not components_spec:
        return _fail(f"No Category 3 component set is defined for '{energy}'")

    components: List[Dict[str, Any]] = []
    total_kg = Decimal("0")
    for act, boundary in components_spec:
        one = calculate_category3_fuel_energy(
            db,
            activity=act,
            purchased_energy_type=energy,
            quantity=quantity,
            unit=unit,
            period=period,
            country=country,
            grid_region=grid_region,
            factor_boundary=boundary,
            linked_scope2_activity_id=linked_scope2_activity_id,
            organization_id=organization_id,
            assessment_id=assessment_id,
        )
        if not one.get("ok"):
            return one
        components.append(
            {
                "ghg_protocol_activity": act,
                "factor_boundary": boundary,
                "component_label": one.get("component_label")
                or COMPONENT_LABELS.get(boundary, boundary),
                "flat_file_id": (one.get("factor") or {}).get("flat_file_id"),
                "factor_value_kg_co2e_per_kwh": (one.get("factor") or {}).get("factor_value"),
                "emissions_kg": one["emissions_kg"],
                "emissions_tco2e": one["total_t_co2e"],
                "calculation": one,
            }
        )
        total_kg += Decimal(str(one["emissions_kg"]))

    return {
        "ok": True,
        "save_allowed": False,
        "status": "ok",
        "purchased_energy_type": energy,
        "period": components[0]["calculation"]["period"],
        "country": components[0]["calculation"]["inputs"]["country"],
        "quantity": components[0]["calculation"]["quantity"],
        "unit": components[0]["calculation"]["unit"],
        "quantity_kwh": components[0]["calculation"]["inputs"]["quantity_kwh"],
        "components": components,
        "subtotals": {
            "activity_b_kg": float(
                sum(
                    Decimal(str(c["emissions_kg"]))
                    for c in components
                    if c["ghg_protocol_activity"] == ACTIVITY_B
                )
            ),
            "activity_c_kg": float(
                sum(
                    Decimal(str(c["emissions_kg"]))
                    for c in components
                    if c["ghg_protocol_activity"] == ACTIVITY_C
                )
            ),
        },
        "total_kg_co2e": _quantize(total_kg),
        "total_t_co2e": _quantize(total_kg / _TONNE),
        "accounting": {
            "version": ACCOUNTING_VERSION,
            "scope3_category": 3,
            "note": (
                "Components are additive across distinct DESNZ boundaries. "
                "WTT of T&D/distribution is Activity B; direct losses are Activity C. "
                "Scope 2 generation emissions are excluded."
            ),
        },
    }
