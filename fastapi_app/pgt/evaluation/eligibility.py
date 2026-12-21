"""Activity eligibility independent of substantial contribution criteria."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .results import AlignmentStub, PathwayEvaluationResult, RequirementEvaluationResult

_ELIGIBILITY_FIELDS = (
    "activity_description_confirmed",
    "technology_matches_card",
    "financed_purpose_in_scope",
    "applicable_scope_confirmed",
)


def evaluate_activity_eligibility(
    *,
    activity_code: str,
    supported: bool,
    activity_card_present: bool,
    eligibility_context: Optional[Mapping[str, Any]] = None,
) -> PathwayEvaluationResult:
    """Validate description, technology, financed purpose and scope — not Green thresholds."""
    if not supported:
        return PathwayEvaluationResult(
            activity_code=activity_code or "UNKNOWN",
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

    ctx = dict(eligibility_context or {})
    # Client-supplied reviewed=true is never authorization for eligibility.
    if ctx.get("reviewed") is True and not any(ctx.get(k) is True for k in _ELIGIBILITY_FIELDS):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="eligibility_undetermined",
            details={
                "reason": "reviewed_flag_alone_insufficient",
                "note": "do_not_trust_client_reviewed_true",
            },
        )

    missing = [k for k in _ELIGIBILITY_FIELDS if ctx.get(k) is None]
    if missing:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="eligibility_undetermined",
            details={"reason": "eligibility_fields_incomplete", "missing": missing},
        )

    failed = [k for k in _ELIGIBILITY_FIELDS if ctx.get(k) is False]
    if failed:
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="eligibility",
            outcome="eligibility_not_met",
            details={"failed_fields": failed},
        )

    # E10 — storage must be linked to a Taxonomy-eligible parent activity (PGT 2025 p.77).
    if (activity_code or "").strip().upper() == "E10":
        parent_code = str(ctx.get("qualifying_parent_activity_code") or "").strip().upper()
        linked = ctx.get("storage_linked_to_taxonomy_eligible_parent") is True
        evidence_ids = ctx.get("evidence_document_ids") or []
        has_evidence = isinstance(evidence_ids, list) and len(evidence_ids) > 0
        evidence_pending = ctx.get("evidence_verification_pending") is True
        if not parent_code or not linked or (not has_evidence and not evidence_pending):
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer="eligibility",
                outcome="eligibility_undetermined",
                details={
                    "reason": "e10_parent_activity_linkage_incomplete",
                    "required": [
                        "qualifying_parent_activity_code",
                        "storage_linked_to_taxonomy_eligible_parent",
                        *( [] if evidence_pending else ["evidence_document_ids"] ),
                    ],
                    "note": "storage_must_connect_to_taxonomy_eligible_parent_with_reviewed_evidence",
                },
            )

    return PathwayEvaluationResult(
        activity_code=activity_code,
        layer="eligibility",
        outcome="eligibility_met",
        details={
            "validated_fields": list(_ELIGIBILITY_FIELDS),
            "note": "eligibility_separated_from_substantial_contribution",
            **(
                {
                    "e10_qualifying_parent_activity_code": str(
                        ctx.get("qualifying_parent_activity_code") or ""
                    ).strip().upper()
                }
                if (activity_code or "").strip().upper() == "E10"
                else {}
            ),
        },
        requirement_results=[
            RequirementEvaluationResult(
                requirement_id=f"eligibility:{activity_code}:{field}",
                outcome="qualitative_met",
                details={"field": field},
            )
            for field in _ELIGIBILITY_FIELDS
        ],
    )
