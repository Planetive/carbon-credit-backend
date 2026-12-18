"""Offline requirement evaluation engine. Not exposed on FastAPI routes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Set

from .conditions import evaluate_typed_conditions
from .groups import combine_group, select_alternative_pathway
from .local_numeric import LOCAL_MANDATORY_NUMERIC, evaluate_local_mandatory_numeric
from .numeric import evaluate_numeric_pilot
from .pilots import PILOT_ALLOWLIST, load_pilot_definitions
from .results import AlignmentStub, NumericPredicateResult, RequirementEvaluationResult


def _runtime_evaluator_bundle_path() -> Path:
    """Self-contained rules bundle inside the active immutable runtime package (PGT.10A.1)."""
    from .packages import runtime_package_dir

    return runtime_package_dir() / "PGT_EVALUATOR_RULES_BUNDLE.json"


def _docs_pgt_candidate_fallback() -> Path:
    """Build-time / legacy fallback only — production evaluation must use the runtime bundle."""
    backend = Path(__file__).resolve().parents[3]
    return backend.parent / "carbon-credit-app-main" / "docs" / "pgt" / "PGT_5A_RULE_CANDIDATE_3.json"


class RequirementEvaluationEngine:
    """Deterministic offline evaluator for candidate.3 research rules / pilots."""

    def __init__(
        self,
        *,
        blocked_requirement_ids: Optional[Set[str]] = None,
        candidate_path: Optional[Path] = None,
    ) -> None:
        bundle = _runtime_evaluator_bundle_path()
        if candidate_path is not None:
            self.candidate_path = candidate_path
        elif bundle.is_file():
            self.candidate_path = bundle
        else:
            # Isolated backend-only deployments must ship the runtime bundle.
            fallback = _docs_pgt_candidate_fallback()
            if not fallback.is_file():
                raise RuntimeError(
                    "evaluator rules bundle missing from runtime package and no frontend "
                    "candidate fallback is available"
                )
            self.candidate_path = fallback
        self._candidate = json.loads(self.candidate_path.read_text(encoding="utf-8"))
        if self._candidate.get("candidate_version") != "pgt-decision-rules-2025.2a-candidate.3":
            raise RuntimeError("engine requires candidate.3")
        if self._candidate.get("executable") or self._candidate.get("classification_enabled"):
            raise RuntimeError("engine refuses executable/classifying packages")
        self.blocked_requirement_ids = set(blocked_requirement_ids or [])
        # Always include candidate.3 blocked rules.
        for rule in self._candidate["rules"]:
            if rule.get("blocked") or rule.get("evaluation_mode") == "blocked":
                self.blocked_requirement_ids.add(rule["requirement_id"])
        self._rules_by_req = {
            rule["requirement_id"]: rule
            for rule in self._candidate["rules"]
            if not rule.get("component_id")
        }
        self.pilots = load_pilot_definitions()

    def evaluate_numeric_pilot(self, pilot_id: str, inputs: Mapping[str, Any]) -> NumericPredicateResult:
        return evaluate_numeric_pilot(
            pilot_id,
            inputs,
            blocked_requirement_ids=self.blocked_requirement_ids,
        )

    def evaluate_boolean(
        self,
        requirement_id: str,
        *,
        value: Optional[bool],
        pending_evidence: bool = False,
        evidence_only: bool = False,
    ) -> RequirementEvaluationResult:
        rule = self._rules_by_req.get(requirement_id)
        if requirement_id in self.blocked_requirement_ids or (rule and rule.get("blocked")):
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="methodology_blocked",
                details={"bypass_rejected": True},
            )
        if evidence_only and value is None:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="evidence_insufficient_without_answer",
                details={"reason": "document_or_evidence_without_substantive_answer"},
            )
        if pending_evidence:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="pending_evidence",
            )
        if value is None:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="unanswered",
            )
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="boolean_true" if value else "boolean_false",
        )

    def evaluate_manual(
        self,
        requirement_id: str,
        *,
        judgement_provided: bool = False,
        pending_evidence: bool = False,
        user_assertion: Optional[str] = None,
    ) -> RequirementEvaluationResult:
        rule = self._rules_by_req.get(requirement_id)
        if requirement_id in self.blocked_requirement_ids or (rule and rule.get("blocked")):
            # Blocked rules cannot be bypassed by compliant/non_compliant assertions.
            if user_assertion in {"compliant", "non_compliant", "not_applicable_with_justification"}:
                return RequirementEvaluationResult(
                    requirement_id=requirement_id,
                    outcome="methodology_blocked",
                    details={"bypass_rejected": True, "user_assertion": user_assertion},
                )
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="methodology_blocked",
            )
        if pending_evidence:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="pending_evidence",
            )
        if not judgement_provided:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="manual_judgement_required",
            )
        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="manual_judgement_required",
            details={
                "note": "manual_judgement_recorded_but_alignment_not_determined",
                "alignment": AlignmentStub.VALUE,
            },
        )

    def evaluate_requirement(
        self,
        requirement_id: str,
        inputs: Mapping[str, Any],
    ) -> RequirementEvaluationResult:
        rule = self._rules_by_req.get(requirement_id)
        if rule is None:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="insufficient_information",
                details={"reason": "unknown_requirement"},
            )

        # Package overlay (PGT.9C PDF reconstruction) may promote/block beyond candidate.3.
        package_mode = inputs.get("package_evaluation_mode")
        package_blocked = bool(inputs.get("package_blocked"))
        if (
            rule.get("blocked")
            or rule.get("evaluation_mode") == "blocked"
            or package_mode == "blocked"
            or package_blocked
            or requirement_id in self.blocked_requirement_ids
        ):
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="methodology_blocked",
                details={
                    "bypass_rejected": inputs.get("user_assertion")
                    in {"compliant", "non_compliant", "not_applicable_with_justification"},
                    "package_overlay": bool(package_mode or package_blocked),
                },
            )

        mode = package_mode or rule.get("evaluation_mode")
        if mode in {
            "non_question",
            "structural_parent_or_fragment",
            "compound_parent",
            "branch_applicability_selector",
        }:
            if mode == "compound_parent":
                children = inputs.get("child_results") or []
                logic = rule.get("logic") or inputs.get("logic") or "all"
                return combine_group(
                    requirement_id,
                    logic if logic in {"all", "any", "one_of"} else "all",
                    children,
                    obligation=rule.get("obligation") or "not_specified",
                )
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="not_applicable_context",
                details={"reason": "not_independently_scored", "evaluation_mode": mode},
            )

        # Local mandatory numeric (e.g. E11 ≤3 tCO2e/t H2) — not bypassable by qualitative yes.
        if requirement_id in LOCAL_MANDATORY_NUMERIC:
            return evaluate_local_mandatory_numeric(requirement_id, inputs)

        if inputs.get("evidence_only") and inputs.get("measured_value") is None and inputs.get("boolean_value") is None:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="evidence_insufficient_without_answer",
            )

        if inputs.get("pending_evidence"):
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="pending_evidence",
            )

        if inputs.get("not_applicable_with_justification") and inputs.get("justification"):
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="not_applicable_justified",
                details={
                    "justification": inputs.get("justification"),
                    "applicability_verified": inputs.get("applicability_verified") is True,
                    "substantive_justification": inputs.get("justification"),
                },
            )

        # Allowlisted numeric pilots only.
        pilot_id = f"numeric:{requirement_id}"
        if pilot_id in PILOT_ALLOWLIST and mode == "provisionally_automatically_evaluable":
            numeric = self.evaluate_numeric_pilot(pilot_id, inputs)
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome=numeric.predicate,
                details={"pilot_id": pilot_id, **numeric.details},
            )

        if mode == "provisionally_automatically_evaluable" and pilot_id not in PILOT_ALLOWLIST:
            # Not an allowlisted numeric pilot: reviewed qualitative/boolean judgement may
            # still score the criterion. Do not invent an automatic threshold comparison.
            if "reviewed_qualitative_met" in inputs or "boolean_value" in inputs:
                pass  # fall through to qualitative/boolean handlers below
            else:
                return RequirementEvaluationResult(
                    requirement_id=requirement_id,
                    outcome="manual_judgement_required",
                    details={"reason": "numeric_rule_not_in_pilot_allowlist"},
                )

        if "boolean_value" in inputs:
            return self.evaluate_boolean(
                requirement_id,
                value=inputs.get("boolean_value"),
                pending_evidence=bool(inputs.get("pending_evidence")),
                evidence_only=bool(inputs.get("evidence_only")),
            )

        if "reviewed_qualitative_met" in inputs:
            flag = inputs.get("reviewed_qualitative_met")
            if flag is None:
                return RequirementEvaluationResult(
                    requirement_id=requirement_id,
                    outcome="insufficient_information",
                    details={"reason": "qualitative_review_incomplete"},
                )
            # Conditioned measures require technical-study evidence (B3); GWP alone is insufficient.
            if flag and inputs.get("package_conditioned_measure"):
                if inputs.get("technical_study_demonstrating_impact") is not True:
                    return RequirementEvaluationResult(
                        requirement_id=requirement_id,
                        outcome="insufficient_information",
                        details={"reason": "conditioned_measure_requires_technical_study"},
                    )
            if flag and inputs.get("package_requires_efficiency_and_technical_study"):
                if inputs.get("applicable_energy_efficiency_requirements_met") is not True:
                    return RequirementEvaluationResult(
                        requirement_id=requirement_id,
                        outcome="insufficient_information",
                        details={
                            "reason": "heat_pump_requires_efficiency_and_technical_study_not_gwp_alone"
                        },
                    )
            # Per-requirement Amber/Option validity (e.g. B1 operational intensity until 2030).
            req_until = inputs.get("package_pathway_valid_until")
            period_end = inputs.get("assessment_period_end")
            if flag and req_until:
                from datetime import date as _date

                try:
                    until = _date.fromisoformat(str(req_until)[:10])
                except ValueError:
                    until = None
                try:
                    end = _date.fromisoformat(str(period_end)[:10]) if period_end else None
                except ValueError:
                    end = None
                if until is not None and end is None:
                    return RequirementEvaluationResult(
                        requirement_id=requirement_id,
                        outcome="insufficient_information",
                        details={
                            "reason": "requirement_validity_window_requires_assessment_period_end",
                            "pathway_valid_until": str(req_until),
                        },
                    )
                if until is not None and end is not None and end > until:
                    return RequirementEvaluationResult(
                        requirement_id=requirement_id,
                        outcome="qualitative_not_met",
                        details={
                            "reason": "requirement_validity_window_expired",
                            "pathway_valid_until": str(req_until),
                            "assessment_period_end": str(period_end),
                        },
                    )
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="qualitative_met" if flag else "qualitative_not_met",
                details={"reviewed": True, "note": "qualitative_result_is_not_alignment"},
            )

        if mode in {"manual_judgement", "reconstructed_manual_or_blocked_operator", "unverified"}:
            return self.evaluate_manual(
                requirement_id,
                judgement_provided=bool(inputs.get("judgement_provided")),
                pending_evidence=bool(inputs.get("pending_evidence")),
                user_assertion=inputs.get("user_assertion"),
            )

        if not inputs:
            return RequirementEvaluationResult(
                requirement_id=requirement_id,
                outcome="unanswered",
            )

        return RequirementEvaluationResult(
            requirement_id=requirement_id,
            outcome="manual_judgement_required",
            details={"evaluation_mode": mode},
        )

    def evaluate_group(
        self,
        requirement_id: str,
        logic: str,
        child_results: list[RequirementEvaluationResult],
        *,
        obligation: str = "mandatory",
    ) -> RequirementEvaluationResult:
        return combine_group(requirement_id, logic, child_results, obligation=obligation)

    def evaluate_alternative_pathways(
        self,
        requirement_id: str,
        selected_pathway: Optional[str],
        pathway_results: Dict[str, RequirementEvaluationResult],
    ) -> RequirementEvaluationResult:
        return select_alternative_pathway(requirement_id, selected_pathway, pathway_results)

    def evaluate_applicability(
        self,
        typed_conditions: list[dict],
        context: Mapping[str, Any],
        *,
        logic: str = "all",
    ) -> str:
        return evaluate_typed_conditions(typed_conditions, context, logic=logic)
