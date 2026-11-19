"""
Phase 6D — one reportable SSP holding parent in app.financed_emissions.

Draft tables (ssp_holdings / ssp_calculations) stay CHECK-forced non-reportable
(migration 0020). Dashboards, Category 15, and exports keep reading
app.financed_emissions. Holding-level financed emissions are the reportable
boundary — never a sum of collateral / loan / pool / tranche intermediate layers.
PoP remains blocked until methodology sign-off.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from .financing_instance import (
    extract_financing_instance_id,
    extract_reporting_year,
    find_row_by_financing_instance,
    is_aggregate_formula,
    normalize_financing_instance_id,
    normalize_reporting_year,
    year_aware_identity_available,
)
from .ghg_models import FinancedEmission
from .ssp_calc import BLOCKED_STRUCTURE_TYPES, SUPPORTED_STRUCTURE_TYPES
from .ssp_drafts import is_ssp_formula_id
from .ssp_models import SSP_METHODOLOGY_VERSION
from .uop_drafts import is_uop_formula_id

# Release flag. Stay false until isolated UAT passes and ops enable explicitly.
SSP_REPORTABLE_SAVE_ENABLED = False

REPORTING_ROLE_PARENT = "ssp_parent"
REPORTING_ROLE_LAYER = "ssp_layer"
EXCLUDED_STATUSES = frozenset(
    {"failed", "draft", "review_required", "void", "superseded", "incomplete"}
)
IMPLEMENTED_FORMULAS = frozenset(
    {
        "ssp-lookthrough",
        "ssp-reported-pool",
    }
)
COMPANY_TYPE_SSP = "securitization-structured-products"


def reportable_save_enabled() -> bool:
    env = (os.getenv("SSP_REPORTABLE_SAVE_ENABLED") or "").strip().lower()
    if env in ("1", "true", "yes"):
        return True
    if env in ("0", "false", "no"):
        return False
    return bool(SSP_REPORTABLE_SAVE_ENABLED)


def _canon_num(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return str(value)
    return format(number.normalize(), "f")


def calculation_fingerprint(payload: Dict[str, Any]) -> str:
    """Stable hash of the authoritative holding calculation used to detect stale Save."""
    breakdown = payload.get("scope_breakdown") or {}
    holdings = []
    for row in payload.get("holdings") or []:
        if not isinstance(row, dict):
            continue
        holdings.append(
            {
                "id": row.get("holding_id") or row.get("holdingId"),
                "fe": _canon_num(row.get("financed_emissions_tco2e")),
                "iaf": _canon_num(row.get("iaf")),
                "s1": _canon_num(row.get("scope1_tco2e")),
                "s2": _canon_num(row.get("scope2_tco2e")),
                "s3": _canon_num(row.get("scope3_tco2e")),
            }
        )
    holdings.sort(key=lambda row: str(row.get("id") or ""))
    pools = []
    for row in payload.get("pools") or []:
        if not isinstance(row, dict):
            continue
        pools.append(
            {
                "id": row.get("pool_id") or row.get("poolId"),
                "fe": _canon_num(row.get("financed_emissions_tco2e")),
                "laf": _canon_num(row.get("laf")),
            }
        )
    pools.sort(key=lambda row: str(row.get("id") or ""))
    canonical = {
        "formula_id": payload.get("formula_id"),
        "structure_type": payload.get("structure_type"),
        "emissions_path": payload.get("emissions_path"),
        "financed_emissions": _canon_num(payload.get("financed_emissions")),
        "dq": _canon_num(payload.get("data_quality_score")),
        "iaf": _canon_num(payload.get("iaf")),
        "taf": _canon_num(payload.get("taf")),
        "pool_fe": _canon_num(payload.get("pool_financed_emissions")),
        "s1": _canon_num(breakdown.get("scope1") or breakdown.get("financed_scope1_tco2e")),
        "s2": _canon_num(breakdown.get("scope2") or breakdown.get("financed_scope2_tco2e")),
        "s3": _canon_num(breakdown.get("scope3") or breakdown.get("financed_scope3_tco2e")),
        "methodology_version": payload.get("methodology_version"),
        "reporting_year": payload.get("reporting_year"),
        "holdings": holdings,
        "pools": pools,
        "has_pop": bool(payload.get("pool_of_pools") or payload.get("poolOfPools")),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def attach_fingerprint(
    result: Dict[str, Any],
    *,
    reporting_year: Optional[str] = None,
    deal_updated_at: Any = None,
    holding_updated_at: Any = None,
) -> Dict[str, Any]:
    if reporting_year:
        result["reporting_year"] = reporting_year
    if deal_updated_at is not None:
        result["deal_updated_at"] = (
            deal_updated_at.isoformat()
            if hasattr(deal_updated_at, "isoformat")
            else str(deal_updated_at)
        )
    if holding_updated_at is not None:
        result["holding_updated_at"] = (
            holding_updated_at.isoformat()
            if hasattr(holding_updated_at, "isoformat")
            else str(holding_updated_at)
        )
    result["calculation_fingerprint"] = calculation_fingerprint(result)
    return result


def _raise(code: str, message: str, http_status: int = 409, **extra: Any) -> None:
    raise HTTPException(
        status_code=http_status,
        detail={"code": code, "message": message, **extra},
    )


def _structure_type(result: Dict[str, Any]) -> str:
    return str(result.get("structure_type") or "").strip().lower()


def _has_pool_of_pools(result: Dict[str, Any]) -> bool:
    pop = result.get("pool_of_pools") or result.get("poolOfPools")
    if isinstance(pop, dict) and pop:
        return True
    provenance = result.get("provenance") or {}
    if provenance.get("has_pool_of_pools") is True:
        return True
    return False


def assert_reportable_gates(
    result: Dict[str, Any],
    *,
    expected_fingerprint: Optional[str],
    financing_instance_id: Optional[str],
    reporting_year: Optional[str],
) -> None:
    if not reportable_save_enabled():
        _raise(
            "SSP_REPORTABLE_SAVE_DISABLED",
            "Reportable SSP Save is disabled until Phase 6D integration tests pass "
            "and an explicit ops enable is granted.",
            http_status=status.HTTP_403_FORBIDDEN,
        )
    if result.get("status") != "complete":
        _raise(
            "SSP_CALCULATION_INCOMPLETE",
            result.get("message")
            or "Incomplete or unsupported SSP calculations cannot become reportable.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            calculation_status=result.get("status"),
            calculation_code=result.get("code"),
        )
    if _has_pool_of_pools(result):
        _raise(
            "SSP_POP_NOT_REPORTABLE",
            "Pool-of-pools remains experimental / non-reportable until methodology "
            "sign-off. Preview Calculate only.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    structure = _structure_type(result)
    if structure in BLOCKED_STRUCTURE_TYPES:
        _raise(
            "SSP_STRUCTURE_BLOCKED",
            f"Structure '{structure}' is deferred and cannot be saved as reportable.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            structure_type=structure or None,
        )
    if structure and structure not in SUPPORTED_STRUCTURE_TYPES:
        _raise(
            "SSP_STRUCTURE_UNSUPPORTED",
            f"Structure '{structure}' is not an enabled reportable SSP structure.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            structure_type=structure or None,
        )
    formula_id = (result.get("formula_id") or "").strip()
    if formula_id not in IMPLEMENTED_FORMULAS:
        _raise(
            "SSP_METHOD_UNSUPPORTED",
            "The selected SSP method is not an implemented reportable formula.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            formula_id=formula_id or None,
        )
    if result.get("financed_emissions") is None:
        _raise(
            "SSP_TOTAL_MISSING",
            "A complete holding-level financed-emissions total is required before reportable Save.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if result.get("iaf") is None:
        _raise(
            "SSP_ATTRIBUTION_MISSING",
            "Holding IAF is required before reportable Save.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if not normalize_financing_instance_id(financing_instance_id):
        _raise(
            "SSP_INSTANCE_REQUIRED",
            "financing_instance_id is required to save a reportable SSP holding parent.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if not normalize_reporting_year(reporting_year):
        _raise(
            "SSP_REPORTING_YEAR_REQUIRED",
            "Reporting year is required so a later year cannot overwrite this instance.",
            http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    expected = (expected_fingerprint or "").strip()
    if not expected:
        _raise(
            "SSP_FINGERPRINT_REQUIRED",
            "Save requires the calculation_fingerprint from the last backend Calculate.",
            http_status=status.HTTP_409_CONFLICT,
        )
    actual = result.get("calculation_fingerprint") or calculation_fingerprint(result)
    if expected != actual:
        _raise(
            "SSP_STALE_CALCULATION",
            "The draft changed or the calculation is stale. Recalculate before Save.",
            http_status=status.HTTP_409_CONFLICT,
            expected_fingerprint=expected,
            actual_fingerprint=actual,
        )
    # Intermediate layers must never be independently reportable in this payload.
    for key in ("collateral", "loans", "pools", "tranches"):
        for row in result.get(key) or []:
            if isinstance(row, dict) and (
                row.get("is_reportable") is True or row.get("include_in_portfolio") is True
            ):
                _raise(
                    "SSP_LAYER_REPORTABLE_FORBIDDEN",
                    "Only the bank-holding total may become reportable.",
                    http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    layer=key,
                )


def assert_reporting_year_not_overwrite(
    db: Session,
    *,
    organization_id: uuid.UUID,
    counterparty_id: Optional[uuid.UUID],
    financing_instance_id: str,
    reporting_year: str,
) -> Optional[FinancedEmission]:
    requested = normalize_reporting_year(reporting_year)
    existing = find_row_by_financing_instance(
        db,
        organization_id=organization_id,
        calc_kind="finance",
        financing_instance_id=financing_instance_id,
        counterparty_id=counterparty_id,
        reporting_year=requested,
        for_update=True,
    )
    if existing is not None:
        return existing
    if year_aware_identity_available(db):
        return None
    other = find_row_by_financing_instance(
        db,
        organization_id=organization_id,
        calc_kind="finance",
        financing_instance_id=financing_instance_id,
        counterparty_id=counterparty_id,
        for_update=False,
    )
    if other is None:
        return None
    existing_year = extract_reporting_year(other)
    if existing_year != requested:
        _raise(
            "REPORTING_YEAR_CONFLICT",
            (
                "app.financed_emissions unique identity (migration 0014) is "
                "(organization, counterparty, calc_kind, financing_instance_id) "
                "and does not include reporting year. Saving a different year "
                "would overwrite the existing instance. Apply prepared migration "
                "0017 before storing a second reporting year for the same holding."
            ),
            existing_reporting_year=existing_year,
            requested_reporting_year=requested,
            financing_instance_id=financing_instance_id,
        )
    return other


def parent_inputs(
    result: Dict[str, Any],
    *,
    financing_instance_id: str,
    reporting_year: str,
    deal_id: Optional[str],
    holding_id: Optional[str],
    deal_name: Optional[str],
    structure_type: Optional[str],
    counterparty_id: Optional[uuid.UUID],
    outstanding_amount: Optional[float],
) -> Dict[str, Any]:
    return {
        "financing_instance_id": financing_instance_id,
        "reporting_year": reporting_year,
        "ssp_deal_id": deal_id,
        "ssp_holding_id": holding_id,
        "deal_name": deal_name,
        "structure_type": structure_type or result.get("structure_type"),
        "counterparty_id": str(counterparty_id) if counterparty_id else None,
        "methodology_version": result.get("methodology_version") or SSP_METHODOLOGY_VERSION,
        "formula_id": result.get("formula_id"),
        "emissions_path": result.get("emissions_path"),
        "attribution_factor": result.get("iaf"),
        "iaf": result.get("iaf"),
        "taf": result.get("taf"),
        "outstanding_amount": outstanding_amount,
        "calculation_fingerprint": result.get("calculation_fingerprint"),
        "reporting_role": REPORTING_ROLE_PARENT,
        "companyType": COMPANY_TYPE_SSP,
    }


def _scope_api_fields(breakdown: Dict[str, Any]) -> Dict[str, Any]:
    s1 = breakdown.get("scope1")
    s2 = breakdown.get("scope2")
    s3 = breakdown.get("scope3")
    if "financed_scope1_tco2e" in breakdown:
        s1 = breakdown.get("financed_scope1_tco2e")
        s2 = breakdown.get("financed_scope2_tco2e")
        s3 = breakdown.get("financed_scope3_tco2e")
    included: List[str] = []
    missing: List[str] = []
    for label, value in (("scope1", s1), ("scope2", s2), ("scope3", s3)):
        if value is None:
            missing.append(label)
        else:
            included.append(label)
    return {
        "financed_scope1_tco2e": s1,
        "financed_scope2_tco2e": s2,
        "financed_scope3_tco2e": s3,
        "financed_unallocated_tco2e": None,
        "included_scopes": included,
        "missing_scopes": missing,
        "scope_completeness": "full" if not missing else "partial",
        "calculation_method": breakdown.get("calculation_method"),
    }


def parent_results(result: Dict[str, Any]) -> Dict[str, Any]:
    breakdown = dict(result.get("scope_breakdown") or {})
    scope_fields = _scope_api_fields(breakdown)
    return {
        "reporting_role": REPORTING_ROLE_PARENT,
        "ssp_parent": True,
        "include_layers_independently": False,
        "include_underlying_independently": False,
        "methodology_version": result.get("methodology_version") or SSP_METHODOLOGY_VERSION,
        "pcaf_ref": result.get("pcaf_ref") or "PCAF 2025 Part A §5.8",
        "formula_id": result.get("formula_id"),
        "formula_name": result.get("formula_name"),
        "emissions_path": result.get("emissions_path"),
        "structure_type": result.get("structure_type"),
        "financed_emissions": result.get("financed_emissions"),
        "data_quality_score": result.get("data_quality_score"),
        "iaf": result.get("iaf"),
        "taf": result.get("taf"),
        "deal_coa": result.get("deal_coa"),
        "pool_financed_emissions": result.get("pool_financed_emissions"),
        "scope_breakdown": {
            **breakdown,
            **scope_fields,
            "methodology_version": result.get("methodology_version") or SSP_METHODOLOGY_VERSION,
            "calculation_method": result.get("formula_id"),
        },
        **scope_fields,
        "calculation_method": result.get("formula_id"),
        "notes": result.get("notes") or [],
        "warnings": result.get("warnings") or [],
        "calculation_fingerprint": result.get("calculation_fingerprint"),
        "reporting_year": result.get("reporting_year"),
        "double_count_guard": (
            "This parent is the only reportable SSP total for the financing "
            "instance. Collateral, loan, pool, tranche and PoP layers stay in "
            "app.ssp_* draft/preview tables with is_reportable=false and must "
            "not be unioned into Category 15 or portfolio totals."
        ),
        "metadata": {
            "emissions_unit": result.get("emissions_unit") or "tCO2e",
            "reporting_role": REPORTING_ROLE_PARENT,
            "methodology_version": result.get("methodology_version") or SSP_METHODOLOGY_VERSION,
            "structure_type": result.get("structure_type"),
        },
        # Layer summaries for audit only — not independently selected for reporting.
        "layer_summary": {
            "pools": len(result.get("pools") or []),
            "tranches": len(result.get("tranches") or []),
            "holdings": len(result.get("holdings") or []),
            "has_pool_of_pools": False,
        },
    }


def persist_fields(result: Dict[str, Any], inputs: Dict[str, Any]) -> Dict[str, Any]:
    fe = result.get("financed_emissions")
    af = result.get("iaf")
    dq = result.get("data_quality_score")
    return {
        "counterparty_id": (
            uuid.UUID(str(inputs["counterparty_id"]))
            if inputs.get("counterparty_id")
            else None
        ),
        "calc_kind": "finance",
        "company_type": COMPANY_TYPE_SSP,
        "formula_name": result.get("formula_name")
        or "Securitization & Structured Products (PCAF §5.8)",
        "inputs": inputs,
        "results": parent_results(result),
        "financed_emissions": None if fe is None else Decimal(str(fe)),
        "attribution_factor": None if af is None else Decimal(str(af)),
        "data_quality_score": None if dq is None else Decimal(str(dq)),
        "status": "completed",
        "legacy_source": "ssp_reportable_parent",
    }


def dashboard_eligible(row: FinancedEmission) -> bool:
    if str(row.status or "completed").strip().lower() in EXCLUDED_STATUSES:
        return False
    results = row.results or {}
    if results.get("reporting_role") == REPORTING_ROLE_LAYER:
        return False
    if results.get("include_layers_independently") is True:
        return False
    if results.get("include_underlying_independently") is True:
        return False
    if row.financed_emissions is None:
        return False
    return True


def _row_year(row: FinancedEmission) -> Optional[str]:
    return extract_reporting_year(row)


def _collapse_same_instance(rows: List[FinancedEmission]) -> List[FinancedEmission]:
    by_instance: Dict[str, FinancedEmission] = {}
    leftover: List[FinancedEmission] = []
    for row in rows:
        instance_id = extract_financing_instance_id(row.inputs)
        if not instance_id:
            leftover.append(row)
            continue
        previous = by_instance.get(instance_id)
        if previous is None:
            by_instance[instance_id] = row
            continue
        prev_year = _row_year(previous) or ""
        this_year = _row_year(row) or ""
        if this_year > prev_year:
            by_instance[instance_id] = row
    return leftover + list(by_instance.values())


def select_component_rows(rows: List[FinancedEmission]) -> Tuple[List[FinancedEmission], float]:
    """
    Never add aggregate + components. SSP (and UoP) parents are components and
    are kept alongside a general-purpose aggregate for the same counterparty.
    """
    eligible = [row for row in rows if dashboard_eligible(row)]
    ssp_parents = [row for row in eligible if is_ssp_formula_id(row.formula_id)]
    uop_parents = [row for row in eligible if is_uop_formula_id(row.formula_id)]
    general = [
        row
        for row in eligible
        if not is_ssp_formula_id(row.formula_id) and not is_uop_formula_id(row.formula_id)
    ]
    aggregates = [row for row in general if is_aggregate_formula(row.formula_id)]
    components = [row for row in general if not is_aggregate_formula(row.formula_id)]
    selected: List[FinancedEmission]
    if aggregates:
        latest = sorted(
            aggregates,
            key=lambda row: (row.updated_at or row.created_at, str(row.id)),
            reverse=True,
        )[0]
        selected = [latest, *uop_parents, *ssp_parents]
    else:
        selected = [*components, *uop_parents, *ssp_parents]
    selected = _collapse_same_instance(selected)
    total = sum(float(row.financed_emissions or 0) for row in selected)
    return selected, total
