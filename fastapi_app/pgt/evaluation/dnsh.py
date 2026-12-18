"""Generic and activity-specific DNSH evaluation. Separate layers; no duplicate scoring."""

from __future__ import annotations

from typing import Dict, List, Mapping, Sequence, Set

from .packages import load_shared_framework, question_requirements
from .results import PathwayEvaluationResult, RequirementEvaluationResult

_POSITIVE = {"threshold_met", "boolean_true", "qualitative_met", "not_applicable_justified", "group_satisfied"}
_NEGATIVE = {"threshold_not_met", "boolean_false", "qualitative_not_met", "group_not_satisfied"}
_UNDETERMINED = {
    "insufficient_information",
    "pending_evidence",
    "manual_judgement_required",
    "unanswered",
    "evidence_insufficient_without_answer",
    "invalid_measurement_context",
    "methodology_blocked",
}

# Official PGT environmental objectives covered by generic DNSH.
GENERIC_DNSH_OBJECTIVES = (
    "climate_change_adaptation",
    "sustainable_use_and_protection_of_water_resources",
    "protection_of_healthy_ecosystems_and_biodiversity",
    "pollution_prevention_and_control",
    "promotion_of_circular_economy",
)


def objective_from_requirement_id(requirement_id: str) -> str | None:
    text = requirement_id or ""
    for objective in GENERIC_DNSH_OBJECTIVES:
        token = objective.replace("_", "-")
        if f":{token}:" in text or text.endswith(f":{token}") or f"generic-dnsh:{token}:" in text:
            return objective
    return None


def _required(row: Mapping) -> bool:
    obl = (row.get("obligation") or "not_specified").lower()
    return obl in {"mandatory", "not_specified", "conditional"}


def evaluate_dnsh_layer(
    *,
    activity_code: str,
    layer: str,
    rows: Sequence[Mapping],
    requirement_results: Sequence[RequirementEvaluationResult],
    already_evaluated_ids: Set[str] | None = None,
) -> PathwayEvaluationResult:
    """Evaluate one DNSH layer.

    An empty scored set does **not** auto-pass unless the package explicitly marks
    non-applicability (obligation=explicitly_not_applicable / printed N.A.).
    """
    seen = set(already_evaluated_ids or [])
    by_id = {r.requirement_id: r for r in requirement_results}
    ordered: List[RequirementEvaluationResult] = []
    skipped_duplicate: List[str] = []
    explicit_na_rows = [
        row
        for row in rows
        if (row.get("obligation") or "").lower() == "explicitly_not_applicable"
        or ((row.get("text") or "").strip().upper() in {"N.A.", "NA", "N/A"} and not row.get("counts_as_question"))
    ]
    scored_rows = [r for r in question_requirements(list(rows)) if r["requirement_id"] not in seen]

    for row in rows:
        rid = row["requirement_id"]
        if rid in seen:
            skipped_duplicate.append(rid)
            continue
        if (row.get("obligation") or "").lower() == "explicitly_not_applicable" or (
            (row.get("text") or "").strip().upper() in {"N.A.", "NA", "N/A"} and not row.get("counts_as_question")
        ):
            ordered.append(
                RequirementEvaluationResult(
                    requirement_id=rid,
                    outcome="not_applicable_justified",
                    details={"reason": "explicitly_not_applicable", "source_text": row.get("text")},
                )
            )
            continue
        if rid not in {r["requirement_id"] for r in scored_rows}:
            continue
        ordered.append(by_id.get(rid) or RequirementEvaluationResult(rid, "unanswered"))

    required_results = [
        r
        for r in ordered
        if r.outcome != "not_applicable_justified"
        and any(row["requirement_id"] == r.requirement_id and _required(row) for row in rows)
    ]
    # If obligation omitted on scored questions, treat as required safeguards.
    if not required_results:
        required_results = [r for r in ordered if r.outcome != "not_applicable_justified"]

    # Empty scored set handling.
    if not required_results:
        scored_ids = {r["requirement_id"] for r in scored_rows}
        scored_outcomes = [r for r in ordered if r.requirement_id in scored_ids]
        # Conditional "where relevant" DNSH answered as N/A with justification.
        if scored_outcomes and all(r.outcome == "not_applicable_justified" for r in scored_outcomes):
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="safeguards_satisfied",
                details={
                    "reason": "reviewed_conditional_non_applicability",
                    "na_requirement_ids": [r.requirement_id for r in scored_outcomes],
                    "skipped_duplicates": skipped_duplicate,
                },
                requirement_results=ordered,
            )
        if explicit_na_rows and not scored_rows:
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="safeguards_satisfied",
                details={
                    "reason": "explicit_non_applicability_established",
                    "explicit_na_requirement_ids": [r["requirement_id"] for r in explicit_na_rows],
                    "skipped_duplicates": skipped_duplicate,
                    "note": "empty_scored_set_passes_only_with_explicit_na",
                },
                requirement_results=ordered,
            )
        if not rows:
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="safeguards_undetermined",
                details={
                    "reason": "empty_requirement_set_without_explicit_na",
                    "note": "empty_set_must_not_auto_pass",
                },
                requirement_results=ordered,
            )
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="safeguards_undetermined",
            details={
                "reason": "no_scored_dnsh_without_complete_coverage_proof",
                "skipped_duplicates": skipped_duplicate,
            },
            requirement_results=ordered,
        )

    outcomes = [r.outcome for r in required_results]
    if any(o in _NEGATIVE for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="safeguards_failed",
            details={
                "failed": [r.requirement_id for r in required_results if r.outcome in _NEGATIVE],
                "skipped_duplicates": skipped_duplicate,
                "note": "mandatory_failed_safeguard_prevents_success",
            },
            requirement_results=ordered,
        )
    if any(o in _UNDETERMINED for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="safeguards_undetermined",
            details={
                "outstanding": [r.requirement_id for r in required_results if r.outcome in _UNDETERMINED],
                "skipped_duplicates": skipped_duplicate,
            },
            requirement_results=ordered,
        )
    if all(o in _POSITIVE for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="safeguards_satisfied",
            details={"skipped_duplicates": skipped_duplicate},
            requirement_results=ordered,
        )
    return PathwayEvaluationResult(
        activity_code=activity_code,
        layer=layer,
        outcome="safeguards_undetermined",
        details={"skipped_duplicates": skipped_duplicate},
        requirement_results=ordered,
    )


