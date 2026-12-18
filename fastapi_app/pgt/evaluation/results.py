"""Result types for offline evaluation. Alignment is never determined here."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union


class AlignmentStub:
    """Sentinel: numeric/group evaluation does not determine taxonomy alignment."""

    VALUE = "not_determined"


NUMERIC_PREDICATES = frozenset(
    {
        "threshold_met",
        "threshold_not_met",
        "insufficient_information",
        "invalid_measurement_context",
        "methodology_blocked",
    }
)

REQUIREMENT_OUTCOMES = frozenset(
    {
        "threshold_met",
        "threshold_not_met",
        "boolean_true",
        "boolean_false",
        "qualitative_met",
        "qualitative_not_met",
        "group_satisfied",
        "group_not_satisfied",
        "pathway_selected",
        "manual_judgement_required",
        "insufficient_information",
        "pending_evidence",
        "methodology_blocked",
        "not_applicable_context",
        "not_applicable_justified",
        "invalid_measurement_context",
        "evidence_insufficient_without_answer",
        "unanswered",
    }
)

PATHWAY_OUTCOMES = frozenset(
    {
        "eligibility_met",
        "eligibility_not_met",
        "eligibility_undetermined",
        "contribution_demonstrated",
        "contribution_not_demonstrated",
        "contribution_undetermined",
        "branch_not_applicable",
        "exclusion_triggered",
        "exclusion_clear",
        "exclusion_undetermined",
        "safeguards_satisfied",
        "safeguards_failed",
        "safeguards_undetermined",
        "mss_satisfied",
        "mss_failed",
        "mss_undetermined",
        "mss_reuse_invalid",
        "unsupported_activity",
    }
)


@dataclass(frozen=True)
class NumericPredicateResult:
    pilot_id: str
    predicate: str
    alignment: str = AlignmentStub.VALUE
    details: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.predicate not in NUMERIC_PREDICATES:
            raise ValueError(f"unsupported numeric predicate: {self.predicate}")
        if self.alignment != AlignmentStub.VALUE:
            raise ValueError("numeric evaluation must not determine alignment")


@dataclass(frozen=True)
class RequirementEvaluationResult:
    requirement_id: str
    outcome: str
    alignment: str = AlignmentStub.VALUE
    contribution_class: Optional[str] = None
    compliance: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)
    child_results: List["RequirementEvaluationResult"] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.outcome not in REQUIREMENT_OUTCOMES:
            raise ValueError(f"unsupported outcome: {self.outcome}")
        if self.alignment != AlignmentStub.VALUE:
            raise ValueError("requirement evaluation must not determine alignment")
        if self.contribution_class is not None:
            raise ValueError("requirement evaluation must not set contribution_class")
        if self.compliance is not None:
            raise ValueError("requirement evaluation must not set compliance")


@dataclass(frozen=True)
class PathwayEvaluationResult:
    activity_code: str
    layer: str
    outcome: str
    alignment: str = AlignmentStub.VALUE
    details: Dict[str, Any] = field(default_factory=dict)
    requirement_results: List[RequirementEvaluationResult] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.outcome not in PATHWAY_OUTCOMES:
            raise ValueError(f"unsupported pathway outcome: {self.outcome}")
        if self.alignment != AlignmentStub.VALUE:
            raise ValueError("pathway evaluation must not determine alignment")


@dataclass(frozen=True)
class CombinedActivityResult:
    activity_code: str
    eligibility: PathwayEvaluationResult
    green_contribution: PathwayEvaluationResult
    amber_contribution: PathwayEvaluationResult
    exclusion: PathwayEvaluationResult
    generic_dnsh: PathwayEvaluationResult
    specific_dnsh: PathwayEvaluationResult
    mss: PathwayEvaluationResult
    outstanding_requirements: List[str] = field(default_factory=list)
    blocked_criteria: List[str] = field(default_factory=list)
    evidence_limitations: List[Union[str, Dict[str, Any]]] = field(default_factory=list)
    source_references: Dict[str, Any] = field(default_factory=dict)
    explanation: str = ""
    alignment: str = AlignmentStub.VALUE
    details: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.alignment != AlignmentStub.VALUE:
            raise ValueError("combined activity result must keep alignment not_determined")

    def to_dict(self) -> Dict[str, Any]:
        def _path(p: PathwayEvaluationResult) -> Dict[str, Any]:
            return {
                "layer": p.layer,
                "outcome": p.outcome,
                "alignment": p.alignment,
                "details": p.details,
                "requirement_results": [
                    {
                        "requirement_id": r.requirement_id,
                        "outcome": r.outcome,
                        "alignment": r.alignment,
                        "details": r.details,
                    }
                    for r in p.requirement_results
                ],
            }

        return {
            "activity_code": self.activity_code,
            "eligibility": _path(self.eligibility),
            "green_contribution": _path(self.green_contribution),
            "amber_contribution": _path(self.amber_contribution),
            "exclusion": _path(self.exclusion),
            "generic_dnsh": _path(self.generic_dnsh),
            "specific_dnsh": _path(self.specific_dnsh),
            "mss": _path(self.mss),
            "outstanding_requirements": list(self.outstanding_requirements),
            "blocked_criteria": list(self.blocked_criteria),
            "evidence_limitations": list(self.evidence_limitations),
            "source_references": dict(self.source_references),
            "explanation": self.explanation,
            "alignment": self.alignment,
            "details": dict(self.details),
            "classification_enabled": False,
            "executable": False,
        }
