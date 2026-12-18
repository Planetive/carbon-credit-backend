"""Allowlisted numeric pilot evaluation using Decimal. Never determines alignment."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Set

from .conditions import evaluate_typed_conditions
from .operators import compare_decimal, parse_decimal
from .pilots import PILOT_ALLOWLIST, load_pilot_definitions
from .results import AlignmentStub, NumericPredicateResult


def evaluate_numeric_pilot(
    pilot_id: str,
    inputs: Mapping[str, Any],
    *,
    blocked_requirement_ids: Optional[Set[str]] = None,
) -> NumericPredicateResult:
    """Evaluate one allowlisted pilot. Rejects non-allowlisted IDs.

    Full measurement context is required explicitly. Generic context_confirmed alone
    does not imply reporting-period match, measurement boundary, or applicability flags.
    """
    if pilot_id not in PILOT_ALLOWLIST:
        raise ValueError(f"pilot is not allowlisted: {pilot_id}")

    pilots = load_pilot_definitions()
    pilot = pilots[pilot_id]
    requirement_id = pilot["requirement_id"]
    blocked = set(blocked_requirement_ids or [])

    if requirement_id in blocked:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="methodology_blocked",
            alignment=AlignmentStub.VALUE,
            details={"requirement_id": requirement_id, "reason": "requirement_blocked"},
        )

    context = {
        "activity_code": inputs.get("activity_code", pilot["activity_code"]),
        "metric": inputs.get("metric", pilot["metric"]),
        "unit": inputs.get("unit"),
        "measurement_boundary": inputs.get("measurement_boundary"),
        "context_confirmed": inputs.get("context_confirmed"),
        # Explicit for every pilot — especially M2 clinker and cement intensities.
        "reporting_period_matched": inputs.get("reporting_period_matched"),
        "uses_pcaf_attributed_emissions": inputs.get("uses_pcaf_attributed_emissions"),
        "clinker_production": inputs.get("clinker_production"),
        "cement_production": inputs.get("cement_production"),
        "electric_arc_furnace": inputs.get("electric_arc_furnace"),
        "insulation_product": inputs.get("insulation_product"),
        "hydrogen_electricity": inputs.get("hydrogen_electricity"),
        "material_recovery_green_process": inputs.get("material_recovery_green_process"),
    }

    if inputs.get("unit") == "incompatible_unit":
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="invalid_measurement_context",
            details={"reason": "incompatible_unit"},
        )

    if context.get("context_confirmed") is False:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="insufficient_information",
            details={"reason": "context_not_confirmed"},
        )
    if context.get("context_confirmed") is None:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="insufficient_information",
            details={"reason": "context_missing"},
        )

    # Reporting-period matching must be explicit for all quantitative pilots.
    if context.get("reporting_period_matched") is None:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="insufficient_information",
            details={
                "reason": "reporting_period_matched_required",
                "pilot_id": pilot_id,
                "note": "context_confirmed_does_not_imply_reporting_period_match",
            },
        )
    if context.get("reporting_period_matched") is False:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="invalid_measurement_context",
            details={"reason": "reporting_period_not_matched"},
        )

    if context.get("unit") is None:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="insufficient_information",
            details={"reason": "missing_unit"},
        )
    if context.get("unit") != pilot["unit"]:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="invalid_measurement_context",
            details={"reason": "incorrect_unit", "expected": pilot["unit"], "provided": context.get("unit")},
        )

    if context.get("measurement_boundary") is None:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="insufficient_information",
            details={"reason": "missing_measurement_boundary"},
        )
    if context.get("measurement_boundary") != pilot["measurement_boundary"]:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="invalid_measurement_context",
            details={
                "reason": "incorrect_measurement_boundary",
                "expected": pilot["measurement_boundary"],
                "provided": context.get("measurement_boundary"),
            },
        )

    if context.get("uses_pcaf_attributed_emissions") is True:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="invalid_measurement_context",
            details={"reason": "pcaf_attributed_emissions_not_permitted"},
        )
    if context.get("uses_pcaf_attributed_emissions") is None:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="insufficient_information",
            details={"reason": "pcaf_attribution_status_required"},
        )

    applicability = evaluate_typed_conditions(pilot["typed_conditions"], context, logic="all")
    if applicability == "not_met":
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="invalid_measurement_context",
            details={"reason": "applicability_not_met"},
        )
    if applicability == "insufficient_information":
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="insufficient_information",
            details={"reason": "applicability_or_context_incomplete"},
        )

    measured = parse_decimal(inputs.get("measured_value"))
    if measured is None:
        raw = inputs.get("measured_value")
        if raw == 0 or raw == "0" or raw == 0.0:
            measured = parse_decimal("0")
        else:
            return NumericPredicateResult(
                pilot_id=pilot_id,
                predicate="insufficient_information",
                details={"reason": "missing_or_non_finite_value"},
            )

    threshold = parse_decimal(pilot["value"])
    if threshold is None:
        return NumericPredicateResult(
            pilot_id=pilot_id,
            predicate="methodology_blocked",
            details={"reason": "threshold_not_numeric"},
        )

    met = compare_decimal(pilot["operator"], measured, threshold)
    return NumericPredicateResult(
        pilot_id=pilot_id,
        predicate="threshold_met" if met else "threshold_not_met",
        details={
            "operator": pilot["operator"],
            "threshold": str(threshold),
            "measured_value": str(measured),
            "unit": pilot["unit"],
            "measurement_boundary": pilot["measurement_boundary"],
            "reporting_period_matched": True,
            "alignment_note": "numeric_predicate_is_not_alignment",
        },
    )


def enrich_legacy_5a1_vector_inputs(pilot_id: str, inputs: Mapping[str, Any]) -> dict:
    """Explicit enrichment used only when replaying historical 5A1 vectors.

    This is not an engine default and must not be used to bypass measurement integrity
    for new assessments.
    """
    pilot = load_pilot_definitions()[pilot_id]
    out = dict(inputs)
    if out.get("context_confirmed") is True:
        out.setdefault("measurement_boundary", pilot["measurement_boundary"])
        out.setdefault("reporting_period_matched", True)
        out.setdefault("uses_pcaf_attributed_emissions", False)
        for condition in pilot.get("typed_conditions") or []:
            if condition.get("type") == "applicability_flag":
                out.setdefault(condition["key"], condition.get("value", True))
        out.setdefault("metric", pilot["metric"])
        out.setdefault("activity_code", pilot["activity_code"])
    return out