def evaluate_generic_and_specific_dnsh(
    *,
    activity_code: str,
    specific_rows: Sequence[Mapping],
    generic_results: Sequence[RequirementEvaluationResult],
    specific_results: Sequence[RequirementEvaluationResult],
) -> Dict[str, PathwayEvaluationResult]:
    shared = load_shared_framework()
    generic_rows = shared["generic_dnsh"]["requirements"]
    generic_norm = []
    objectives_present = set()
    for r in generic_rows:
        objective = objective_from_requirement_id(r["requirement_id"])
        if objective:
            objectives_present.add(objective)
        generic_norm.append(
            {
                "requirement_id": r["requirement_id"],
                "obligation": r.get("obligation") or "not_specified",
                "counts_as_question": r.get("counts_as_question", True),
                "evaluation_mode": r.get("evaluation_mode") or "manual_judgement",
                "environmental_objective": objective,
                "text": r.get("text"),
            }
        )
    missing_objectives = [o for o in GENERIC_DNSH_OBJECTIVES if o not in objectives_present]
    generic = evaluate_dnsh_layer(
        activity_code=activity_code,
        layer="generic_dnsh",
        rows=generic_norm,
        requirement_results=generic_results,
    )
    # Attach objective coverage metadata without changing outcome unless incomplete catalogue.
    details = dict(generic.details)
    details["environmental_objectives_present"] = sorted(objectives_present)
    details["environmental_objectives_expected"] = list(GENERIC_DNSH_OBJECTIVES)
    details["environmental_objectives_missing"] = missing_objectives
    if missing_objectives and generic.outcome == "safeguards_satisfied":
        generic = PathwayEvaluationResult(
            activity_code=generic.activity_code,
            layer=generic.layer,
            outcome="safeguards_undetermined",
            details={**details, "reason": "generic_dnsh_objective_coverage_incomplete"},
            requirement_results=generic.requirement_results,
        )
    else:
        generic = PathwayEvaluationResult(
            activity_code=generic.activity_code,
            layer=generic.layer,
            outcome=generic.outcome,
            details=details,
            requirement_results=generic.requirement_results,
        )

    evaluated = {r.requirement_id for r in generic.requirement_results}
    specific = evaluate_dnsh_layer(
        activity_code=activity_code,
        layer="specific_dnsh",
        rows=specific_rows,
        requirement_results=specific_results,
        already_evaluated_ids=evaluated,
    )
    return {"generic_dnsh": generic, "specific_dnsh": specific}
