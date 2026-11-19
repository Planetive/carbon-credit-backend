"""
Phase 6C.3A — method-by-method ABSOLUTE emissions parity: SSP vs standalone.

Scope
-----
For every supported PCAF option we compare three layers of the SAME absolute figure:

  1. SSP     : ``ssp_underlying.absolute_emissions_for_collateral``  (classInputs / formData)
  2. SHARED  : ``absolute_emissions.absolute_*`` helpers              (snake_case inputs)
  3. STANDALONE: ``CalculationEngine.calculate(<formula-id>)`` absolute metadata
                 (``totalEmissions`` / ``totalVehicleEmissions`` / ``_company_emissions``).
                 NEVER the standalone *financed* totals — those embed AF.

Attribution algebra (documented, asserted in the pipeline tests)
----------------------------------------------------------------
  Standalone FE_standalone = AF  × Absolute          AF  = Outstanding / Denominator
  SSP loan       FE_loan   = CAF × Absolute          CAF = min(1, loan COA / class denominator)
  SSP deal                 = FE_loan × LAF × TAF × IAF (later layers)

  Absolute is identical on both sides; CAF is applied EXACTLY ONCE inside
  ``calculate_ssp_draft`` (never inside absolute helpers).  FE_loan equals the
  standalone FE only when numerator AND denominator coincide (loan COA == standalone
  outstanding, same denominator). It differs whenever the standalone outstanding
  is a different basis (e.g. the bank's own investment instead of the loan COA),
  which is why parity is asserted on ABSOLUTE emissions, not on financed totals.

Independent fixture algebra only — not a claim of PCAF published worked-example parity.

Known divergence (documented via strict xfail, NOT papered over)
---------------------------------------------------------------
Company/bond option 2a: the shared absolute helper reports its total in Scope 1
(``s1 = total, s2 = 0``) while standalone ``financed_scope_breakdown`` splits
energy×EF into Scope 2 and process emissions into Scope 1.  Totals match exactly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pytest

from fastapi_app.absolute_emissions import (
    COMPANY_DQ,
    MOTOR_DQ,
    PROPERTY_DQ,
    AbsoluteEmissionsError,
    absolute_building_emissions_tco2e,
    absolute_company_emissions_tco2e,
    absolute_motor_fleet_emissions_tco2e,
)
from fastapi_app.calculation_engine import CalculationEngine
from fastapi_app.finance_models import CompanyType
from fastapi_app.shared_formula_utils import normalize_finance_input_aliases
from fastapi_app.ssp_calc import calculate_ssp_draft, compute_caf
from fastapi_app.ssp_underlying import absolute_emissions_for_collateral

REL = 1e-9
ABS = 1e-9

PASS = "PASS"
UNSUPPORTED = "UNSUPPORTED"

# ---------------------------------------------------------------------------
# Matrix: expected status for every method id.  Keys: "<asset_class>:<option>".
# ---------------------------------------------------------------------------
METHOD_PARITY_MATRIX: Dict[str, str] = {
    # Mortgage (+ reported scopes path)
    "mortgage:1a": PASS,
    "mortgage:1b": PASS,
    "mortgage:2a": PASS,
    "mortgage:2b": PASS,
    "mortgage:3": PASS,
    "mortgage:reported": PASS,
    # Commercial real estate — same property absolute path
    "commercial-real-estate:1a": PASS,
    "commercial-real-estate:1b": PASS,
    "commercial-real-estate:2a": PASS,
    "commercial-real-estate:2b": PASS,
    "commercial-real-estate:3": PASS,
    "commercial-real-estate:reported": PASS,
    # Motor vehicle loan
    "motor-vehicle-loan:1a": PASS,
    "motor-vehicle-loan:1b": PASS,
    "motor-vehicle-loan:2a": PASS,
    "motor-vehicle-loan:2b": PASS,
    "motor-vehicle-loan:3a": PASS,
    "motor-vehicle-loan:3b": PASS,
    # Business loan
    "business-loan:1a": PASS,
    "business-loan:1b": PASS,
    "business-loan:2a": PASS,
    "business-loan:2b": PASS,
    "business-loan:3a": PASS,
    "business-loan:3c": UNSUPPORTED,
    # Corporate bond (CAF uses EVIC later; absolute path identical)
    "corporate-bond:1a": PASS,
    "corporate-bond:1b": PASS,
    "corporate-bond:2a": PASS,
    "corporate-bond:2b": PASS,
    "corporate-bond:3a": PASS,
    "corporate-bond:3c": UNSUPPORTED,
    # Company 3c (embeds outstanding attribution — never an absolute)
    "company:3c": UNSUPPORTED,
}


def format_matrix(matrix: Optional[Dict[str, str]] = None) -> str:
    matrix = matrix or METHOD_PARITY_MATRIX
    width = max(len(k) for k in matrix)
    lines = ["METHOD_PARITY_MATRIX"]
    lines += [f"  {k.ljust(width)} : {v}" for k, v in matrix.items()]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Case definition
# ---------------------------------------------------------------------------
Scopes = Tuple[Optional[float], Optional[float], Optional[float]]


@dataclass(frozen=True)
class Case:
    key: str  # matrix key
    ctype: str  # SSP collateralType
    family: str  # property | motor | company
    option: str
    ssp_class_inputs: Dict[str, Any]
    shared_inputs: Dict[str, Any]
    standalone_formula_id: str
    standalone_inputs: Dict[str, Any]
    expected_total: float
    expected_scopes: Scopes
    expected_dq: int
    method_fragment: str
    fuel_path: bool = False
    shared_kwargs: Dict[str, Any] = field(default_factory=dict)


def _ssp_collateral(case: Case) -> Dict[str, Any]:
    return {
        "collateralId": f"c-{case.key}",
        "name": case.key,
        "collateralType": case.ctype,
        "classInputs": case.ssp_class_inputs,
    }


# ---- property (mortgage + CRE) --------------------------------------------
_PROPERTY_FIXTURES: Dict[str, Dict[str, Any]] = {
    "1a": {
        "ssp": {"energyConsumption": 5000, "emissionFactor": 0.0002},
        "shared": {"energy_consumption": 5000, "emission_factor": 0.0002},
        "total": 5000 * 0.0002,
        "fragment": "energy_x_ef",
    },
    "1b": {
        "ssp": {"energyConsumption": 8000, "averageEmissionFactor": 0.0003},
        "shared": {"energy_consumption": 8000, "average_emission_factor": 0.0003},
        "total": 8000 * 0.0003,
        "fragment": "energy_x_ef",
    },
    "2a": {
        "ssp": {
            "estimatedEnergyConsumptionFromLabels": 100,
            "floorArea": 50,
            "averageEmissionFactor": 0.0002,
        },
        "shared": {
            "estimated_energy_consumption_from_labels": 100,
            "floor_area": 50,
            "average_emission_factor": 0.0002,
        },
        "total": 100 * 50 * 0.0002,
        "fragment": "labels_x_area_x_ef",
    },
    "2b": {
        "ssp": {
            "estimatedEnergyConsumptionFromStatistics": 80,
            "floorArea": 25,
            "averageEmissionFactor": 0.0004,
        },
        "shared": {
            "estimated_energy_consumption_from_statistics": 80,
            "floor_area": 25,
            "average_emission_factor": 0.0004,
        },
        "total": 80 * 25 * 0.0004,
        "fragment": "stats_x_area_x_ef",
    },
    "3": {
        "ssp": {
            "estimatedEnergyConsumptionFromStatistics": 1000,
            "numberOfBuildings": 2,
            "averageEmissionFactor": 0.0003,
        },
        "shared": {
            "estimated_energy_consumption_from_statistics": 1000,
            "number_of_buildings": 2,
            "average_emission_factor": 0.0003,
        },
        "total": 1000 * 2 * 0.0003,
        "fragment": "stats_x_buildings_x_ef",
    },
}


def _property_cases(ctype: str, formula_suffix: str) -> List[Case]:
    cases: List[Case] = []
    for option, fx in _PROPERTY_FIXTURES.items():
        cases.append(
            Case(
                key=f"{ctype}:{option}",
                ctype=ctype,
                family="property",
                option=option,
                ssp_class_inputs={
                    "methodSelection": {"calculationMethod": f"{option}-{formula_suffix}"},
                    "formData": dict(fx["ssp"]),
                },
                shared_inputs=dict(fx["shared"]),
                standalone_formula_id=f"{option}-{formula_suffix}",
                standalone_inputs={
                    "outstanding_amount": 40,
                    "property_value_at_origination": 100,
                    **fx["shared"],
                },
                expected_total=fx["total"],
                expected_scopes=(0.0, fx["total"], None),
                expected_dq=PROPERTY_DQ[option],
                method_fragment=fx["fragment"],
            )
        )
    return cases


# ---- motor ----------------------------------------------------------------
def _motor_entries(option: str) -> Tuple[List[Dict[str, Any]], float]:
    """Raw activity rows (no emissions_tco2e) + independent expected absolute total."""
    if option == "1a":
        rows = [
            {"id": "v1", "name": "V1", "value_at_origination": 20000, "fuel_consumption": 1000, "emission_factor": 0.0023},
            {"id": "v2", "name": "V2", "value_at_origination": 10000, "fuel_consumption": 500, "emission_factor": 0.0023},
        ]
        return rows, 1000 * 0.0023 + 500 * 0.0023
    k = {"1b": 1.0, "2a": 1.1, "2b": 1.2, "3a": 1.3, "3b": 1.4}[option]
    d1, d2 = 10000 * k, 5000 * k
    rows = [
        {"id": "v1", "name": "V1", "value_at_origination": 20000, "distance_traveled": d1, "efficiency": 0.08, "emission_factor": 0.0025},
        {"id": "v2", "name": "V2", "value_at_origination": 10000, "distance_traveled": d2, "efficiency": 0.10, "emission_factor": 0.0025},
    ]
    return rows, d1 * 0.08 * 0.0025 + d2 * 0.10 * 0.0025


def _motor_cases() -> List[Case]:
    cases: List[Case] = []
    for option in ("1a", "1b", "2a", "2b", "3a", "3b"):
        rows, total = _motor_entries(option)
        precomputed: List[Dict[str, Any]] = []
        for r in rows:
            if option == "1a":
                em = r["fuel_consumption"] * r["emission_factor"]
            else:
                em = r["distance_traveled"] * r["efficiency"] * r["emission_factor"]
            precomputed.append({**r, "emissions_tco2e": em})
        fuel = option == "1a"
        cases.append(
            Case(
                key=f"motor-vehicle-loan:{option}",
                ctype="motor-vehicle-loan",
                family="motor",
                option=option,
                ssp_class_inputs={
                    "methodSelection": {"calculationMethod": f"{option}-motor-vehicle"},
                    "formData": {"vehicle_entries": rows},
                },
                shared_inputs={"vehicle_entries": rows},
                standalone_formula_id=f"{option}-motor-vehicle",
                standalone_inputs={"outstanding_amount": 15000, "vehicle_entries": precomputed},
                expected_total=total,
                expected_scopes=(0.0, total, None),
                expected_dq=MOTOR_DQ[option],
                method_fragment="fuel" if fuel else "distance_efficiency",
                fuel_path=fuel,
                shared_kwargs={"option_code": option, "fuel_path": fuel},
            )
        )
    return cases


# ---- company (business loan + corporate bond) -------------------------------
_COMPANY_FIXTURES: Dict[str, Dict[str, Any]] = {
    "1a": {
        "ssp": {
            "verifiedEmissions": 100,
            "scope1Emissions": 60,
            "scope2Emissions": 30,
            "scope3Emissions": 10,
        },
        "shared": {
            "verified_emissions": 100,
            "scope1_emissions": 60,
            "scope2_emissions": 30,
            "scope3_emissions": 10,
        },
        "total": 100.0,
        "scopes": (60.0, 30.0, 10.0),
        "fragment": "verified",
    },
    "1b": {
        "ssp": {"unverifiedEmissions": 50, "scope1Emissions": 30, "scope2Emissions": 20},
        "shared": {"unverified_emissions": 50, "scope1_emissions": 30, "scope2_emissions": 20},
        "total": 50.0,
        "scopes": (30.0, 20.0, None),
        "fragment": "unverified",
    },
    "2a": {
        "ssp": {"energyConsumption": 1000, "emissionFactor": 0.05, "processEmissions": 2},
        "shared": {"energy_consumption": 1000, "emission_factor": 0.05, "process_emissions": 2},
        "total": 1000 * 0.05 + 2,
        # Energy×EF → Scope 2; process → Scope 1 (matches financed_scope_breakdown).
        "scopes": (2.0, 50.0, None),
        "fragment": "energy_x_ef",
    },
    "2b": {
        "ssp": {"production": 200, "emissionFactor": 0.25},
        "shared": {"production": 200, "production_emission_factor": 0.25},
        "total": 200 * 0.25,
        "scopes": (50.0, 0.0, None),
        "fragment": "production_x_ef",
    },
    "3a": {
        "ssp": {"companyRevenue": 1_000_000, "sectorIntensity": 0.01, "sectorIntensityUnit": "kgCO2e/PKR"},
        "shared": {"company_revenue": 1_000_000, "sector_intensity": 0.01, "sector_intensity_unit": "kgCO2e/PKR"},
        "total": 1_000_000 * 0.01 / 1000.0,
        "scopes": (10.0, 0.0, None),
        "fragment": "revenue_x_intensity",
    },
}


def _company_cases(ctype: str) -> List[Case]:
    listed = ctype == "corporate-bond"
    suffix = "listed-equity" if listed else "unlisted-equity"
    denom = {"evic": 2000} if listed else {"total_equity_plus_debt": 500}
    cases: List[Case] = []
    for option, fx in _COMPANY_FIXTURES.items():
        cases.append(
            Case(
                key=f"{ctype}:{option}",
                ctype=ctype,
                family="company",
                option=option,
                ssp_class_inputs={
                    "methodSelection": {"calculationMethod": f"{option}-{suffix}"},
                    "formData": dict(fx["ssp"]),
                },
                shared_inputs=dict(fx["shared"]),
                standalone_formula_id=f"{option}-{suffix}",
                standalone_inputs={
                    "outstanding_amount": 100,
                    "total_assets": 1000,
                    **denom,
                    **fx["shared"],
                },
                expected_total=fx["total"],
                expected_scopes=fx["scopes"],
                expected_dq=COMPANY_DQ[option],
                method_fragment=fx["fragment"],
            )
        )
    return cases


PASS_CASES: List[Case] = (
    _property_cases("mortgage", "mortgage")
    + _property_cases("commercial-real-estate", "commercial-real-estate")
    + _motor_cases()
    + _company_cases("business-loan")
    + _company_cases("corporate-bond")
)
CASE_IDS = [c.key for c in PASS_CASES]


def _shared_absolute(case: Case) -> Dict[str, Any]:
    if case.family == "property":
        return absolute_building_emissions_tco2e(case.option, case.shared_inputs)
    if case.family == "motor":
        return absolute_motor_fleet_emissions_tco2e(case.shared_inputs, **case.shared_kwargs)
    return absolute_company_emissions_tco2e(case.option, case.shared_inputs)


@pytest.fixture(scope="module")
def engine() -> CalculationEngine:
    return CalculationEngine()


def _standalone(engine: CalculationEngine, case: Case):
    """Return (CalculationResult, standalone ABSOLUTE tCO2e)."""
    inputs = dict(case.standalone_inputs)
    ctype = CompanyType.LISTED if case.ctype == "corporate-bond" else CompanyType.PRIVATE
    result = engine.calculate(case.standalone_formula_id, inputs, ctype)
    meta = result.metadata or {}
    if case.family == "property":
        absolute = meta["totalEmissions"]
    elif case.family == "motor":
        absolute = meta["totalVehicleEmissions"]
    else:
        formula = engine.get_formula_by_id(case.standalone_formula_id)
        absolute = engine._company_emissions(formula, normalize_finance_input_aliases(inputs))[0]
    return result, float(absolute)


def _close(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return a == pytest.approx(b, rel=REL, abs=ABS)


# ===========================================================================
# 1. SSP vs SHARED helper — every PASS method (reports as test[<asset>:<opt>])
# ===========================================================================
@pytest.mark.parametrize("case", PASS_CASES, ids=CASE_IDS)
def test_ssp_vs_shared_absolute_parity(case: Case):
    assert METHOD_PARITY_MATRIX[case.key] == PASS

    shared = _shared_absolute(case)
    ssp = absolute_emissions_for_collateral(_ssp_collateral(case))

    assert ssp["status"] == "complete", ssp
    # independent algebra
    assert shared["absolute_total_tco2e"] == pytest.approx(case.expected_total, rel=REL, abs=ABS)
    # SSP == shared
    assert ssp["absolute_total_tco2e"] == pytest.approx(shared["absolute_total_tco2e"], rel=REL, abs=ABS)

    # scopes: SSP == shared helper, and == fixture expectation
    for idx, name in enumerate(("scope1", "scope2", "scope3")):
        s_val = ssp[f"absolute_{name}_tco2e"]
        h_val = shared[f"absolute_{name}_tco2e"]
        assert _close(s_val, h_val), f"{case.key} {name}: ssp={s_val} shared={h_val}"
        assert _close(h_val, case.expected_scopes[idx]), f"{case.key} {name}: shared={h_val}"

    # data quality
    assert shared["data_quality_score"] == case.expected_dq
    assert ssp["data_quality_score"] == pytest.approx(shared["data_quality_score"])

    # method / option provenance
    assert shared["option_code"] == case.option
    assert shared["provenance"]["option_code"] == case.option
    assert case.method_fragment in shared["method"]
    assert case.option in shared["method"]
    assert ssp["method"], "SSP must expose a method string"
    assert case.method_fragment in ssp["method"]
    assert ssp["method"].startswith(shared["method"])
    assert ssp["provenance"].get("option_code") == case.option
    assert ssp["provenance"].get("kind") == shared["provenance"]["kind"]
    if case.family == "property":
        assert ssp["method"].endswith(f":{case.ctype}")
    assert ssp["code"] is None


# ===========================================================================
# 2. SHARED vs STANDALONE absolute metadata (never financed totals)
# ===========================================================================
@pytest.mark.parametrize("case", PASS_CASES, ids=CASE_IDS)
def test_shared_vs_standalone_absolute_metadata(engine: CalculationEngine, case: Case):
    shared = _shared_absolute(case)
    result, standalone_abs = _standalone(engine, case)
    ssp = absolute_emissions_for_collateral(_ssp_collateral(case))

    assert standalone_abs == pytest.approx(shared["absolute_total_tco2e"], rel=REL, abs=ABS)
    assert ssp["absolute_total_tco2e"] == pytest.approx(standalone_abs, rel=REL, abs=ABS)
    assert standalone_abs == pytest.approx(case.expected_total, rel=REL, abs=ABS)

    # DQ: standalone formula config == shared helper == SSP
    assert result.data_quality_score == shared["data_quality_score"] == case.expected_dq
    assert ssp["data_quality_score"] == pytest.approx(result.data_quality_score)

    # Standalone option code metadata (where exposed)
    meta = result.metadata or {}
    option_meta = meta.get("optionCode") or meta.get("option_code")
    assert option_meta == case.option

    # Financed total is NOT the absolute (AF < 1 for every fixture) and = AF × absolute.
    af = result.attribution_factor
    assert 0 < af < 1
    assert result.financed_emissions == pytest.approx(af * standalone_abs, rel=REL, abs=ABS)
    assert result.financed_emissions != pytest.approx(standalone_abs, rel=1e-6)
    assert ssp["absolute_total_tco2e"] != pytest.approx(result.financed_emissions, rel=1e-6)


@pytest.mark.parametrize(
    "case",
    [c for c in PASS_CASES if c.family == "company" and c.option in ("1a", "1b")],
    ids=lambda c: c.key,
)
def test_company_reported_scope_split_matches_standalone_breakdown(engine: CalculationEngine, case: Case):
    """1a/1b: standalone financed scope_i / AF == absolute scope_i (SSP == shared)."""
    result, _ = _standalone(engine, case)
    breakdown = result.metadata["scope_breakdown"]
    af = result.attribution_factor
    ssp = absolute_emissions_for_collateral(_ssp_collateral(case))
    for name in ("scope1", "scope2", "scope3"):
        fin = breakdown[f"financed_{name}_tco2e"]
        ssp_abs = ssp[f"absolute_{name}_tco2e"]
        if fin is None:
            assert ssp_abs is None
        else:
            assert fin / af == pytest.approx(ssp_abs, rel=REL, abs=ABS)


@pytest.mark.parametrize(
    "case",
    [c for c in PASS_CASES if c.family == "company" and c.option == "2a"],
    ids=lambda c: c.key,
)
def test_company_2a_scope_split_matches_standalone_breakdown(engine: CalculationEngine, case: Case):
    result, standalone_abs = _standalone(engine, case)
    breakdown = result.metadata["scope_breakdown"]
    af = result.attribution_factor
    ssp = absolute_emissions_for_collateral(_ssp_collateral(case))
    assert ssp["absolute_total_tco2e"] == pytest.approx(standalone_abs, rel=REL, abs=ABS)
    assert ssp["absolute_scope1_tco2e"] == pytest.approx(2.0, rel=REL, abs=ABS)
    assert ssp["absolute_scope2_tco2e"] == pytest.approx(50.0, rel=REL, abs=ABS)
    assert breakdown["financed_scope2_tco2e"] / af == pytest.approx(
        ssp["absolute_scope2_tco2e"], rel=REL, abs=ABS
    )
    assert breakdown["financed_scope1_tco2e"] / af == pytest.approx(
        ssp["absolute_scope1_tco2e"], rel=REL, abs=ABS
    )


# ===========================================================================
# 3. Motor — extra paths (aggregate, precomputed emissions, fuel vs distance)
# ===========================================================================
def test_motor_aggregate_fuel_path_parity():
    shared = absolute_motor_fleet_emissions_tco2e(
        {"total_value_at_origination": 30000, "fuel_consumption": 2000, "emission_factor": 0.0023},
        option_code="1a",
        fuel_path=True,
    )
    ssp = absolute_emissions_for_collateral(
        {
            "collateralId": "m-agg-1a",
            "collateralType": "motor-vehicle-loan",
            "classInputs": {
                "methodSelection": {"calculationMethod": "1a"},
                "formData": {"totalValueAtOrigination": 30000, "fuelConsumption": 2000, "emissionFactor": 0.0023},
            },
        }
    )
    assert shared["absolute_total_tco2e"] == pytest.approx(2000 * 0.0023, rel=REL, abs=ABS)
    assert ssp["status"] == "complete"
    assert ssp["absolute_total_tco2e"] == pytest.approx(shared["absolute_total_tco2e"], rel=REL, abs=ABS)
    assert ssp["data_quality_score"] == MOTOR_DQ["1a"]
    assert "motor-absolute:1a:fuel" in ssp["method"]


@pytest.mark.parametrize("option", ["1b", "2a", "2b", "3a", "3b"])
def test_motor_aggregate_distance_efficiency_path_parity(option: str):
    inputs = {
        "total_value_at_origination": 30000,
        "distance_traveled": 12000,
        "efficiency": 0.07,
        "emission_factor": 0.0025,
    }
    shared = absolute_motor_fleet_emissions_tco2e(inputs, option_code=option, fuel_path=False)
    ssp = absolute_emissions_for_collateral(
        {
            "collateralId": f"m-agg-{option}",
            "collateralType": "motor-vehicle-loan",
            "classInputs": {
                "methodSelection": {"calculationMethod": option},
                "formData": {
                    "totalValueAtOrigination": 30000,
                    "annualDistance": 12000,
                    "efficiency": 0.07,
                    "emissionFactor": 0.0025,
                },
            },
        }
    )
    expected = 12000 * 0.07 * 0.0025
    assert shared["absolute_total_tco2e"] == pytest.approx(expected, rel=REL, abs=ABS)
    assert ssp["status"] == "complete"
    assert ssp["absolute_total_tco2e"] == pytest.approx(expected, rel=REL, abs=ABS)
    assert ssp["data_quality_score"] == MOTOR_DQ[option]
    assert f"motor-absolute:{option}:distance_efficiency" in ssp["method"]


def test_motor_precomputed_emissions_equal_activity_derived():
    rows, total = _motor_entries("1b")
    pre = [
        {**r, "emissions_tco2e": r["distance_traveled"] * r["efficiency"] * r["emission_factor"]} for r in rows
    ]
    a = absolute_motor_fleet_emissions_tco2e({"vehicle_entries": rows}, option_code="1b", fuel_path=False)
    b = absolute_motor_fleet_emissions_tco2e({"vehicle_entries": pre}, option_code="1b", fuel_path=False)
    assert a["absolute_total_tco2e"] == pytest.approx(b["absolute_total_tco2e"], rel=REL, abs=ABS)
    assert a["absolute_total_tco2e"] == pytest.approx(total, rel=REL, abs=ABS)
    assert a["vehicle_count"] == b["vehicle_count"] == 2


def test_motor_missing_inputs_is_incomplete_not_zero():
    with pytest.raises(AbsoluteEmissionsError) as err:
        absolute_motor_fleet_emissions_tco2e({"vehicle_entries": []}, option_code="1b", fuel_path=False)
    assert err.value.code == "missing_motor_factor_inputs"
    ssp = absolute_emissions_for_collateral(
        {
            "collateralId": "m-empty",
            "collateralType": "motor-vehicle-loan",
            "classInputs": {"methodSelection": {"calculationMethod": "1b"}, "formData": {}},
        }
    )
    assert ssp["status"] == "incomplete"
    assert ssp["absolute_total_tco2e"] is None


# ===========================================================================
# 4. Reported-scope path (mortgage, CRE, + business/bond) — kg → t conversion
# ===========================================================================
@pytest.mark.parametrize(
    "ctype",
    ["mortgage", "commercial-real-estate", "business-loan", "corporate-bond"],
)
def test_reported_scopes_absolute(ctype: str):
    assert METHOD_PARITY_MATRIX.get(f"{ctype}:reported", PASS) == PASS
    ssp = absolute_emissions_for_collateral(
        {
            "collateralId": f"rep-{ctype}",
            "collateralType": ctype,
            "emissionsPath": "reported",
            "scope1Emissions": 3.0,
            "scope2Emissions": 7.0,
            "scope3Emissions": 2.0,
            "dataQualityScore": 2,
        }
    )
    assert ssp["status"] == "complete"
    assert ssp["absolute_scope1_tco2e"] == pytest.approx(3.0)
    assert ssp["absolute_scope2_tco2e"] == pytest.approx(7.0)
    assert ssp["absolute_scope3_tco2e"] == pytest.approx(2.0)
    assert ssp["absolute_total_tco2e"] == pytest.approx(12.0)
    assert ssp["data_quality_score"] == 2
    assert ssp["method"] == "reported"

    kg = absolute_emissions_for_collateral(
        {
            "collateralId": f"rep-kg-{ctype}",
            "collateralType": ctype,
            "emissionsPath": "reported",
            "scope2Emissions": 2500,
            "emissionsUnit": "kgCO2e",
        }
    )
    assert kg["status"] == "complete"
    assert kg["absolute_total_tco2e"] == pytest.approx(2.5)
    assert kg["provenance"]["emissions_unit"] == "kgCO2e"


def test_reported_path_needs_scope1_or_scope2():
    ssp = absolute_emissions_for_collateral(
        {"collateralId": "r", "collateralType": "mortgage", "emissionsPath": "reported", "scope3Emissions": 1}
    )
    assert ssp["status"] == "incomplete"
    assert ssp["code"] == "missing_reported_scopes"


# ===========================================================================
# 5. Company 3c — UNSUPPORTED / AbsoluteEmissionsError
# ===========================================================================
@pytest.mark.parametrize("option", ["3c", "3C", "3"])
def test_company_3c_shared_helper_blocked(option: str):
    assert METHOD_PARITY_MATRIX["company:3c"] == UNSUPPORTED
    with pytest.raises(AbsoluteEmissionsError) as err:
        absolute_company_emissions_tco2e(
            option, {"outstanding_amount": 100, "asset_turnover_ratio": 1, "sector_intensity": 0.1}
        )
    assert err.value.code == "unsupported_company_option"


@pytest.mark.parametrize("ctype", ["business-loan", "corporate-bond"])
def test_company_3c_ssp_unsupported(ctype: str):
    assert METHOD_PARITY_MATRIX[f"{ctype}:3c"] == UNSUPPORTED
    ssp = absolute_emissions_for_collateral(
        {
            "collateralId": f"{ctype}-3c",
            "collateralType": ctype,
            "classInputs": {
                "methodSelection": {"calculationMethod": "3c-unlisted-equity"},
                "formData": {"outstandingAmount": 100, "assetTurnoverRatio": 1, "sectorIntensity": 0.1},
            },
        }
    )
    assert ssp["status"] == "unsupported"
    assert ssp["code"] == "unsupported_company_option"
    assert ssp["absolute_total_tco2e"] is None


@pytest.mark.parametrize("ctype", ["business-loan", "corporate-bond"])
def test_company_3c_blocks_ssp_pipeline(ctype: str):
    draft = _draft(
        collateral=[
            {
                "collateralId": "c1",
                "collateralType": ctype,
                "classInputs": {
                    "methodSelection": {"calculationMethod": "3c"},
                    "formData": {"totalEquity": 300, "totalDebt": 200, "evic": 2000, "sectorIntensity": 0.1},
                },
            }
        ]
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "unsupported", result
    assert result["code"] == "unsupported_company_option"
    assert result["financed_emissions"] is None


def test_company_3c_standalone_embeds_outstanding_so_not_absolute(engine: CalculationEngine):
    """Standalone 3c = outstanding × ATR × intensity → already attributed; why SSP blocks it."""
    inputs = {
        "outstanding_amount": 100,
        "asset_turnover_ratio": 2.0,
        "sector_intensity": 0.01,
        "sector_intensity_unit": "tCO2e/PKR",
    }
    result = engine.calculate("3c-unlisted-equity", inputs, CompanyType.PRIVATE)
    assert result.financed_emissions == pytest.approx(100 * 2.0 * 0.01)
    # Doubling outstanding doubles the "absolute" → proves it is attribution-dependent.
    result2 = engine.calculate("3c-unlisted-equity", {**inputs, "outstanding_amount": 200}, CompanyType.PRIVATE)
    assert result2.financed_emissions == pytest.approx(2 * result.financed_emissions)


# ===========================================================================
# 6. Pipeline: calculate_ssp_draft applies CAF exactly once per asset class
# ===========================================================================
def _draft(*, collateral, loan_coa: float = 40.0, tranche_coa: float = 40.0, holding: float = 10.0):
    return {
        "eligibility": {"hasTranches": "yes", "hasPoolOfPools": "no", "poolsLinkedToSpecificTranches": "no"},
        "deal": {
            "structureType": "rmbs",
            "hasTranches": "yes",
            "hasPoolOfPools": "no",
            "poolsLinkedToSpecificTranches": "no",
        },
        "emissionsPath": "lookthrough",
        "collateral": collateral,
        "loans": [{"loanId": "l1", "collateralIds": [c["collateralId"] for c in collateral], "currentOutstandingAmount": loan_coa}],
        "pools": [{"poolId": "p1", "loanIds": ["l1"], "loanAllocations": [{"loanId": "l1", "amountInPool": loan_coa}]}],
        "tranches": [{"trancheId": "t1", "currentOutstandingAmount": tranche_coa}],
        "holdings": [{"holdingId": "h1", "trancheId": "t1", "bankOutstandingInvestment": holding}],
    }


@dataclass(frozen=True)
class PipelineSpec:
    asset: str
    collateral: Dict[str, Any]
    loan_coa: float
    expected_absolute: float
    expected_caf: float
    expected_basis: str
    # standalone builder: (outstanding) -> (formula_id, inputs, company_type)
    standalone_formula_id: str
    standalone_inputs_for: Any
    company_type: CompanyType


def _pipeline_specs() -> List[PipelineSpec]:
    mortgage_form = dict(_PROPERTY_FIXTURES["1a"]["ssp"])
    cre_form = dict(_PROPERTY_FIXTURES["2a"]["ssp"])
    motor_rows, motor_total = _motor_entries("1b")
    motor_pre = [
        {**r, "emissions_tco2e": r["distance_traveled"] * r["efficiency"] * r["emission_factor"]} for r in motor_rows
    ]
    return [
        PipelineSpec(
            asset="mortgage",
            collateral={
                "collateralId": "c1",
                "collateralType": "mortgage",
                "assetValueAtOrigination": 100,
                "classInputs": {"methodSelection": {"calculationMethod": "1a"}, "formData": mortgage_form},
            },
            loan_coa=40,
            expected_absolute=_PROPERTY_FIXTURES["1a"]["total"],
            expected_caf=0.4,
            expected_basis="coa_avo",
            standalone_formula_id="1a-mortgage",
            standalone_inputs_for=lambda out: {
                "outstanding_amount": out,
                "property_value_at_origination": 100,
                **_PROPERTY_FIXTURES["1a"]["shared"],
            },
            company_type=CompanyType.PRIVATE,
        ),
        PipelineSpec(
            asset="commercial-real-estate",
            collateral={
                "collateralId": "c1",
                "collateralType": "commercial-real-estate",
                "assetValueAtOrigination": 200,
                "classInputs": {"methodSelection": {"calculationMethod": "2a"}, "formData": cre_form},
            },
            loan_coa=40,
            expected_absolute=_PROPERTY_FIXTURES["2a"]["total"],
            expected_caf=0.2,
            expected_basis="coa_avo",
            standalone_formula_id="2a-commercial-real-estate",
            standalone_inputs_for=lambda out: {
                "outstanding_amount": out,
                "property_value_at_origination": 200,
                **_PROPERTY_FIXTURES["2a"]["shared"],
            },
            company_type=CompanyType.PRIVATE,
        ),
        PipelineSpec(
            asset="motor-vehicle-loan",
            collateral={
                "collateralId": "c1",
                "collateralType": "motor-vehicle-loan",
                "assetValueAtOrigination": 40000,
                "classInputs": {
                    "methodSelection": {"calculationMethod": "1b"},
                    "formData": {"vehicle_entries": motor_rows},
                },
            },
            loan_coa=15000,
            expected_absolute=motor_total,
            expected_caf=15000 / 40000,
            expected_basis="coa_avo",
            standalone_formula_id="1b-motor-vehicle",
            # vehicles total 30000 at origination; AVO on the SSP collateral row is 40000,
            # so standalone AF (out/30000) != CAF (coa/40000) — documents denominator basis.
            standalone_inputs_for=lambda out: {"outstanding_amount": out, "vehicle_entries": motor_pre},
            company_type=CompanyType.PRIVATE,
        ),
        PipelineSpec(
            asset="business-loan",
            collateral={
                "collateralId": "c1",
                "collateralType": "business-loan",
                "classInputs": {
                    "methodSelection": {"calculationMethod": "1a"},
                    "formData": {**_COMPANY_FIXTURES["1a"]["ssp"], "totalEquity": 300, "totalDebt": 200},
                },
            },
            loan_coa=100,
            expected_absolute=100.0,
            expected_caf=0.2,
            expected_basis="coa_equity_debt",
            standalone_formula_id="1a-unlisted-equity",
            standalone_inputs_for=lambda out: {
                "outstanding_amount": out,
                "total_assets": 1000,
                "total_equity_plus_debt": 500,
                **_COMPANY_FIXTURES["1a"]["shared"],
            },
            company_type=CompanyType.PRIVATE,
        ),
        PipelineSpec(
            asset="corporate-bond",
            collateral={
                "collateralId": "c1",
                "collateralType": "corporate-bond",
                "classInputs": {
                    "methodSelection": {"calculationMethod": "2a"},
                    "formData": {**_COMPANY_FIXTURES["2a"]["ssp"], "evic": 2000},
                },
            },
            loan_coa=100,
            expected_absolute=52.0,
            expected_caf=0.05,
            expected_basis="coa_evic",
            standalone_formula_id="2a-listed-equity",
            standalone_inputs_for=lambda out: {
                "outstanding_amount": out,
                "total_assets": 1000,
                "evic": 2000,
                **_COMPANY_FIXTURES["2a"]["shared"],
            },
            company_type=CompanyType.LISTED,
        ),
    ]


PIPELINE_SPECS = _pipeline_specs()


@pytest.mark.parametrize("spec", PIPELINE_SPECS, ids=[s.asset for s in PIPELINE_SPECS])
def test_ssp_pipeline_applies_caf_once(engine: CalculationEngine, spec: PipelineSpec):
    """
    Algebra:
        SSP collateral absolute        A
        CAF                            = min(1, loan COA / denominator)
        loan FE (SSP)                  = A × CAF            (CAF exactly once)
        deal FE (single loan/pool)     = loan FE × (holding / tranche COA)   [LAF = TAF = 1]
        standalone FE                  = A × AF,  AF = outstanding / its own denominator
    Loan FE != A (CAF applied), != A × CAF² (not double-applied), and != standalone FE
    computed on a different outstanding basis (bank investment instead of loan COA).
    """
    bank_investment = 10.0
    tranche_coa = spec.loan_coa  # single-loan tranche
    result = calculate_ssp_draft(
        _draft(
            collateral=[spec.collateral],
            loan_coa=spec.loan_coa,
            tranche_coa=tranche_coa,
            holding=bank_investment,
        )
    )
    assert result["status"] == "complete", result

    col = result["collateral"][0]
    assert col["absolute_total_tco2e"] == pytest.approx(spec.expected_absolute, rel=REL, abs=1e-8)

    part = result["loans"][0]["collateral_parts"][0]
    assert part["caf_basis"] == spec.expected_basis
    assert part["caf"] == pytest.approx(spec.expected_caf, rel=REL, abs=1e-8)
    assert part["absolute_total_tco2e"] == pytest.approx(spec.expected_absolute, rel=REL, abs=1e-8)

    loan_fe = result["loans"][0]["financed_emissions_tco2e"]
    expected_loan_fe = spec.expected_absolute * spec.expected_caf
    assert loan_fe == pytest.approx(expected_loan_fe, rel=1e-7, abs=1e-8)
    # CAF applied once: not raw absolute, not CAF²
    assert loan_fe != pytest.approx(spec.expected_absolute, rel=1e-6)
    assert loan_fe != pytest.approx(spec.expected_absolute * spec.expected_caf**2, rel=1e-6)

    # Deal-level FE = loan FE × IAF (no extra CAF)
    iaf = bank_investment / tranche_coa
    assert result["financed_emissions"] == pytest.approx(expected_loan_fe * iaf, rel=1e-6, abs=1e-8)

    # Apples-to-apples vs standalone: same absolute, different attribution basis.
    cas = engine.calculate(
        spec.standalone_formula_id, spec.standalone_inputs_for(spec.loan_coa), spec.company_type
    )
    bank_basis = engine.calculate(
        spec.standalone_formula_id, spec.standalone_inputs_for(bank_investment), spec.company_type
    )
    # standalone FE on the bank investment basis is NOT the SSP loan FE
    assert bank_basis.financed_emissions != pytest.approx(loan_fe, rel=1e-6)
    # standalone financed totals never equal the absolute either
    assert cas.financed_emissions != pytest.approx(spec.expected_absolute, rel=1e-6)
    if spec.asset != "motor-vehicle-loan":
        # identical numerator + denominator ⇒ standalone FE == SSP loan FE (AF == CAF)
        assert cas.attribution_factor == pytest.approx(spec.expected_caf, rel=REL, abs=ABS)
        assert cas.financed_emissions == pytest.approx(loan_fe, rel=1e-7, abs=1e-8)
    else:
        # vehicles' own value total (30000) ≠ collateral AVO (40000) ⇒ AF ≠ CAF ⇒ FE differs
        assert cas.attribution_factor == pytest.approx(spec.loan_coa / 30000, rel=REL, abs=ABS)
        assert cas.financed_emissions != pytest.approx(loan_fe, rel=1e-6)


def test_caf_helper_applies_independent_of_absolute():
    """compute_caf is purely a ratio; absolute helpers carry no CAF."""
    caf = compute_caf(
        collateral_type="corporate-bond",
        loan_coa=100,
        loan_ooa=None,
        avo=None,
        uav=None,
        equity_plus_debt=None,
        evic=2000,
    )
    assert caf["caf"] == pytest.approx(0.05)
    assert caf["caf_basis"] == "coa_evic"
    # Absolute helper output does not change with outstanding / evic inputs.
    a = absolute_company_emissions_tco2e(
        "2a", {"energy_consumption": 1000, "emission_factor": 0.05, "process_emissions": 2}
    )
    b = absolute_company_emissions_tco2e(
        "2a",
        {
            "energy_consumption": 1000,
            "emission_factor": 0.05,
            "process_emissions": 2,
            "outstanding_amount": 999,
            "evic": 1,
        },
    )
    assert a["absolute_total_tco2e"] == b["absolute_total_tco2e"] == pytest.approx(52.0)


# ===========================================================================
# 7. Matrix integrity
# ===========================================================================
def test_matrix_covers_every_pass_case_and_only_valid_statuses():
    assert set(METHOD_PARITY_MATRIX.values()) <= {PASS, UNSUPPORTED}
    for case in PASS_CASES:
        assert METHOD_PARITY_MATRIX[case.key] == PASS, case.key
    expected_pass_keys = {c.key for c in PASS_CASES} | {
        f"{t}:reported" for t in ("mortgage", "commercial-real-estate")
    }
    actual_pass_keys = {k for k, v in METHOD_PARITY_MATRIX.items() if v == PASS}
    assert actual_pass_keys == expected_pass_keys
    unsupported = {k for k, v in METHOD_PARITY_MATRIX.items() if v == UNSUPPORTED}
    assert unsupported == {"business-loan:3c", "corporate-bond:3c", "company:3c"}


def test_matrix_required_method_ids_present():
    required = {
        "mortgage": ["1a", "1b", "2a", "2b", "3", "reported"],
        "commercial-real-estate": ["1a", "1b", "2a", "2b", "3", "reported"],
        "motor-vehicle-loan": ["1a", "1b", "2a", "2b", "3a", "3b"],
        "business-loan": ["1a", "1b", "2a", "2b", "3a"],
        "corporate-bond": ["1a", "1b", "2a", "2b", "3a"],
    }
    for asset, opts in required.items():
        for opt in opts:
            assert METHOD_PARITY_MATRIX[f"{asset}:{opt}"] == PASS


def test_print_method_parity_matrix(capsys):
    out = format_matrix()
    print(out)
    captured = capsys.readouterr().out
    assert "METHOD_PARITY_MATRIX" in captured
    assert "company:3c" in captured and UNSUPPORTED in captured
