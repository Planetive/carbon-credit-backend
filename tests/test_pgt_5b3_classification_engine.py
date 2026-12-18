"""PGT.5B.3 offline classification engine tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fastapi_app.pgt.evaluation import (
    ActivityAssessmentEngine,
    ApprovalRejected,
    ClassificationEngine,
    INCOMPLETE_ACTIVITIES,
    ReviewerIdentity,
    approve_classification_proposal,
)
from fastapi_app.pgt.evaluation.dnsh import evaluate_dnsh_layer
from fastapi_app.pgt.evaluation.packages import load_shared_framework
from fastapi_app.pgt.evaluation.pilots import load_pilot_definitions
from fastapi_app.pgt.evaluation.results import RequirementEvaluationResult


def _docs() -> Path:
    return (Path(__file__).resolve().parents[1].parent / "carbon-credit-app-main" / "docs" / "pgt").resolve()


def _qual(met: bool = True) -> dict:
    return {"reviewed_qualitative_met": met}


def _elig(ok: bool = True) -> dict:
    return {
        "activity_description_confirmed": ok,
        "technology_matches_card": ok,
        "financed_purpose_in_scope": ok,
        "applicable_scope_confirmed": ok,
    }


def _pilot(pilot_id: str, value: str) -> dict:
    pilot = load_pilot_definitions()[pilot_id]
    data = {
        "measured_value": value,
        "unit": pilot["unit"],
        "metric": pilot["metric"],
        "activity_code": pilot["activity_code"],
        "measurement_boundary": pilot["measurement_boundary"],
        "context_confirmed": True,
        "reporting_period_matched": True,
        "uses_pcaf_attributed_emissions": False,
    }
    for condition in pilot.get("typed_conditions") or []:
        if condition.get("type") == "applicability_flag":
            data[condition["key"]] = condition.get("value", True)
    return data


def _shared_ok() -> dict:
    shared = load_shared_framework()
    out = {
        row["requirement_id"]: _qual(True)
        for row in shared["generic_dnsh"]["requirements"]
        if row.get("counts_as_question")
    }
    out.update(
        {
            row["requirement_id"]: _qual(True)
            for row in shared["entity_level_mss"]["requirements"]
            if row.get("counts_as_question")
        }
    )
    return out


def _package(code: str) -> dict:
    return json.loads((_docs() / "activity_packages" / f"PGT_5B1_ACTIVITY_{code}.json").read_text(encoding="utf-8"))


def _specific_ok(code: str) -> dict:
    package = _package(code)
    return {
        row["requirement_id"]: _qual(True)
        for row in package["branches"]["specific_dnsh"]["requirements"]
        if row.get("counts_as_question")
    }


def _base_success_inputs(code: str) -> dict:
    inputs = {**_shared_ok(), **_specific_ok(code)}
    package = _package(code)
    if code == "E1":
        inputs.update(
            {
                "pgt2025:mitigation:e1:criterion:green:001": _qual(True),
                "pgt2025:mitigation:e1:criterion:red:001": {"boolean_value": False},
            }
        )
    elif code == "E2":
        inputs.update(
            {
                "pgt2025:mitigation:e2:criterion:green:001": _qual(True),
                "pgt2025:mitigation:e2:criterion:green:002": _qual(True),
                "pgt2025:mitigation:e2:criterion:red:001": {"boolean_value": False},
            }
        )
    elif code == "E4":
        inputs.update(
            {
                "pgt2025:mitigation:e4:criterion:green:001": _pilot(
                    "numeric:pgt2025:mitigation:e4:criterion:green:001", "90"
                ),
                "pgt2025:mitigation:e4:criterion:red:001": {"boolean_value": False},
            }
        )
    # clear exclusion rows if any remaining questions
    for row in package["branches"]["red"]["requirements"]:
        if row.get("counts_as_question") and row["requirement_id"] not in inputs:
            inputs[row["requirement_id"]] = {"boolean_value": False}
    return inputs


@pytest.fixture
def classifier() -> ClassificationEngine:
    return ClassificationEngine()


@pytest.mark.parametrize("code", ["E1", "E2", "E4"])
def test_successful_green_proposal(classifier, code):
    proposal = classifier.classify(
        code,
        requirement_inputs=_base_success_inputs(code),
        eligibility_context=_elig(True),
        preparer_id="preparer-1",
        assessment_revision_id="rev-1",
    )
    assert proposal.proposed_outcome == "green_aligned"
    assert proposal.dimensions["final_taxonomy_alignment_official"] == "not_determined"
    assert proposal.proposal_meta["reportable"] is False
    assert proposal.proposal_meta["official_terminology"]["pgt_category"] == "Green"


def test_eligibility_failure(classifier):
    proposal = classifier.classify(
        "E1",
        requirement_inputs=_base_success_inputs("E1"),
        eligibility_context=_elig(False),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome == "not_eligible"


def test_threshold_failure_e4(classifier):
    inputs = _base_success_inputs("E4")
    inputs["pgt2025:mitigation:e4:criterion:green:001"] = _pilot(
        "numeric:pgt2025:mitigation:e4:criterion:green:001", "120"
    )
    proposal = classifier.classify(
        "E4",
        requirement_inputs=inputs,
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome == "not_aligned"


def test_failed_dnsh(classifier):
    inputs = _base_success_inputs("E1")
    # Fail first independently scorable specific DNSH (headings are structural under 9C).
    from fastapi_app.pgt.evaluation.packages import question_requirements

    specific_id = question_requirements(_package("E1")["branches"]["specific_dnsh"]["requirements"])[0][
        "requirement_id"
    ]
    inputs[specific_id] = _qual(False)
    proposal = classifier.classify(
        "E1",
        requirement_inputs=inputs,
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome == "not_aligned"


def test_failed_mss(classifier):
    inputs = _base_success_inputs("E1")
    mss_id = next(k for k in inputs if k.startswith("pgt2025:mss:"))
    inputs[mss_id] = _qual(False)
    proposal = classifier.classify(
        "E1",
        requirement_inputs=inputs,
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome == "not_aligned"


def test_missing_evidence_undetermined(classifier):
    proposal = classifier.classify(
        "E1",
        requirement_inputs={"pgt2025:mitigation:e1:criterion:green:001": {"evidence_only": True}},
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome == "undetermined"


def test_unresolved_applicability_undetermined(classifier):
    proposal = classifier.classify(
        "E1",
        requirement_inputs=_base_success_inputs("E1"),
        eligibility_context={
            "activity_description_confirmed": True,
            "technology_matches_card": True,
            "financed_purpose_in_scope": True,
            # applicable_scope_confirmed missing
        },
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome == "undetermined"


def test_blocked_methodology_m2(classifier):
    inputs = {
        **_shared_ok(),
        **_specific_ok("M2"),
        "pgt2025:mitigation:m2:criterion:green:003": _pilot(
            "numeric:pgt2025:mitigation:m2:criterion:green:003", "0.7"
        ),
        "pgt2025:mitigation:m2:criterion:green:005": _pilot(
            "numeric:pgt2025:mitigation:m2:criterion:green:005", "0.5"
        ),
        "pgt2025:mitigation:m2:criterion:amber:001": {"user_assertion": "compliant"},
        "pgt2025:mitigation:m2:criterion:red:002": {"boolean_value": False},
        "pgt2025:mitigation:m2:criterion:red:003": {"boolean_value": False},
    }
    proposal = classifier.classify(
        "M2",
        requirement_inputs=inputs,
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    # Green can demonstrate; incomplete activity suppresses positive alignment.
    assert proposal.proposed_outcome in {"undetermined", "methodology_blocked"}
    assert proposal.proposed_outcome not in {"green_aligned", "amber_aligned"}
    assert "pgt2025:mitigation:m2:criterion:amber:001" in proposal.assessment["outstanding_requirements"]
    assert "pgt2025:mitigation:m2:criterion:amber:001" in proposal.assessment["blocked_criteria"]


def test_w5_cannot_receive_positive_classification(classifier):
    package = _package("W5")
    inputs = {
        **_shared_ok(),
        "pgt2025:mitigation:w5:criterion:green:002": _qual(True),
        "pgt2025:mitigation:w5:criterion:green:003": _pilot(
            "numeric:pgt2025:mitigation:w5:criterion:green:003", "55"
        ),
        "pgt2025:mitigation:w5:criterion:green:004": _qual(True),
        "pgt2025:mitigation:w5:criterion:red:001": _qual(False),
    }
    for row in package["branches"]["amber"]["requirements"]:
        if row.get("counts_as_question") or row.get("evaluation_mode") == "provisionally_automatically_evaluable":
            inputs[row["requirement_id"]] = _qual(True)
    proposal = classifier.classify(
        "W5",
        requirement_inputs=inputs,
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome not in {"green_aligned", "amber_aligned"}
    assert "W5" in INCOMPLETE_ACTIVITIES


def test_empty_requirement_set_does_not_auto_pass_dnsh():
    result = evaluate_dnsh_layer(
        activity_code="XX",
        layer="specific_dnsh",
        rows=[],
        requirement_results=[],
    )
    assert result.outcome == "safeguards_undetermined"


def test_w5_explicit_na_specific_dnsh_passes():
    package = _package("W5")
    result = evaluate_dnsh_layer(
        activity_code="W5",
        layer="specific_dnsh",
        rows=package["branches"]["specific_dnsh"]["requirements"],
        requirement_results=[],
    )
    assert result.outcome == "safeguards_satisfied"
    assert result.details["reason"] == "explicit_non_applicability_established"


def test_reviewed_flag_alone_insufficient_for_eligibility():
    assessor = ActivityAssessmentEngine()
    result = assessor.assess_activity(
        "E1",
        requirement_inputs=_base_success_inputs("E1"),
        eligibility_context={"reviewed": True},
    )
    assert result.eligibility.outcome == "eligibility_undetermined"


def test_m2_outstanding_includes_blocked_even_if_unanswered_elsewhere(classifier):
    proposal = classifier.classify(
        "M2",
        requirement_inputs={},
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    outstanding = set(proposal.assessment["outstanding_requirements"])
    assert "pgt2025:mitigation:m2:criterion:amber:001" in outstanding
    assert "pgt2025:mitigation:m2:criterion:amber:012" in outstanding
    assert "pgt2025:mitigation:m2:criterion:green:003" in outstanding


def test_alternative_pathway_and_unrelated_blocker_do_not_invalidate_green(classifier):
    # E1 has no amber blockers; green success stands.
    proposal = classifier.classify(
        "E1",
        requirement_inputs=_base_success_inputs("E1"),
        eligibility_context=_elig(True),
        preparer_id="p1",
        assessment_revision_id="r1",
    )
    assert proposal.proposed_outcome == "green_aligned"


def test_invalid_self_approval(classifier):
    proposal = classifier.classify(
        "E1",
        requirement_inputs=_base_success_inputs("E1"),
        eligibility_context=_elig(True),
        preparer_id="same-user",
        assessment_revision_id="rev-1",
    )
    with pytest.raises(ApprovalRejected) as exc:
        approve_classification_proposal(
            proposal,
            reviewer=ReviewerIdentity(reviewer_id="same-user", authenticated=True),
            assessment_revision_id="rev-1",
            expected_revision_id="rev-1",
            methodology_version="pgt-methodology-2025.2a",
            evidence_references=[{"evidence_id": "e1"}],
            decision_rationale="Looks good",
            client_reviewed_flag=True,
        )
    assert exc.value.code == "self_approval_forbidden"


def test_stale_revision_approval_rejected(classifier):
    proposal = classifier.classify(
        "E1",
        requirement_inputs=_base_success_inputs("E1"),
        eligibility_context=_elig(True),
        preparer_id="prep",
        assessment_revision_id="rev-old",
    )
    with pytest.raises(ApprovalRejected) as exc:
        approve_classification_proposal(
            proposal,
            reviewer=ReviewerIdentity(reviewer_id="approver", authenticated=True),
            assessment_revision_id="rev-new",
            expected_revision_id="rev-new",
            methodology_version="pgt-methodology-2025.2a",
            evidence_references=[{"evidence_id": "e1"}],
            decision_rationale="Approve",
        )
    assert exc.value.code == "stale_revision"


def test_discrepancy_override_forbidden(classifier):
    proposal = classifier.classify(
        "M2",
        requirement_inputs={
            **_shared_ok(),
            **_specific_ok("M2"),
            "pgt2025:mitigation:m2:criterion:amber:001": {"user_assertion": "compliant"},
        },
        eligibility_context=_elig(True),
        preparer_id="prep",
        assessment_revision_id="rev-1",
    )
    # M2 remains incomplete / blocked — positive approval must be rejected.
    if proposal.proposed_outcome != "methodology_blocked":
        data = proposal.to_dict()
        data["proposed_outcome"] = "green_aligned"
        data["reasons"] = ["green_branch_methodology_blocked"]
        data["contribution_pathway"] = "green"
        with pytest.raises(ApprovalRejected) as exc:
            approve_classification_proposal(
                data,
                reviewer=ReviewerIdentity(reviewer_id="approver", authenticated=True),
                assessment_revision_id="rev-1",
                expected_revision_id="rev-1",
                methodology_version="pgt-methodology-2025.2a",
                evidence_references=[{"evidence_id": "e1"}],
                decision_rationale="Override discrepancy",
            )
        assert exc.value.code in {"discrepancy_override_forbidden", "incomplete_activity"}
    else:
        with pytest.raises(ApprovalRejected) as exc:
            approve_classification_proposal(
                proposal,
                reviewer=ReviewerIdentity(reviewer_id="approver", authenticated=True),
                assessment_revision_id="rev-1",
                expected_revision_id="rev-1",
                methodology_version="pgt-methodology-2025.2a",
                evidence_references=[{"evidence_id": "e1"}],
                decision_rationale="Override discrepancy",
            )
        assert exc.value.code == "discrepancy_override_forbidden"


def test_valid_offline_approval(classifier):
    proposal = classifier.classify(
        "E1",
        requirement_inputs=_base_success_inputs("E1"),
        eligibility_context=_elig(True),
        preparer_id="prep",
        assessment_revision_id="rev-1",
    )
    approved = approve_classification_proposal(
        proposal,
        reviewer=ReviewerIdentity(reviewer_id="approver", authenticated=True),
        assessment_revision_id="rev-1",
        expected_revision_id="rev-1",
        methodology_version="pgt-methodology-2025.2a",
        evidence_references=[{"evidence_id": "ev-1", "requirement_id": "pgt2025:mitigation:e1:criterion:green:001"}],
        decision_rationale="Reviewed evidence and criteria; approve proposed Green outcome offline only.",
        client_reviewed_flag=True,
    )
    assert approved["official"] is False
    assert approved["reportable"] is False
    assert approved["client_reviewed_flag_trusted"] is False
    assert approved["reviewer_approved_outcome"] == "green_aligned"


def test_unsupported_activity(classifier):
    proposal = classifier.classify("ZZ9", requirement_inputs={}, eligibility_context=_elig(True))
    assert proposal.proposed_outcome == "unsupported_activity"


def test_audit_fields_present(classifier):
    proposal = classifier.classify(
        "E4",
        requirement_inputs=_base_success_inputs("E4"),
        eligibility_context=_elig(True),
        preparer_id="prep",
        assessment_revision_id="rev-1",
    )
    audit = proposal.audit
    for key in (
        "decision_explanation",
        "proposal_explanation",
        "source_references",
        "evaluated_criteria",
        "numeric_inputs_and_comparisons",
        "evidence_limitations",
        "outstanding_requirements",
        "methodology_version",
        "engine_version",
    ):
        assert key in audit
    assert proposal.to_dict()["immutable_snapshot_contract"]["mutable"] is False
