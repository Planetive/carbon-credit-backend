"""Combined offline activity assessment. Alignment remains not_determined."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from .contribution import combine_contribution_branch, evaluate_exclusion
from .dnsh import evaluate_generic_and_specific_dnsh
from .eligibility import evaluate_activity_eligibility
from .engine import RequirementEvaluationEngine
from .mss import evaluate_mss
from .packages import (
    SUPPORTED_ACTIVITY_CODES,
    load_activity_package,
    load_shared_framework,
    question_requirements,
    shared_question_requirement_ids,
    validate_package_coverage,
)
from .results import AlignmentStub, CombinedActivityResult, PathwayEvaluationResult, RequirementEvaluationResult

_OUTSTANDING_OUTCOMES = {
    "unanswered",
    "insufficient_information",
    "pending_evidence",
    "manual_judgement_required",
    "evidence_insufficient_without_answer",
    "invalid_measurement_context",
    "methodology_blocked",
}

_MISSING_EVIDENCE_OUTCOMES = {
    "unanswered",
    "insufficient_information",
    "pending_evidence",
    "evidence_insufficient_without_answer",
    "invalid_measurement_context",
}

_FAILED_SAFEGUARD_OUTCOMES = {
    "threshold_not_met",
    "boolean_false",
    "qualitative_not_met",
    "group_not_satisfied",
}


class ActivityAssessmentEngine:
    """Assembles eligibility, contribution, DNSH and MSS without classifying alignment."""

    def __init__(self, requirement_engine: Optional[RequirementEvaluationEngine] = None) -> None:
        self.requirements = requirement_engine or RequirementEvaluationEngine()

    def evaluate_requirement_map(
        self,
        requirement_inputs: Mapping[str, Mapping[str, Any]],
        *,
        package_overlays: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> Dict[str, RequirementEvaluationResult]:
        results: Dict[str, RequirementEvaluationResult] = {}
        overlays = package_overlays or {}
        for requirement_id, inputs in requirement_inputs.items():
            merged = dict(inputs)
            overlay = overlays.get(requirement_id) or {}
            if overlay.get("evaluation_mode") is not None:
                merged["package_evaluation_mode"] = overlay["evaluation_mode"]
            if overlay.get("blocked"):
                merged["package_blocked"] = True
            if overlay.get("conditioned_measure"):
                merged["package_conditioned_measure"] = True
            if overlay.get("requires_efficiency_and_technical_study"):
                merged["package_requires_efficiency_and_technical_study"] = True
            if overlay.get("local_mandatory_numeric"):
                merged["package_local_mandatory_numeric"] = True
            if overlay.get("pathway_valid_until"):
                merged["package_pathway_valid_until"] = overlay["pathway_valid_until"]
            results[requirement_id] = self.requirements.evaluate_requirement(requirement_id, merged)
        return results

    def assess_activity(
        self,
        activity_code: str,
        *,
        requirement_inputs: Optional[Mapping[str, Mapping[str, Any]]] = None,
        eligibility_input: Optional[Mapping[str, Any]] = None,
        eligibility_context: Optional[Mapping[str, Any]] = None,
        mss_reuse_context: Optional[Mapping[str, Any]] = None,
    ) -> CombinedActivityResult:
        code = (activity_code or "").strip().upper()
        coverage = validate_package_coverage(code) if code in SUPPORTED_ACTIVITY_CODES else {
            "pass": False,
            "issues": ["unsupported_activity"],
            "mandatory_blocked_retained": [],
        }

        if code not in SUPPORTED_ACTIVITY_CODES:
            unsupported = PathwayEvaluationResult(
                activity_code=code or "UNKNOWN",
                layer="eligibility",
                outcome="unsupported_activity",
            )
            empty = PathwayEvaluationResult(
                activity_code=code or "UNKNOWN",
                layer="n/a",
                outcome="contribution_undetermined",
                details={"reason": "unsupported_activity"},
            )
            return CombinedActivityResult(
                activity_code=code or "UNKNOWN",
                eligibility=unsupported,
                green_contribution=empty,
                amber_contribution=empty,
                exclusion=PathwayEvaluationResult(code or "UNKNOWN", "exclusion", "exclusion_undetermined"),
                generic_dnsh=PathwayEvaluationResult(code or "UNKNOWN", "generic_dnsh", "safeguards_undetermined"),
                specific_dnsh=PathwayEvaluationResult(code or "UNKNOWN", "specific_dnsh", "safeguards_undetermined"),
                mss=PathwayEvaluationResult(code or "UNKNOWN", "mss", "mss_undetermined"),
                outstanding_requirements=[],
                blocked_criteria=[],
                evidence_limitations=[{"requirement_id": "n/a", "reason": "unsupported_activity"}],
                source_references={},
                explanation="Activity is not in the offline validated package set for PGT.5B.2.",
                alignment=AlignmentStub.VALUE,
                details={"coverage": coverage},
            )

        package = load_activity_package(code)
        shared = load_shared_framework()
        inputs = dict(requirement_inputs or {})
        package_overlays: Dict[str, Mapping[str, Any]] = {}
        for branch in (package.get("branches") or {}).values():
            for row in branch.get("requirements") or []:
                rid = row.get("requirement_id")
                if not rid:
                    continue
                package_overlays[rid] = {
                    "evaluation_mode": row.get("evaluation_mode"),
                    "blocked": bool(row.get("blocked") or row.get("evaluation_mode") == "blocked"),
                    "conditioned_measure": bool(row.get("conditioned_measure")),
                    "requires_efficiency_and_technical_study": bool(
                        row.get("requires_efficiency_and_technical_study")
                    ),
                    "local_mandatory_numeric": bool(row.get("local_mandatory_numeric")),
                    "pathway_valid_until": row.get("pathway_valid_until")
                    or (row.get("measurement_profile") or {}).get("valid_until"),
                }
        evaluated = self.evaluate_requirement_map(inputs, package_overlays=package_overlays)

        # Eligibility is independent of substantial contribution criteria.
        # Legacy eligibility_input is accepted only as a partial context bridge.
        elig_ctx = dict(eligibility_context or {})
        if eligibility_input and not elig_ctx:
            # Do not treat contribution answers as eligibility proof.
            elig_ctx = {
                "legacy_eligibility_input_ignored_for_contribution_separation": True,
                "reviewed": eligibility_input.get("reviewed"),
            }
        eligibility = evaluate_activity_eligibility(
            activity_code=code,
            supported=True,
            activity_card_present=bool((package.get("eligibility") or {}).get("activity_card_present")),
            eligibility_context=elig_ctx,
        )

        def branch_results(branch_name: str):
            rows = package["branches"].get(branch_name, {}).get("requirements") or []
            scored_ids = {r["requirement_id"] for r in question_requirements(rows)}
            req_results = [evaluated[rid] for rid in scored_ids if rid in evaluated]
            return rows, req_results

        # Package-stamped methodology blockers (9C) may not exist in candidate.3 —
        # force methodology_blocked so positive outcomes cannot bypass unresolved text.
        for branch in package["branches"].values():
            for row in branch.get("requirements") or []:
                rid = row.get("requirement_id")
                if not rid:
                    continue
                if row.get("blocked") or row.get("evaluation_mode") == "blocked":
                    evaluated[rid] = RequirementEvaluationResult(
                        requirement_id=rid,
                        outcome="methodology_blocked",
                        details={
                            "reason": "package_methodology_block",
                            "discrepancy_ids": list(row.get("discrepancy_ids") or []),
                            "interpretation": row.get("interpretation_note"),
                        },
                    )

        green_rows, green_req = branch_results("green")
        amber_rows, amber_req = branch_results("amber")
        red_rows, red_req = branch_results("red")
        specific_rows, specific_req = branch_results("specific_dnsh")

        period_end = None
        if eligibility_context:
            period_end = eligibility_context.get("assessment_period_end") or eligibility_context.get(
                "period_end"
            )
        pathway_windows = package.get("pathway_windows") or {}
        green_meta = package["branches"].get("green") or {}
        amber_meta = package["branches"].get("amber") or {}

        green = combine_contribution_branch(
            activity_code=code,
            layer="green",
            branch_rows=green_rows,
            requirement_results=green_req or [
                evaluated[rid] for rid in evaluated if ":criterion:green:" in rid
            ],
            logic=str(green_meta.get("logic") or "all"),
            assessment_period_end=str(period_end) if period_end else None,
            pathway_valid_until=(pathway_windows.get("green") or {}).get("valid_until"),
            pathway_groups=green_meta.get("pathway_groups"),
        )
        amber = combine_contribution_branch(
            activity_code=code,
            layer="amber",
            branch_rows=amber_rows,
            requirement_results=amber_req or [
                evaluated[rid] for rid in evaluated if ":criterion:amber:" in rid
            ],
            logic=str(amber_meta.get("logic") or "all"),
            assessment_period_end=str(period_end) if period_end else None,
            pathway_valid_until=(pathway_windows.get("amber") or {}).get("valid_until"),
            pathway_groups=amber_meta.get("pathway_groups"),
        )
        exclusion = evaluate_exclusion(
            activity_code=code,
            exclusion_rows=red_rows,
            requirement_results=red_req or [
                evaluated[rid] for rid in evaluated if ":criterion:red:" in rid
            ],
        )

        generic_inputs = {
            rid: evaluated[rid]
            for rid in evaluated
            if rid.startswith("pgt2025:generic-dnsh:")
        }
        # Also accept results keyed exactly as shared package IDs.
        dnsh = evaluate_generic_and_specific_dnsh(
            activity_code=code,
            specific_rows=specific_rows,
            generic_results=list(generic_inputs.values())
            or [evaluated[rid] for rid in evaluated if "generic" in rid.lower() and "dnsh" in rid.lower()],
            specific_results=specific_req
            or [evaluated[rid] for rid in evaluated if ":specific_dnsh:" in rid or ":criterion:specific_dnsh:" in rid],
        )

        mss_results = [
            evaluated[rid]
            for rid in evaluated
            if ":mss:" in rid or rid.startswith("pgt2025:mss:")
        ]
        mss = evaluate_mss(
            activity_code=code,
            requirement_results=mss_results,
            reuse_context=mss_reuse_context,
        )

        blocked = sorted(
            {
                *(coverage.get("mandatory_blocked_retained") or []),
                *[r.requirement_id for r in evaluated.values() if r.outcome == "methodology_blocked"],
                *[
                    r["requirement_id"]
                    for branch in package["branches"].values()
                    for r in branch.get("requirements") or []
                    if r.get("blocked")
                ],
            }
        )

        # All applicable unanswered / incomplete / blocked requirements remain visible,
        # including those never supplied in requirement_inputs (critical for M2),
        # plus generic DNSH and entity-level MSS from the shared framework.
        outstanding = set()
        for branch_name, branch in package["branches"].items():
            rows = branch.get("requirements") or []
            for row in question_requirements(rows):
                rid = row["requirement_id"]
                if rid in blocked or row.get("blocked"):
                    outstanding.add(rid)
                    continue
                result = evaluated.get(rid)
                if result is None:
                    outstanding.add(rid)
                elif result.outcome in _OUTSTANDING_OUTCOMES:
                    outstanding.add(rid)
            # Blocked non-question parents (e.g. M2 amber:001) still remain visible.
            for row in rows:
                if row.get("blocked") or row["requirement_id"] in blocked:
                    outstanding.add(row["requirement_id"])

        shared_ids = shared_question_requirement_ids()
        for rid in shared_ids["generic_dnsh"] + shared_ids["mss"]:
            result = evaluated.get(rid)
            if result is None or result.outcome in _OUTSTANDING_OUTCOMES:
                outstanding.add(rid)

        for rid, result in evaluated.items():
            if result.outcome in _OUTSTANDING_OUTCOMES:
                outstanding.add(rid)
        outstanding = sorted(outstanding)

        evidence_limitations = _build_evidence_limitations(
            outstanding_ids=outstanding,
            evaluated=evaluated,
            shared_ids=shared_ids,
            package=package,
            shared=shared,
        )

        generic_dnsh = _attach_failed_explanations(dnsh["generic_dnsh"])
        specific_dnsh = _attach_failed_explanations(dnsh["specific_dnsh"])
        mss = _attach_failed_explanations(mss, failed_layer_outcomes={"mss_failed"})

        failed_requirement_explanations = _collect_failed_explanations(
            generic_dnsh=generic_dnsh,
            specific_dnsh=specific_dnsh,
            mss=mss,
        )

        explanation = _explain(
            code=code,
            eligibility=eligibility,
            green=green,
            amber=amber,
            exclusion=exclusion,
            generic=generic_dnsh,
            specific=specific_dnsh,
            mss=mss,
            blocked=blocked,
        )

        return CombinedActivityResult(
            activity_code=code,
            eligibility=eligibility,
            green_contribution=green,
            amber_contribution=amber,
            exclusion=exclusion,
            generic_dnsh=generic_dnsh,
            specific_dnsh=specific_dnsh,
            mss=mss,
            outstanding_requirements=outstanding,
            blocked_criteria=blocked,
            evidence_limitations=evidence_limitations,
            source_references={
                "pages": package.get("pages"),
                "activity_id": package.get("activity_id"),
                "candidate_version": package.get("candidate_version"),
                "methodology_version": package.get("methodology_version"),
                "shared_framework_ref": package.get("shared_framework_ref"),
            },
            explanation=explanation,
            alignment=AlignmentStub.VALUE,
            details={
                "package_validation": coverage,
                "note": "final_alignment_not_determined_in_pgt_5b2",
                "failed_requirement_explanations": failed_requirement_explanations,
            },
        )


def _build_evidence_limitations(
    *,
    outstanding_ids: List[str],
    evaluated: Mapping[str, RequirementEvaluationResult],
    shared_ids: Mapping[str, List[str]],
    package: Mapping[str, Any],
    shared: Mapping[str, Any],
) -> List[Dict[str, str]]:
    """Populate clear evidence limitation entries for missing/unanswered/pending requirements."""
    entries: List[Dict[str, str]] = []
    seen = set()

    def add(requirement_id: str, reason: str) -> None:
        key = (requirement_id, reason)
        if key in seen:
            return
        seen.add(key)
        entries.append({"requirement_id": requirement_id, "reason": reason})

    for r in evaluated.values():
        if r.outcome == "evidence_insufficient_without_answer":
            add(r.requirement_id, "evidence_insufficient_without_answer")
        if (r.details or {}).get("reason") == "pcaf_attributed_emissions_not_permitted":
            add(r.requirement_id, "pcaf_attributed_emissions_not_permitted")
        if r.outcome in _MISSING_EVIDENCE_OUTCOMES:
            add(r.requirement_id, r.outcome)

    shared_dnsh = set(shared_ids["generic_dnsh"])
    shared_mss = set(shared_ids["mss"])
    activity_scored = {
        row["requirement_id"]
        for branch in (package.get("branches") or {}).values()
        for row in question_requirements(branch.get("requirements") or [])
    }

    for rid in outstanding_ids:
        result = evaluated.get(rid)
        if result is not None and result.outcome not in _MISSING_EVIDENCE_OUTCOMES:
            continue
        if result is None:
            if rid in shared_dnsh:
                add(rid, "unanswered_generic_dnsh")
            elif rid in shared_mss:
                add(rid, "unanswered_mss")
            elif rid in activity_scored:
                add(rid, "unanswered")
            else:
                add(rid, "missing_or_incomplete")
        elif result.outcome in _MISSING_EVIDENCE_OUTCOMES:
            add(rid, result.outcome)

    # Stable order for audit snapshots.
    entries.sort(key=lambda item: (item["requirement_id"] or "", item["reason"]))
    return entries


def _failed_requirement_explanations(
    layer_result: PathwayEvaluationResult,
) -> List[Dict[str, Any]]:
    explanations = []
    for r in layer_result.requirement_results:
        if r.outcome in _FAILED_SAFEGUARD_OUTCOMES:
            explanations.append(
                {
                    "requirement_id": r.requirement_id,
                    "outcome": r.outcome,
                    "layer": layer_result.layer,
                    "details": dict(r.details or {}),
                    "explanation": (
                        f"Requirement {r.requirement_id} failed safeguards with outcome "
                        f"`{r.outcome}` on layer `{layer_result.layer}`."
                    ),
                }
            )
    # Also surface IDs listed in pathway details when requirement_results omitted them.
    for rid in (layer_result.details or {}).get("failed") or []:
        if any(item["requirement_id"] == rid for item in explanations):
            continue
        explanations.append(
            {
                "requirement_id": rid,
                "outcome": "safeguard_failed",
                "layer": layer_result.layer,
                "details": {},
                "explanation": (
                    f"Requirement {rid} is listed as a failed safeguard on layer "
                    f"`{layer_result.layer}`."
                ),
            }
        )
    return explanations


def _attach_failed_explanations(
    layer_result: PathwayEvaluationResult,
    *,
    failed_layer_outcomes: Optional[set[str]] = None,
) -> PathwayEvaluationResult:
    failed_outcomes = failed_layer_outcomes or {"safeguards_failed"}
    if layer_result.outcome not in failed_outcomes:
        return layer_result
    explanations = _failed_requirement_explanations(layer_result)
    details = dict(layer_result.details or {})
    details["failed_requirement_explanations"] = explanations
    return PathwayEvaluationResult(
        activity_code=layer_result.activity_code,
        layer=layer_result.layer,
        outcome=layer_result.outcome,
        alignment=layer_result.alignment,
        details=details,
        requirement_results=list(layer_result.requirement_results),
    )


def _collect_failed_explanations(
    *,
    generic_dnsh: PathwayEvaluationResult,
    specific_dnsh: PathwayEvaluationResult,
    mss: PathwayEvaluationResult,
) -> List[Dict[str, Any]]:
    collected: List[Dict[str, Any]] = []
    for layer in (generic_dnsh, specific_dnsh, mss):
        collected.extend((layer.details or {}).get("failed_requirement_explanations") or [])
    return collected


def _explain(
    *,
    code: str,
    eligibility: PathwayEvaluationResult,
    green: PathwayEvaluationResult,
    amber: PathwayEvaluationResult,
    exclusion: PathwayEvaluationResult,
    generic: PathwayEvaluationResult,
    specific: PathwayEvaluationResult,
    mss: PathwayEvaluationResult,
    blocked: list[str],
) -> str:
    parts = [
        f"Activity {code}: eligibility={eligibility.outcome}.",
        f"Green contribution={green.outcome}; amber contribution={amber.outcome}.",
        f"Exclusion={exclusion.outcome}.",
        f"Generic DNSH={generic.outcome}; specific DNSH={specific.outcome}.",
        f"MSS={mss.outcome}.",
        "Final taxonomy alignment remains not_determined.",
    ]
    if blocked:
        parts.append(
            "Blocked criteria remain in scope and prevent inappropriate determinations: "
            + ", ".join(blocked[:8])
            + ("…" if len(blocked) > 8 else "")
            + "."
        )
    parts.append("Numeric or qualitative demonstration is not compliance, contribution class persistence, or alignment.")
    return " ".join(parts)
