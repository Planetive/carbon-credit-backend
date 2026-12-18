"""AND/OR requirement groups and alternative pathways. Outcomes are not compliance."""

from __future__ import annotations

from typing import Sequence

from .results import RequirementEvaluationResult

_BLOCKING = {
    "methodology_blocked",
    "pending_evidence",
    "insufficient_information",
    "manual_judgement_required",
    "unanswered",
    "evidence_insufficient_without_answer",
    "invalid_measurement_context",
}


def _is_positive(outcome: str) -> bool:
    return outcome in {
        "threshold_met",
        "boolean_true",
        "qualitative_met",
        "group_satisfied",
        "pathway_selected",
        "not_applicable_justified",
    }


def _is_negative(outcome: str) -> bool:
    return outcome in {
        "threshold_not_met",
        "boolean_false",
        "qualitative_not_met",
        "group_not_satisfied",
        "not_applicable_context",
    }


def combine_group(
    requirement_id: str,
    logic: str,
    child_results: Sequence[RequirementEvaluationResult],
    *,
    obligation: str = "mandatory",
) -> RequirementEvaluationResult:
    if logic not in {"all", "any", "one_of"}:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="manual_judgement_required",
            details={"reason": "unsupported_or_unspecified_group_logic", "logic": logic, "obligation": obligation},
            child_results=list(child_results),
        )

    outcomes = [child.outcome for child in child_results]
    if not outcomes:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "empty_group", "obligation": obligation},
            child_results=list(child_results),
        )

    if any(o == "methodology_blocked" for o in outcomes):
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="methodology_blocked",
            details={"reason": "child_blocked", "obligation": obligation},
            child_results=list(child_results),
        )

    if logic in {"all"}:
        if any(o in _BLOCKING for o in outcomes):
            # Prefer the most specific blocking signal.
            for preferred in (
                "pending_evidence",
                "manual_judgement_required",
                "evidence_insufficient_without_answer",
                "invalid_measurement_context",
                "insufficient_information",
                "unanswered",
            ):
                if preferred in outcomes:
                    return RequirementEvaluationResult(
                        requirement_id=requirement_id,
                        outcome=preferred,
                        details={"logic": logic, "obligation": obligation},
                        child_results=list(child_results),
                    )
        if all(_is_positive(o) for o in outcomes):
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="group_satisfied",
                details={"logic": logic, "obligation": obligation},
                child_results=list(child_results),
            )
        if any(_is_negative(o) for o in outcomes):
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="group_not_satisfied",
                details={"logic": logic, "obligation": obligation},
                child_results=list(child_results),
            )
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"logic": logic, "obligation": obligation},
            child_results=list(child_results),
        )

    # any / one_of
    if any(_is_positive(o) for o in outcomes):
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="group_satisfied",
            details={"logic": logic, "obligation": obligation, "pathway": "alternative_satisfied"},
            child_results=list(child_results),
        )
    if all(_is_negative(o) for o in outcomes):
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="group_not_satisfied",
            details={"logic": logic, "obligation": obligation},
            child_results=list(child_results),
        )
    if any(o in _BLOCKING for o in outcomes):
        for preferred in (
            "pending_evidence",
            "manual_judgement_required",
            "insufficient_information",
            "unanswered",
            "methodology_blocked",
        ):
            if preferred in outcomes:
                return RequirementEvaluationResult(
                    requirement_id=requirement_id,
                    outcome=preferred,
                    details={"logic": logic, "obligation": obligation},
                    child_results=list(child_results),
                )
    return RequirementEvaluationResult(
        requirement_id=requirement_id,
        outcome="insufficient_information",
        details={"logic": logic, "obligation": obligation},
        child_results=list(child_results),
    )


def select_alternative_pathway(
    requirement_id: str,
    selected_pathway: str | None,
    pathway_results: dict[str, RequirementEvaluationResult],
) -> RequirementEvaluationResult:
    """Choose one alternative compliance pathway. Does not set compliance/alignment."""
    if not selected_pathway:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="insufficient_information",
            details={"reason": "pathway_not_selected"},
            child_results=list(pathway_results.values()),
        )
    if selected_pathway not in pathway_results:
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="invalid_measurement_context",
            details={"reason": "unknown_pathway", "selected_pathway": selected_pathway},
            child_results=list(pathway_results.values()),
        )
    chosen = pathway_results[selected_pathway]
    if _is_positive(chosen.outcome):
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="pathway_selected",
            details={"selected_pathway": selected_pathway, "child_outcome": chosen.outcome},
            child_results=[chosen],
        )
    return RequirementEvaluationResult(
        requirement_id=requirement_id,
        outcome=chosen.outcome,
        details={"selected_pathway": selected_pathway},
        child_results=[chosen],
    )
