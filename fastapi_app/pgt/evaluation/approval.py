"""Offline classification approval contract mirroring PGT preparer/approver rules.

Does not persist approvals or trust client reviewed=true flags.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional
from uuid import uuid4

from .classification import ENGINE_VERSION, METHODOLOGY_VERSION, ClassificationProposal


class ApprovalRejected(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ReviewerIdentity:
    reviewer_id: str
    authenticated: bool

    def assert_authenticated(self) -> None:
        if not self.authenticated or not self.reviewer_id:
            raise ApprovalRejected("unauthenticated_reviewer", "Reviewer identity must be authenticated")


def approve_classification_proposal(
    proposal: ClassificationProposal | Mapping[str, Any],
    *,
    reviewer: ReviewerIdentity,
    assessment_revision_id: str,
    expected_revision_id: str,
    methodology_version: str,
    evidence_references: list[dict],
    decision_rationale: str,
    client_reviewed_flag: Optional[bool] = None,
) -> Dict[str, Any]:
    """Separate system-proposed vs reviewer-approved results.

    Mirrors production rules: no self-approval, no stale revision, no discrepancy override.
    """
    reviewer.assert_authenticated()
    data = proposal.to_dict() if isinstance(proposal, ClassificationProposal) else dict(proposal)

    if client_reviewed_flag is True:
        # Explicitly ignored as authorization.
        pass

    preparer_id = (data.get("audit") or {}).get("preparer_id")
    if preparer_id and preparer_id == reviewer.reviewer_id:
        raise ApprovalRejected("self_approval_forbidden", "The preparer cannot approve the same revision")

    proposal_revision = (data.get("audit") or {}).get("assessment_revision_id") or data.get("assessment_revision_id")
    if not assessment_revision_id or assessment_revision_id != expected_revision_id:
        raise ApprovalRejected("stale_revision", "Approval revision does not match the expected assessment revision")
    if proposal_revision and proposal_revision != assessment_revision_id:
        raise ApprovalRejected("stale_revision", "Proposal was prepared against a different revision")

    if methodology_version != METHODOLOGY_VERSION:
        raise ApprovalRejected("methodology_mismatch", "Approval methodology version does not match the engine")
    if data.get("methodology_version") != methodology_version:
        raise ApprovalRejected("methodology_mismatch", "Proposal methodology version mismatch")

    if data.get("proposed_outcome") == "methodology_blocked":
        raise ApprovalRejected(
            "discrepancy_override_forbidden",
            "Unresolved regulatory discrepancies cannot be overridden by approval",
        )

    # PGT.9C: do not reject an already-demonstrated Green/Amber pathway solely because a
    # sibling OR alternative or a different traffic-light branch carries a methodology block
    # (e.g. E8 Option 1(b), W3 Green PEPA while Amber succeeds, W4 Amber flaring while Green succeeds).
    # Approval still cannot override a methodology_blocked *outcome* (checked above).
    blocked = (data.get("assessment") or {}).get("blocked_criteria") or []
    pathway = data.get("contribution_pathway")
    if blocked and data.get("proposed_outcome") in {"green_aligned", "amber_aligned"}:
        pathway_prefix = f":criterion:{pathway}:" if pathway in {"green", "amber"} else None
        pathway_blocked = [
            rid
            for rid in blocked
            if pathway_prefix and pathway_prefix in str(rid)
        ]
        # Under OR / pathway_groups the engine may list unused blocked alternatives on the same
        # branch; those did not prevent contribution_demonstrated. Only reject when the proposal
        # itself recorded a pathway-blocking reason (no demonstrated alignment would then exist).
        reasons = list(data.get("reasons") or [])
        pathway_defeated = any(
            r in {
                "green_branch_methodology_blocked",
                "amber_branch_methodology_blocked",
                "amber_blocked_and_no_independent_green_alignment",
            }
            for r in reasons
        )
        if pathway_defeated and pathway_blocked:
            raise ApprovalRejected(
                "discrepancy_override_forbidden",
                "Cannot approve alignment while blocked mandatory criteria remain in scope",
            )

    if not decision_rationale or not str(decision_rationale).strip():
        raise ApprovalRejected("rationale_required", "Decision rationale is required")

    if not evidence_references:
        raise ApprovalRejected("evidence_references_required", "Evidence references are required for approval")

    # Incomplete activities cannot receive positive approved alignment in 5B.3.
    if data.get("activity_code") in {"W5", "M2"} and data.get("proposed_outcome") in {
        "green_aligned",
        "amber_aligned",
    }:
        raise ApprovalRejected(
            "incomplete_activity",
            "W5/M2 cannot receive positive classification approval while incomplete",
        )

    approved_at = datetime.now(timezone.utc).isoformat()
    return {
        "approval_id": str(uuid4()),
        "proposal_id": data.get("proposal_id"),
        "activity_code": data.get("activity_code"),
        "system_proposed_outcome": data.get("proposed_outcome"),
        "reviewer_approved_outcome": data.get("proposed_outcome"),
        "review_status": "reviewer_approved_offline_non_reportable",
        "approval_status": "approved_offline_prototype",
        "official": False,
        "reportable": False,
        "alignment_persistence": False,
        "reviewer_id": reviewer.reviewer_id,
        "preparer_id": preparer_id,
        "assessment_revision_id": assessment_revision_id,
        "methodology_version": methodology_version,
        "engine_version": data.get("engine_version") or ENGINE_VERSION,
        "evidence_references": evidence_references,
        "decision_rationale": decision_rationale,
        "approved_at": approved_at,
        "client_reviewed_flag_trusted": False,
        "immutable_snapshot_contract": {
            "snapshot_kind": "pgt_classification_approval_v1",
            "mutable": False,
            "persistable_in_5b3": False,
            "bound_proposal_id": data.get("proposal_id"),
        },
    }
