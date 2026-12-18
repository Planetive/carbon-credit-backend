"""Entity-level Minimum Social Safeguards evaluation and reuse rules."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .packages import load_shared_framework
from .results import AlignmentStub, PathwayEvaluationResult, RequirementEvaluationResult

_POSITIVE = {"boolean_true", "qualitative_met", "not_applicable_justified"}
_NEGATIVE = {"boolean_false", "qualitative_not_met"}
_UNDETERMINED = {
    "insufficient_information",
    "pending_evidence",
    "manual_judgement_required",
    "unanswered",
    "evidence_insufficient_without_answer",
    "methodology_blocked",
}

EXPECTED_METHODOLOGY = "pgt-methodology-2025.2a"


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def validate_mss_reuse(context: Mapping[str, Any]) -> Dict[str, Any]:
    """Reuse only for matching counterparty, methodology, valid period, reviewed evidence."""
    if not context.get("reuse_requested"):
        return {"allowed": False, "reason": "reuse_not_requested"}

    required = [
        "counterparty_id",
        "methodology_version",
        "assessment_period_start",
        "assessment_period_end",
        "prior_counterparty_id",
        "prior_methodology_version",
        "prior_assessment_period_start",
        "prior_assessment_period_end",
    ]
    missing = [k for k in required if context.get(k) in (None, "")]
    if missing:
        return {"allowed": False, "reason": "reuse_context_incomplete", "missing": missing}

    if context.get("methodology_version") != EXPECTED_METHODOLOGY:
        return {"allowed": False, "reason": "methodology_version_mismatch"}
    if context.get("prior_methodology_version") != context.get("methodology_version"):
        return {"allowed": False, "reason": "prior_methodology_mismatch"}
    if context.get("counterparty_id") != context.get("prior_counterparty_id"):
        return {"allowed": False, "reason": "counterparty_mismatch"}

    # Document upload / review status alone never authorises reuse or pass.
    if context.get("document_upload_only") is True:
        return {"allowed": False, "reason": "document_upload_alone_insufficient"}
    if context.get("document_review_status") in {"uploaded", "scanned", "linked"} and not context.get(
        "evidence_context_reviewed"
    ):
        return {"allowed": False, "reason": "document_review_alone_insufficient"}
    if context.get("evidence_context_reviewed") is not True:
        return {"allowed": False, "reason": "evidence_context_not_reviewed"}

    start = _parse_date(context.get("assessment_period_start"))
    end = _parse_date(context.get("assessment_period_end"))
    prior_start = _parse_date(context.get("prior_assessment_period_start"))
    prior_end = _parse_date(context.get("prior_assessment_period_end"))
    as_of = _parse_date(context.get("as_of_date")) or date.today()
    if not all([start, end, prior_start, prior_end]):
        return {"allowed": False, "reason": "invalid_assessment_period_dates"}
    if end < start or prior_end < prior_start:
        return {"allowed": False, "reason": "invalid_period_order"}
    if prior_end < as_of and context.get("allow_expired") is not True:
        # Prior MSS period ended before assessment as-of → expired for reuse.
        return {"allowed": False, "reason": "prior_mss_period_expired"}
    if not (prior_start <= start and prior_end >= end) and context.get("require_period_coverage") is not False:
        # Current period must fall within prior reviewed period unless explicitly relaxed.
        if not (start >= prior_start and end <= prior_end):
            return {"allowed": False, "reason": "assessment_period_not_covered_by_prior_mss"}

    if context.get("prior_mss_outcome") not in {"mss_satisfied", "safeguards_satisfied"}:
        return {"allowed": False, "reason": "prior_mss_not_satisfied"}

    return {"allowed": True, "reason": "reuse_allowed"}


def evaluate_mss(
    *,
    activity_code: str,
    requirement_results: Sequence[RequirementEvaluationResult],
    reuse_context: Optional[Mapping[str, Any]] = None,
) -> PathwayEvaluationResult:
    shared = load_shared_framework()
    rows = shared["entity_level_mss"]["requirements"]
    by_id = {r.requirement_id: r for r in requirement_results}

    if reuse_context and reuse_context.get("reuse_requested"):
        check = validate_mss_reuse(reuse_context)
        if not check.get("allowed"):
            return PathwayEvaluationResult(
                activity_code=activity_code,
                layer="mss",
                outcome="mss_reuse_invalid",
                details=check,
            )
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="mss",
            outcome="mss_satisfied",
            details={"reuse": True, "validation": check, "note": "reused_reviewed_mss_context"},
        )

    ordered: List[RequirementEvaluationResult] = []
    mandatory_ids: List[str] = []
    recommended_ids: List[str] = []
    for row in rows:
        if not row.get("counts_as_question"):
            continue
        rid = row["requirement_id"]
        obl = (row.get("obligation") or "mandatory").lower()
        # Recommended MSS must not be treated as mandatory safeguards (PGT.10A.1).
        if obl == "recommended":
            recommended_ids.append(rid)
            result = by_id.get(rid)
            if result is not None:
                ordered.append(result)
            continue
        mandatory_ids.append(rid)
        # Never auto-pass from document upload markers in inputs.
        result = by_id.get(rid)
        if result is None:
            ordered.append(RequirementEvaluationResult(rid, "unanswered"))
            continue
        # N/A on mandatory safeguards requires verified applicability + substantive justification.
        if result.outcome == "not_applicable_justified":
            details = result.details or {}
            if details.get("applicability_verified") is not True or not details.get(
                "substantive_justification"
            ):
                ordered.append(
                    RequirementEvaluationResult(
                        rid,
                        "insufficient_information",
                        details={
                            "reason": "mandatory_safeguard_na_requires_verified_applicability_and_justification",
                            **details,
                        },
                    )
                )
                continue
        if (result.details or {}).get("document_upload_only") or (result.details or {}).get("evidence_only"):
            ordered.append(
                RequirementEvaluationResult(
                    rid,
                    "evidence_insufficient_without_answer",
                    details={"reason": "document_upload_or_review_alone_does_not_satisfy_mss"},
                )
            )
            continue
        ordered.append(result)

    mandatory_results = [r for r in ordered if r.requirement_id in set(mandatory_ids)]
    outcomes = [r.outcome for r in mandatory_results]
    if any(o in _NEGATIVE for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="mss",
            outcome="mss_failed",
            details={
                "failed": [r.requirement_id for r in mandatory_results if r.outcome in _NEGATIVE],
                "recommended_not_mandatory": recommended_ids,
            },
            requirement_results=ordered,
        )
    if any(o in _UNDETERMINED or o == "evidence_insufficient_without_answer" for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="mss",
            outcome="mss_undetermined",
            details={
                "outstanding": [
                    r.requirement_id
                    for r in mandatory_results
                    if r.outcome in _UNDETERMINED or r.outcome == "evidence_insufficient_without_answer"
                ],
                "recommended_not_mandatory": recommended_ids,
            },
            requirement_results=ordered,
        )
    if outcomes and all(o in _POSITIVE for o in outcomes):
        return PathwayEvaluationResult(
            activity_code=activity_code,
            layer="mss",
            outcome="mss_satisfied",
            details={"recommended_not_mandatory": recommended_ids},
            requirement_results=ordered,
        )
    return PathwayEvaluationResult(
        activity_code=activity_code,
        layer="mss",
        outcome="mss_undetermined",
        details={"reason": "incomplete_mss_set", "recommended_not_mandatory": recommended_ids},
        requirement_results=ordered,
    )
