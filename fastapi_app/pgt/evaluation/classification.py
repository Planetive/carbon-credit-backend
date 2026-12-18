"""Offline reviewed taxonomy classification prototype (PGT.5B.3).

Proposed labels are internal research outcomes — not official/reportable results.
Not mounted on FastAPI routes. Does not persist classifications.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Set
from uuid import uuid4

from .activity_assessment import ActivityAssessmentEngine
from .packages import SUPPORTED_ACTIVITY_CODES, load_activity_package, question_requirements
from .results import AlignmentStub, CombinedActivityResult

ENGINE_VERSION = "pgt-5b3-classification-engine.1"
METHODOLOGY_VERSION = "pgt-methodology-2025.2a"
CANDIDATE_VERSION = "pgt-decision-rules-2025.2a-candidate.3"

# Activities retained incomplete until methodology/eligibility gaps are closed.
INCOMPLETE_ACTIVITIES = frozenset({"W5", "M2"})
# Local-pilot classifiable set (PGT.5C + PGT.9A + PGT.9B). Still not official/reportable.
PRIORITY_CLASSIFIABLE = frozenset(
    {
        "E1",
        "E2",
        "E4",
        "E10",
        "E11",
        "E12",
        "T2",
        "T8",
        "M7",
        "W2",
        "B2",
        "B3",
        "E8",
        "W3",
        "W4",
        "B1",
        "E5",
        "T1",
        "M6",
        "M8",
    }
)

PROPOSED_OUTCOMES = frozenset(
    {
        "green_aligned",
        "amber_aligned",
        "not_aligned",
        "not_eligible",
        "undetermined",
        "methodology_blocked",
        "unsupported_activity",
    }
)

# Mapping to official PGT printed category terminology (proposed only).
OFFICIAL_TERMINOLOGY_MAP = {
    "green_aligned": {
        "pgt_category": "Green",
        "description": "Proposed substantial contribution under Green criteria with safeguards satisfied",
        "official_status": "proposed_internal_only",
    },
    "amber_aligned": {
        "pgt_category": "Amber",
        "description": "Proposed substantial contribution under Amber/transition criteria with safeguards satisfied",
        "official_status": "proposed_internal_only",
    },
    "not_aligned": {
        "pgt_category": "Not aligned / does not meet Green or Amber contribution",
        "description": "Contribution not demonstrated or exclusion triggered; not a Red inference from missing Green alone",
        "official_status": "proposed_internal_only",
    },
    "not_eligible": {
        "pgt_category": "Not eligible",
        "description": "Activity card / technology / financed purpose / scope eligibility failed",
        "official_status": "proposed_internal_only",
    },
    "undetermined": {
        "pgt_category": "Undetermined",
        "description": "Mandatory information, applicability or safeguards incomplete",
        "official_status": "proposed_internal_only",
    },
    "methodology_blocked": {
        "pgt_category": "Methodology blocked",
        "description": "Unresolved regulatory discrepancy blocks determination on the relevant pathway",
        "official_status": "proposed_internal_only",
    },
    "unsupported_activity": {
        "pgt_category": "Unsupported activity",
        "description": "Activity outside the offline validated package set for this prototype",
        "official_status": "proposed_internal_only",
    },
}


def _branch_blocked_ids(assessment: CombinedActivityResult, branch: str) -> List[str]:
    package = load_activity_package(assessment.activity_code) if assessment.activity_code in SUPPORTED_ACTIVITY_CODES else None
    if package is None:
        return list(assessment.blocked_criteria)
    rows = package["branches"].get(branch, {}).get("requirements") or []
    branch_ids = {r["requirement_id"] for r in rows}
    return sorted(rid for rid in assessment.blocked_criteria if rid in branch_ids)


def _safeguards_ok(assessment: CombinedActivityResult) -> bool:
    return (
        assessment.generic_dnsh.outcome == "safeguards_satisfied"
        and assessment.specific_dnsh.outcome == "safeguards_satisfied"
        and assessment.mss.outcome == "mss_satisfied"
    )


def _safeguards_failed(assessment: CombinedActivityResult) -> bool:
    return (
        assessment.generic_dnsh.outcome == "safeguards_failed"
        or assessment.specific_dnsh.outcome == "safeguards_failed"
        or assessment.mss.outcome == "mss_failed"
    )


def propose_classification(assessment: CombinedActivityResult) -> Dict[str, Any]:
    """Deterministic proposed outcome from a CombinedActivityResult."""
    code = assessment.activity_code

    if assessment.eligibility.outcome == "unsupported_activity" or code not in SUPPORTED_ACTIVITY_CODES:
        return _proposal("unsupported_activity", assessment, pathway=None, reasons=["unsupported_activity"])

    if code in INCOMPLETE_ACTIVITIES:
        # May still surface methodology_blocked / undetermined / not_eligible — never green/amber aligned.
        pass

    if assessment.eligibility.outcome == "eligibility_not_met":
        return _proposal("not_eligible", assessment, pathway=None, reasons=["eligibility_not_met"])

    if assessment.eligibility.outcome != "eligibility_met":
        return _proposal(
            "undetermined",
            assessment,
            pathway=None,
            reasons=["eligibility_undetermined"],
            force_incomplete=code in INCOMPLETE_ACTIVITIES,
        )

    if assessment.exclusion.outcome == "exclusion_triggered":
        return _proposal(
            "not_aligned",
            assessment,
            pathway=None,
            reasons=["exclusion_triggered"],
            note="exclusion_is_not_inferred_from_failed_green_alone",
            force_incomplete=code in INCOMPLETE_ACTIVITIES,
        )

    if assessment.exclusion.outcome == "exclusion_undetermined":
        return _proposal(
            "undetermined",
            assessment,
            pathway=None,
            reasons=["exclusion_undetermined"],
            force_incomplete=code in INCOMPLETE_ACTIVITIES,
        )

    if _safeguards_failed(assessment):
        return _proposal(
            "not_aligned",
            assessment,
            pathway=None,
            reasons=["safeguard_failed"],
            note="failed_safeguards_do_not_create_red_label",
            force_incomplete=code in INCOMPLETE_ACTIVITIES,
        )

    if not _safeguards_ok(assessment):
        return _proposal(
            "undetermined",
            assessment,
            pathway=None,
            reasons=["safeguards_undetermined"],
            force_incomplete=code in INCOMPLETE_ACTIVITIES,
        )

    green_blocked = _branch_blocked_ids(assessment, "green")
    amber_blocked = _branch_blocked_ids(assessment, "amber")

    # Green pathway — amber-only blockers must not invalidate green.
    # Under OR / pathway_groups, a satisfied alternative is not defeated by a sibling
    # blocked alternative (contribution already ignored those blockers).
    if assessment.green_contribution.outcome == "contribution_demonstrated":
        if code in INCOMPLETE_ACTIVITIES:
            return _proposal(
                "undetermined",
                assessment,
                pathway="green",
                reasons=["activity_retained_incomplete_for_5b3"],
                force_incomplete=True,
            )
        reasons = ["green_contribution_and_safeguards"]
        if green_blocked:
            reasons.append("unused_blocked_green_alternatives_ignored_under_or_logic")
        return _proposal(
            "green_aligned",
            assessment,
            pathway="green",
            reasons=reasons,
            branch_blocked=green_blocked or None,
        )

    # Amber pathway — green failure alone does not invent Red; evaluate amber independently.
    # Same OR semantics: blocked unused amber alternatives do not defeat a demonstrated path.
    if assessment.amber_contribution.outcome == "contribution_demonstrated":
        if code in INCOMPLETE_ACTIVITIES:
            return _proposal(
                "undetermined",
                assessment,
                pathway="amber",
                reasons=["activity_retained_incomplete_for_5b3"],
                force_incomplete=True,
            )
        reasons = ["amber_contribution_and_safeguards"]
        if amber_blocked:
            reasons.append("unused_blocked_amber_alternatives_ignored_under_or_logic")
        return _proposal(
            "amber_aligned",
            assessment,
            pathway="amber",
            reasons=reasons,
            branch_blocked=amber_blocked or None,
        )

    if assessment.amber_contribution.outcome == "branch_not_applicable":
        # Only green was applicable.
        if assessment.green_contribution.outcome == "contribution_not_demonstrated":
            return _proposal(
                "not_aligned",
                assessment,
                pathway="green",
                reasons=["green_not_demonstrated"],
                force_incomplete=code in INCOMPLETE_ACTIVITIES,
            )
        if amber_blocked and assessment.green_contribution.outcome != "contribution_demonstrated":
            # Unrelated amber blockers do not force methodology_blocked on green-only cards.
            pass

    if assessment.green_contribution.outcome == "contribution_not_demonstrated" and assessment.amber_contribution.outcome in {
        "contribution_not_demonstrated",
        "branch_not_applicable",
    }:
        return _proposal(
            "not_aligned",
            assessment,
            pathway=None,
            reasons=["contribution_not_demonstrated"],
            force_incomplete=code in INCOMPLETE_ACTIVITIES,
        )

    # Amber blocked while green undetermined → undetermined / methodology blocked on amber relevance only.
    if amber_blocked and assessment.amber_contribution.outcome == "contribution_undetermined":
        if assessment.green_contribution.outcome in {"contribution_undetermined", "contribution_not_demonstrated"}:
            return _proposal(
                "methodology_blocked" if assessment.green_contribution.outcome != "contribution_demonstrated" else "undetermined",
                assessment,
                pathway="amber",
                reasons=["amber_blocked_and_no_independent_green_alignment"],
                branch_blocked=amber_blocked,
                force_incomplete=code in INCOMPLETE_ACTIVITIES,
            )

    # Green branch blocked under AND (or all pathway groups unresolved) with no independent amber.
    green_details = assessment.green_contribution.details or {}
    if (
        green_blocked
        and assessment.green_contribution.outcome == "contribution_undetermined"
        and green_details.get("reason") == "blocked_or_unresolved_discrepancy"
        and assessment.amber_contribution.outcome
        in {"contribution_undetermined", "contribution_not_demonstrated", "branch_not_applicable"}
    ):
        return _proposal(
            "methodology_blocked",
            assessment,
            pathway="green",
            reasons=["green_branch_methodology_blocked"],
            branch_blocked=green_blocked,
            force_incomplete=code in INCOMPLETE_ACTIVITIES,
        )

    return _proposal(
        "undetermined",
        assessment,
        pathway=None,
        reasons=["contribution_or_applicability_incomplete"],
        force_incomplete=code in INCOMPLETE_ACTIVITIES,
    )


def _proposal(
    outcome: str,
    assessment: CombinedActivityResult,
    *,
    pathway: Optional[str],
    reasons: List[str],
    branch_blocked: Optional[List[str]] = None,
    note: Optional[str] = None,
    force_incomplete: bool = False,
) -> Dict[str, Any]:
    if force_incomplete and outcome in {"green_aligned", "amber_aligned"}:
        outcome = "undetermined"
        reasons = list(reasons) + ["positive_alignment_suppressed_for_incomplete_activity"]
    if outcome not in PROPOSED_OUTCOMES:
        raise ValueError(outcome)
    return {
        "proposed_outcome": outcome,
        "official_terminology": OFFICIAL_TERMINOLOGY_MAP[outcome],
        "contribution_pathway": pathway,
        "reasons": reasons,
        "branch_blocked_requirement_ids": branch_blocked or [],
        "note": note,
        "review_status": "system_proposed",
        "approval_status": "not_approved",
        "reportable": False,
        "official": False,
        "alignment_persistence": False,
    }


@dataclass
class ClassificationProposal:
    proposal_id: str
    activity_code: str
    proposed_outcome: str
    dimensions: Dict[str, Any]
    assessment: Dict[str, Any]
    audit: Dict[str, Any]
    proposal_meta: Dict[str, Any]
    engine_version: str = ENGINE_VERSION
    methodology_version: str = METHODOLOGY_VERSION
    candidate_version: str = CANDIDATE_VERSION
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "activity_code": self.activity_code,
            "proposed_outcome": self.proposed_outcome,
            "dimensions": self.dimensions,
            "assessment": self.assessment,
            "audit": self.audit,
            "proposal_meta": self.proposal_meta,
            "engine_version": self.engine_version,
            "methodology_version": self.methodology_version,
            "candidate_version": self.candidate_version,
            "created_at": self.created_at,
            "immutable_snapshot_contract": {
                "snapshot_kind": "pgt_classification_proposal_v1",
                "mutable": False,
                "persistable_in_5b3": False,
                "requires_reviewer_approval_for_any_future_persistence": True,
            },
        }


class ClassificationEngine:
    """Offline classification service built on ActivityAssessmentEngine."""

    def __init__(self, assessment_engine: Optional[ActivityAssessmentEngine] = None) -> None:
        self.assessments = assessment_engine or ActivityAssessmentEngine()

    def classify(
        self,
        activity_code: str,
        *,
        requirement_inputs: Optional[Mapping[str, Mapping[str, Any]]] = None,
        eligibility_context: Optional[Mapping[str, Any]] = None,
        mss_reuse_context: Optional[Mapping[str, Any]] = None,
        numeric_inputs: Optional[Mapping[str, Any]] = None,
        evidence_references: Optional[List[Dict[str, Any]]] = None,
        preparer_id: Optional[str] = None,
        assessment_revision_id: Optional[str] = None,
    ) -> ClassificationProposal:
        assessment = self.assessments.assess_activity(
            activity_code,
            requirement_inputs=requirement_inputs,
            eligibility_context=eligibility_context,
            mss_reuse_context=mss_reuse_context,
        )
        proposal_meta = propose_classification(assessment)
        dimensions = {
            "activity_eligibility": assessment.eligibility.outcome,
            "green_substantial_contribution": assessment.green_contribution.outcome,
            "amber_substantial_contribution": assessment.amber_contribution.outcome,
            "exclusion_findings": assessment.exclusion.outcome,
            "environmental_safeguards": {
                "generic_dnsh": assessment.generic_dnsh.outcome,
                "specific_dnsh": assessment.specific_dnsh.outcome,
            },
            "social_safeguards": assessment.mss.outcome,
            "final_taxonomy_alignment_proposed": proposal_meta["proposed_outcome"],
            "final_taxonomy_alignment_official": AlignmentStub.VALUE,
            "review_and_approval_status": {
                "system_proposed": True,
                "reviewer_approved": False,
                "approval_status": "not_approved",
            },
        }
        audit = {
            "decision_explanation": assessment.explanation,
            "proposal_explanation": _proposal_explanation(proposal_meta, assessment),
            "source_references": assessment.source_references,
            "evaluated_criteria": _evaluated_criteria(assessment),
            "numeric_inputs_and_comparisons": numeric_inputs or _extract_numeric(assessment),
            "evidence_references": evidence_references or [],
            "evidence_limitations": assessment.evidence_limitations,
            "outstanding_requirements": assessment.outstanding_requirements,
            "blocked_criteria": assessment.blocked_criteria,
            "methodology_version": METHODOLOGY_VERSION,
            "candidate_version": CANDIDATE_VERSION,
            "engine_version": ENGINE_VERSION,
            "preparer_id": preparer_id,
            "assessment_revision_id": assessment_revision_id,
        }
        return ClassificationProposal(
            proposal_id=str(uuid4()),
            activity_code=assessment.activity_code,
            proposed_outcome=proposal_meta["proposed_outcome"],
            dimensions=dimensions,
            assessment=assessment.to_dict(),
            audit=audit,
            proposal_meta=proposal_meta,
        )


def _proposal_explanation(meta: Dict[str, Any], assessment: CombinedActivityResult) -> str:
    term = meta["official_terminology"]
    return (
        f"Proposed internal outcome `{meta['proposed_outcome']}` maps to PGT category "
        f"`{term['pgt_category']}` ({term['official_status']}). "
        f"Reasons: {', '.join(meta['reasons'])}. "
        f"Pathway={meta.get('contribution_pathway')}. "
        f"This is not an official or reportable classification."
    )


def _requirement_pages(activity_code: str, requirement_id: str) -> List[Any]:
    if activity_code not in SUPPORTED_ACTIVITY_CODES:
        return []
    package = load_activity_package(activity_code)
    for branch in (package.get("branches") or {}).values():
        for row in branch.get("requirements") or []:
            if row.get("requirement_id") == requirement_id:
                return list(row.get("pages") or package.get("pages") or [])
    return list(package.get("pages") or [])


def _evaluated_criteria(assessment: CombinedActivityResult) -> Dict[str, Any]:
    """Criterion-level results with source references for classification audit."""

    def pack(layer_result):
        results = []
        for r in layer_result.requirement_results:
            results.append(
                {
                    "requirement_id": r.requirement_id,
                    "outcome": r.outcome,
                    "details": r.details,
                    "pages": _requirement_pages(assessment.activity_code, r.requirement_id),
                    "source_references": {
                        "requirement_id": r.requirement_id,
                        "pages": _requirement_pages(assessment.activity_code, r.requirement_id),
                        "activity_pages": (assessment.source_references or {}).get("pages"),
                        "candidate_version": (assessment.source_references or {}).get("candidate_version"),
                        "methodology_version": (assessment.source_references or {}).get("methodology_version"),
                    },
                }
            )
        return {
            "outcome": layer_result.outcome,
            "requirement_ids": [r.requirement_id for r in layer_result.requirement_results],
            "results": results,
            "failed_requirement_explanations": (layer_result.details or {}).get(
                "failed_requirement_explanations"
            )
            or [],
        }

    return {
        "eligibility": pack(assessment.eligibility),
        "green": pack(assessment.green_contribution),
        "amber": pack(assessment.amber_contribution),
        "exclusion": pack(assessment.exclusion),
        "generic_dnsh": pack(assessment.generic_dnsh),
        "specific_dnsh": pack(assessment.specific_dnsh),
        "mss": pack(assessment.mss),
        "failed_requirement_explanations": (assessment.details or {}).get(
            "failed_requirement_explanations"
        )
        or [],
    }


def _extract_numeric(assessment: CombinedActivityResult) -> List[Dict[str, Any]]:
    found = []
    for layer in (
        assessment.green_contribution,
        assessment.amber_contribution,
        assessment.exclusion,
    ):
        for r in layer.requirement_results:
            if r.outcome in {"threshold_met", "threshold_not_met"} or (r.details or {}).get("pilot_id"):
                found.append(
                    {
                        "requirement_id": r.requirement_id,
                        "outcome": r.outcome,
                        "details": r.details,
                    }
                )
    return found
