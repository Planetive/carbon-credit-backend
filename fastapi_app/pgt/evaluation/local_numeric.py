"""Local-pilot mandatory numeric contracts outside the frozen candidate.3 pilot allowlist.

These enforce printed thresholds that candidate.3 records as manual_judgement but that
must not be bypassed by generic qualitative confirmation (PGT.9B / E11).
They do not expand PILOT_ALLOWLIST or claim execution_authorized status.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from .operators import compare_decimal, parse_decimal
from .results import RequirementEvaluationResult

# Printed card thresholds assessed in local pilot without inventing new regulatory text.
LOCAL_MANDATORY_NUMERIC: Dict[str, Dict[str, Any]] = {
    "pgt2025:mitigation:e11:criterion:green:001": {
        "activity_code": "E11",
        "metric": "Hydrogen production lifecycle GHG emissions intensity",
        "unit": "tCO2e/t hydrogen",
        "measurement_boundary": "verified_lifecycle",
        "operator": "<=",
        "value": "3",
        "source": "PGT 2025.pdf p.78",
        "note": "lifecycle GHG emissions of 3 tCO2e/t of hydrogen or less",
    },
    "pgt2025:mitigation:e5:criterion:green:002": {
        "activity_code": "E5",
        "metric": "Bioenergy lifecycle GHG emissions intensity",
        "unit": "gCO2e/kWh",
        "measurement_boundary": "verified_lifecycle",
        "operator": "<",
        "value": "100",
        "source": "PGT 2025.pdf p.72",
        "note": "lifecycle emissions below 100 gCO2e/kWh",
    },
    "pgt2025:mitigation:b3:criterion:green:016": {
        "activity_code": "B3",
        "metric": "Electric heat pump refrigerant GWP",
        "unit": "GWP",
        "measurement_boundary": "heat_pump_refrigerant",
        "operator": "<=",
        "value": "675",
        "source": "PGT 2025.pdf p.85",
        "note": "electric heat pumps refrigerants with GWP of 675 or less; also requires efficiency + technical study",
        "also_requires_efficiency_and_technical_study": True,
    },
    "pgt2025:mitigation:b1:criterion:green:019": {
        "activity_code": "B1",
        "metric": "Building operational emissions intensity",
        "unit": "kgCO2e/m2/year",
        "measurement_boundary": "building_operational",
        "operator": "<",
        "value": "23",
        "valid_until": "2030-12-31",
        "source": "PGT 2025.pdf pp.80-82",
        "note": "operational emissions <23 kgCO2e/m2/year until 2030-12-31",
    },
    "pgt2025:mitigation:e8:criterion:green:005": {
        "activity_code": "E8",
        "metric": "Connected generation capacity share below 100 gCO2e/kWh",
        "unit": "percent",
        "measurement_boundary": "grid_connected_capacity_5yr_average",
        "operator": ">",
        "value": "67",
        "source": "PGT 2025.pdf p.74",
        "note": ">67% capacity below 100 gCO2e/kWh; 5-year average; new systems from 2021",
    },
    "pgt2025:mitigation:t1:criterion:amber:002": {
        "activity_code": "T1",
        "metric": "Direct emissions per passenger-km",
        "unit": "gCO2e/passenger-km",
        "measurement_boundary": "vehicle_fleet_direct",
        "operator": "<",
        "value": "20",
        "valid_until": "2030-12-31",
        "source": "PGT 2025.pdf pp.58-59",
        "note": "land public transport amber pathway until end of 2030",
    },
    "pgt2025:mitigation:t1:criterion:amber:005": {
        "activity_code": "T1",
        "metric": "Water transport alternative fuel energy share",
        "unit": "percent",
        "measurement_boundary": "ship_fuel_energy",
        "operator": ">=",
        "value": "50",
        "valid_until": "2030-12-31",
        "source": "PGT 2025.pdf pp.58-59",
        "note": "hybrid/double-fuel ships at least 50% alternative fuel energy until 2030-12-31",
    },
}


def evaluate_local_mandatory_numeric(
    requirement_id: str,
    inputs: Mapping[str, Any],
) -> RequirementEvaluationResult:
    """Evaluate a local mandatory numeric threshold with full measurement context."""
    contract = LOCAL_MANDATORY_NUMERIC.get(requirement_id)
    if contract is None:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "unknown_local_numeric_contract"},
        )

    # Qualitative confirmation alone never satisfies a mandatory numeric threshold.
    if inputs.get("measured_value") is None and "reviewed_qualitative_met" in inputs:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={
                "reason": "qualitative_cannot_bypass_mandatory_numeric",
                "required_unit": contract["unit"],
                "threshold": contract["value"],
                "operator": contract["operator"],
            },
        )

    if inputs.get("context_confirmed") is not True:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "context_not_confirmed"},
        )
    if inputs.get("reporting_period_matched") is not True:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "reporting_period_matched_required"},
        )
    if inputs.get("uses_pcaf_attributed_emissions") is True:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="invalid_measurement_context",
            details={"reason": "pcaf_attributed_emissions_not_permitted"},
        )
    if inputs.get("uses_pcaf_attributed_emissions") is None:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "pcaf_attribution_status_required"},
        )

    unit = inputs.get("unit")
    if unit is None:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "missing_unit"},
        )
    if unit != contract["unit"]:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="invalid_measurement_context",
            details={"reason": "incorrect_unit", "expected": contract["unit"], "provided": unit},
        )

    boundary = inputs.get("measurement_boundary")
    if boundary is None:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "missing_measurement_boundary"},
        )
    if boundary != contract["measurement_boundary"]:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="invalid_measurement_context",
            details={
                "reason": "incorrect_measurement_boundary",
                "expected": contract["measurement_boundary"],
                "provided": boundary,
            },
        )

    measured = parse_decimal(inputs.get("measured_value"))
    if measured is None:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "missing_or_non_finite_value"},
        )
    # Inherently nonnegative metrics cannot pass with a negative measured value.
    if measured < 0:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="invalid_measurement_context",
            details={
                "reason": "negative_value_not_permitted",
                "measured_value": str(measured),
                "unit": contract["unit"],
            },
        )

    # Time-limited numeric pathways (B1 Option 2, T1 Amber) — missing/expired dates fail.
    valid_until = contract.get("valid_until")
    if valid_until:
        from datetime import date as _date

        try:
            until = _date.fromisoformat(str(valid_until)[:10])
        except ValueError:
            until = None
        period_end_raw = inputs.get("assessment_period_end")
        try:
            period_end = (
                _date.fromisoformat(str(period_end_raw)[:10]) if period_end_raw else None
            )
        except ValueError:
            period_end = None
        if until is not None and period_end is None:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="insufficient_information",
                details={
                    "reason": "numeric_validity_window_requires_assessment_period_end",
                    "valid_until": str(valid_until),
                },
            )
        if until is not None and period_end is not None and period_end > until:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="threshold_not_met",
                details={
                    "reason": "numeric_validity_window_expired",
                    "valid_until": str(valid_until),
                    "assessment_period_end": str(period_end_raw),
                },
            )

    if contract.get("also_requires_efficiency_and_technical_study"):
        if inputs.get("technical_study_demonstrating_impact") is not True:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="insufficient_information",
                details={"reason": "conditioned_measure_requires_technical_study"},
            )
        if inputs.get("applicable_energy_efficiency_requirements_met") is not True:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="insufficient_information",
                details={"reason": "heat_pump_gwp_alone_insufficient_without_efficiency"},
            )

    threshold = parse_decimal(contract["value"])
    assert threshold is not None
    met = compare_decimal(contract["operator"], measured, threshold)
    return RequirementEvaluationResult(
        requirement_id=requirement_id,
        outcome="threshold_met" if met else "threshold_not_met",
        details={
            "operator": contract["operator"],
            "threshold": str(threshold),
            "measured_value": str(measured),
            "unit": contract["unit"],
            "measurement_boundary": contract["measurement_boundary"],
            "source": contract["source"],
            "local_mandatory_numeric": True,
            "note": "local_pilot_numeric_is_not_official_alignment",
        },
    )


def local_numeric_requirement_ids() -> frozenset[str]:
    return frozenset(LOCAL_MANDATORY_NUMERIC.keys())
