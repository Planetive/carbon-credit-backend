"""Pathway-level substantial contribution evaluation. Alignment stays not_determined."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .packages import question_requirements
from .results import AlignmentStub, PathwayEvaluationResult, RequirementEvaluationResult


def _parse_iso_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None

_POSITIVE = {
    "threshold_met",
    "boolean_true",
    "qualitative_met",
    "group_satisfied",
    "pathway_selected",
    "not_applicable_justified",
}
_NEGATIVE = {
    "threshold_not_met",
    "boolean_false",
    "qualitative_not_met",
    "group_not_satisfied",
}
_UNDETERMINED = {
    "insufficient_information",
    "pending_evidence",
    "manual_judgement_required",
    "unanswered",
    "evidence_insufficient_without_answer",
    "invalid_measurement_context",
    "methodology_blocked",
    "not_applicable_context",
}


def _obligation(row: Mapping[str, Any]) -> str:
    return (row.get("obligation") or "not_specified").lower()


def _is_mandatory(row: Mapping[str, Any]) -> bool:
    return _obligation(row) == "mandatory"


def _is_recommended(row: Mapping[str, Any]) -> bool:
    return _obligation(row) == "recommended"


def _result_for(
    by_id: Mapping[str, RequirementEvaluationResult],
    requirement_id: str,
) -> RequirementEvaluationResult:
    return by_id.get(requirement_id) or RequirementEvaluationResult(requirement_id, "unanswered")


def _combine_member_outcomes(outcomes: Sequence[str], *, logic: str) -> str:
    """Combine child outcomes into group_satisfied / group_not_satisfied / undetermined-like token."""
    if not outcomes:
        return "unanswered"
    if logic in {"any", "one_of"}:
        if any(o in _POSITIVE for o in outcomes):
            return "group_satisfied"
        if any(o == "methodology_blocked" for o in outcomes) and all(
            o in _NEGATIVE or o == "methodology_blocked" for o in outcomes
        ):
            return "methodology_blocked"
        if all(o in _NEGATIVE for o in outcomes):
            return "group_not_satisfied"
        if any(o == "methodology_blocked" for o in outcomes):
            return "methodology_blocked"
        return "unanswered"
    # all
    if any(o == "methodology_blocked" for o in outcomes):
        return "methodology_blocked"
    if any(o in _UNDETERMINED for o in outcomes):
        return "unanswered"
    if any(o in _NEGATIVE for o in outcomes):
        return "group_not_satisfied"
    if all(o in _POSITIVE for o in outcomes):
        return "group_satisfied"
    return "unanswered"


def _evaluate_pathway_groups(
    *,
    activity_code: str,
    layer: str,
    pathway_groups: Sequence[Mapping[str, Any]],
    by_id: Mapping[str, RequirementEvaluationResult],
    ordered: List[RequirementEvaluationResult],
) -> PathwayEvaluationResult:
    """OR across pathway groups; each group uses its own all/any logic and optional nested_any."""
    group_outcomes: List[str] = []
    group_details: List[Dict[str, Any]] = []
    for group in pathway_groups:
        gid = str(group.get("id") or "group")
        logic = str(group.get("logic") or "all")
        members = list(group.get("members") or [])
        nested_any = list(group.get("nested_any") or [])
        member_outcomes = [_result_for(by_id, mid).outcome for mid in members]
        core = _combine_member_outcomes(member_outcomes, logic=logic)
        if nested_any:
            nested_outcomes = [_result_for(by_id, mid).outcome for mid in nested_any]
            nested = _combine_member_outcomes(nested_outcomes, logic="any")
            if core == "group_satisfied" and nested == "group_satisfied":
                combined = "group_satisfied"
            elif core == "methodology_blocked" or nested == "methodology_blocked":
                combined = "methodology_blocked"
            elif core == "group_not_satisfied" or nested == "group_not_satisfied":
                combined = "group_not_satisfied"
            else:
                combined = "unanswered"
        else:
            combined = core
        group_outcomes.append(combined)
        group_details.append(
            {
                "id": gid,
                "logic": logic,
                "outcome": combined,
                "members": members,
                "nested_any": nested_any,
            }
        )

    # Top-level OR across groups — a blocked group does not defeat a satisfied alternative group.
    if any(o == "group_satisfied" for o in group_outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_demonstrated",
            details={
                "logic": "pathway_groups_any",
                "pathway_groups": group_details,
                "note": "satisfied_pathway_group_does_not_require_other_groups",
            },
            requirement_results=ordered,
        )
    if any(o == "methodology_blocked" for o in group_outcomes) and all(
        o in {"group_not_satisfied", "methodology_blocked"} for o in group_outcomes
    ):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_undetermined",
            details={
                "logic": "pathway_groups_any",
                "reason": "blocked_or_unresolved_discrepancy",
                "pathway_groups": group_details,
                "blocked_requirement_ids": [
                    mid
                    for g in pathway_groups
                    for mid in list(g.get("members") or []) + list(g.get("nested_any") or [])
                    if _result_for(by_id, mid).outcome == "methodology_blocked"
                ],
            },
            requirement_results=ordered,
        )
    if all(o == "group_not_satisfied" for o in group_outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_not_demonstrated",
            details={"logic": "pathway_groups_any", "pathway_groups": group_details},
            requirement_results=ordered,
        )
    if any(o == "methodology_blocked" for o in group_outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_undetermined",
            details={
                "logic": "pathway_groups_any",
                "reason": "blocked_or_unresolved_discrepancy",
                "pathway_groups": group_details,
            },
            requirement_results=ordered,
        )
    return PathwayEvaluationResult(
        activity_code=activity_code,
        layer=layer,
        outcome="contribution_undetermined",
        details={"logic": "pathway_groups_any", "pathway_groups": group_details},
        requirement_results=ordered,
    )


def combine_contribution_branch(
    *,
    activity_code: str,
    layer: str,
    branch_rows: Sequence[Mapping[str, Any]],
    requirement_results: Sequence[RequirementEvaluationResult],
    logic: str = "all",
    assessment_period_end: Optional[str] = None,
    pathway_valid_until: Optional[str] = None,
    pathway_groups: Optional[Sequence[Mapping[str, Any]]] = None,
) -> PathwayEvaluationResult:
    """Combine scored branch requirements into a pathway contribution outcome.

    Recommended failures do not by themselves defeat a branch.
    Failed alternative members under logic=any do not defeat a satisfied alternative.
    Blocked alternatives under logic=any do not defeat a satisfied alternative.
    Blocked / unanswered mandatory items under logic=all keep the branch undetermined.
    """
    # Printed sunset windows (e.g. T8 Amber PHEV until 2030) — do not invent dates.
    # Missing / invalid period_end must not bypass a time-limited pathway (PGT.10A.1 / p.23).
    valid_until = _parse_iso_date(pathway_valid_until)
    period_end = _parse_iso_date(assessment_period_end)
    if valid_until is not None:
        if period_end is None:
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="contribution_undetermined",
                details={
                    "reason": "pathway_validity_window_requires_assessment_period_end",
                    "pathway_valid_until": valid_until.isoformat(),
                    "assessment_period_end": assessment_period_end,
                },
                requirement_results=list(requirement_results),
            )
        if period_end > valid_until:
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="contribution_not_demonstrated",
                details={
                    "reason": "pathway_validity_window_expired",
                    "pathway_valid_until": valid_until.isoformat(),
                    "assessment_period_end": period_end.isoformat(),
                },
                requirement_results=list(requirement_results),
            )

    questions = question_requirements(list(branch_rows))
    if not questions and any(
        (r.get("text") or "").strip().upper() in {"N.A.", "NA", "N/A"}
        or r.get("evaluation_mode") == "non_question"
        for r in branch_rows
    ):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="branch_not_applicable",
            alignment=AlignmentStub.VALUE,
            details={"reason": "printed_not_applicable"},
            requirement_results=list(requirement_results),
        )

    by_id = {r.requirement_id: r for r in requirement_results}
    ordered: List[RequirementEvaluationResult] = []
    for row in questions:
        rid = row["requirement_id"]
        if rid in by_id:
            ordered.append(by_id[rid])
        else:
            ordered.append(
                RequirementEvaluationResult(
                    requirement_id=rid,
                    outcome="unanswered",
                    details={"obligation": _obligation(row)},
                )
            )

    if not ordered:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_undetermined",
            details={"reason": "no_scored_requirements"},
            requirement_results=ordered,
        )

    # Nested printed pathways (B2 residential/commercial/certification, W3 amber digestate, etc.).
    if pathway_groups:
        return _evaluate_pathway_groups(
            activity_code=activity_code,
            layer=layer,
            pathway_groups=pathway_groups,
            by_id=by_id,
            ordered=ordered,
        )

    # Separate mandatory vs recommended for contribution defeat logic.
    mandatory_rows = [r for r in questions if _is_mandatory(r)]
    # Treat not_specified substantial contribution criteria as required for demonstration
    # unless explicitly recommended/illustrative/explicitly_not_applicable.
    required_rows = [
        r
        for r in questions
        if _obligation(r) in {"mandatory", "not_specified", "conditional"}
        and _obligation(r) not in {"recommended", "illustrative", "explicitly_not_applicable"}
    ]
    recommended_rows = [r for r in questions if _is_recommended(r)]

    def results_for(rows: Iterable[Mapping[str, Any]]) -> List[RequirementEvaluationResult]:
        return [_result_for(by_id, r["requirement_id"]) for r in rows]

    required_results = results_for(required_rows) if required_rows else ordered
    outcomes = [r.outcome for r in required_results]

    # Branch-level package logic is authoritative when set (PGT.10A.1).
    # Do not let a single requirement's printed `logic=any` override an explicit
    # branch `logic=all` (e.g. E5 lifecycle AND feedstock).
    branch_logic = logic if logic in {"all", "any", "one_of"} else "all"
    if logic not in {"all", "any", "one_of"}:
        for row in branch_rows:
            if row.get("logic") in {"all", "any", "one_of"} and row.get("counts_as_question"):
                branch_logic = row["logic"]
                break
    # Green M2 parent uses logic=all across clinker AND cement.
    if activity_code == "M2" and layer == "green":
        branch_logic = "all"
    if activity_code == "W5" and layer == "green":
        branch_logic = "all"
    if activity_code == "E5" and layer == "green":
        branch_logic = "all"

    if branch_logic in {"any", "one_of"}:
        # Blocked alternatives must not defeat a satisfied alternative pathway.
        if any(o in _POSITIVE for o in outcomes):
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="contribution_demonstrated",
                details={
                    "logic": branch_logic,
                    "note": "failed_or_blocked_alternative_does_not_invalidate_satisfied_alternative",
                    "recommended_unsatisfied": [
                        r.requirement_id
                        for r in results_for(recommended_rows)
                        if r.outcome in _NEGATIVE or r.outcome in _UNDETERMINED
                    ],
                },
                requirement_results=ordered,
            )
        if any(o == "methodology_blocked" for o in outcomes) and all(
            o in _NEGATIVE or o == "methodology_blocked" for o in outcomes
        ):
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="contribution_undetermined",
                details={
                    "logic": branch_logic,
                    "reason": "blocked_or_unresolved_discrepancy",
                    "blocked_requirement_ids": [
                        r.requirement_id for r in required_results if r.outcome == "methodology_blocked"
                    ],
                },
                requirement_results=ordered,
            )
        if all(o in _NEGATIVE for o in outcomes):
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="contribution_not_demonstrated",
                details={"logic": branch_logic},
                requirement_results=ordered,
            )
        if any(o == "methodology_blocked" for o in outcomes):
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer=layer,
                outcome="contribution_undetermined",
                details={
                    "logic": branch_logic,
                    "reason": "blocked_or_unresolved_discrepancy",
                    "blocked_requirement_ids": [
                        r.requirement_id for r in required_results if r.outcome == "methodology_blocked"
                    ],
                },
                requirement_results=ordered,
            )
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_undetermined",
            details={"logic": branch_logic},
            requirement_results=ordered,
        )

    # AND / all — blocked mandatory keeps the branch undetermined.
    if any(o == "methodology_blocked" for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_undetermined",
            details={
                "reason": "blocked_or_unresolved_discrepancy",
                "logic": "all",
                "blocked_requirement_ids": [
                    r.requirement_id for r in required_results if r.outcome == "methodology_blocked"
                ],
            },
            requirement_results=ordered,
        )

    if any(o in _UNDETERMINED for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_undetermined",
            details={
                "logic": "all",
                "outstanding": [r.requirement_id for r in required_results if r.outcome in _UNDETERMINED],
            },
            requirement_results=ordered,
        )
    if any(o in _NEGATIVE for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_not_demonstrated",
            details={"logic": "all"},
            requirement_results=ordered,
        )
    if all(o in _POSITIVE for o in outcomes):
        rec_fail = [r.requirement_id for r in results_for(recommended_rows) if r.outcome in _NEGATIVE]
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer=layer,
            outcome="contribution_demonstrated",
            details={
                "logic": "all",
                "recommended_not_satisfied": rec_fail,
                "note": "recommended_failure_does_not_defeat_mandatory_demonstration",
            },
            requirement_results=ordered,
        )
    return PathwayEvaluationResult(
        activity_code=activity_code,
        layer=layer,
        outcome="contribution_undetermined",
        details={"logic": "all"},
        requirement_results=ordered,
    )


def evaluate_eligibility(
    *,
    activity_code: str,
    supported: bool,
    activity_card_present: bool,
    eligibility_result: Optional[RequirementEvaluationResult] = None,
) -> PathwayEvaluationResult:
    if not supported:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="unsupported_activity",
            details={"reason": "activity_not_in_offline_package_set"},
        )
    if not activity_card_present:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="eligibility_not_met",
            details={"reason": "activity_card_missing"},
        )
    if eligibility_result is None:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="eligibility_undetermined",
            details={"reason": "eligibility_not_reviewed"},
        )
    if eligibility_result.outcome in _POSITIVE:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="eligibility_met",
            requirement_results=[eligibility_result],
        )
    if eligibility_result.outcome in _NEGATIVE:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="eligibility_not_met",
            requirement_results=[eligibility_result],
        )
    return PathwayEvaluationResult(
        activity_code=activity_code,
        layer="eligibility",
        outcome="eligibility_undetermined",
        requirement_results=[eligibility_result],
    )


def evaluate_exclusion(
    *,
    activity_code: str,
    exclusion_rows: Sequence[Mapping[str, Any]],
    requirement_results: Sequence[RequirementEvaluationResult],
) -> PathwayEvaluationResult:
    """Red/exclusion findings. Missing Green information must not invent Red."""
    questions = question_requirements(list(exclusion_rows))
    by_id = {r.requirement_id: r for r in requirement_results}
    ordered = []
    for row in questions:
        ordered.append(
            by_id.get(row["requirement_id"])
            or RequirementEvaluationResult(row["requirement_id"], "unanswered")
        )
    if not ordered:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="exclusion",
            outcome="exclusion_clear",
            details={"reason": "no_exclusion_questions"},
            requirement_results=ordered,
        )
    # Exclusion triggered only when an exclusion condition is affirmatively met.
    if any(r.outcome in {"boolean_true", "qualitative_met", "threshold_met"} for r in ordered):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="exclusion",
            outcome="exclusion_triggered",
            details={"triggered": [r.requirement_id for r in ordered if r.outcome in _POSITIVE]},
            requirement_results=ordered,
        )
    if any(r.outcome in _UNDETERMINED for r in ordered):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="exclusion",
            outcome="exclusion_undetermined",
            details={"outstanding": [r.requirement_id for r in ordered if r.outcome in _UNDETERMINED]},
            requirement_results=ordered,
        )
    return PathwayEvaluationResult(
        activity_code=activity_code,
        layer="exclusion",
        outcome="exclusion_clear",
        requirement_results=ordered,
    )
