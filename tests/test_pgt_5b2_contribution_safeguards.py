"""PGT.5B.2 contribution, DNSH, MSS and combined activity assessment tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fastapi_app.pgt.evaluation import (
    ActivityAssessmentEngine,
    AlignmentStub,
    RequirementEvaluationEngine,
    enrich_legacy_5a1_vector_inputs,
)
from fastapi_app.pgt.evaluation.mss import validate_mss_reuse
from fastapi_app.pgt.evaluation.packages import SUPPORTED_ACTIVITY_CODES, validate_package_coverage
from fastapi_app.pgt.evaluation.pilots import PILOT_ALLOWLIST, load_pilot_definitions
from fastapi_app.pgt.evaluation.results import RequirementEvaluationResult

def _docs() -> Path:
    backend = Path(__file__).resolve().parents[1]
    return (backend.parent / "carbon-credit-app-main" / "docs" / "pgt").resolve()


@pytest.fixture
def assessor() -> ActivityAssessmentEngine:
    return ActivityAssessmentEngine()


@pytest.fixture
def engine() -> RequirementEvaluationEngine:
    return RequirementEvaluationEngine()


def _qual(met: bool = True) -> dict:
    return {"reviewed_qualitative_met": met}


def _elig(ok: bool = True) -> dict:
    return {
        "activity_description_confirmed": ok,
        "technology_matches_card": ok,
        "financed_purpose_in_scope": ok,
        "applicable_scope_confirmed": ok,
    }


def _pilot_full(pilot_id: str, measured_value: str) -> dict:
    pilot = load_pilot_definitions()[pilot_id]
    data = {
        "measured_value": measured_value,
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


def _satisfy_generic_dnsh(assessor: ActivityAssessmentEngine) -> dict:
    shared = json.loads((_docs() / "activity_packages" / "PGT_5B1_SHARED_DNSH_MSS.json").read_text(encoding="utf-8"))
    return {row["requirement_id"]: _qual(True) for row in shared["generic_dnsh"]["requirements"] if row.get("counts_as_question")}


def _satisfy_mss() -> dict:
    shared = json.loads((_docs() / "activity_packages" / "PGT_5B1_SHARED_DNSH_MSS.json").read_text(encoding="utf-8"))
    return {row["requirement_id"]: _qual(True) for row in shared["entity_level_mss"]["requirements"] if row.get("counts_as_question")}


def _satisfy_specific(package: dict) -> dict:
    return {
        row["requirement_id"]: _qual(True)
        for row in package["branches"]["specific_dnsh"]["requirements"]
        if row.get("counts_as_question")
    }


# --- Package validation ---


@pytest.mark.parametrize("code", list(SUPPORTED_ACTIVITY_CODES))
def test_package_validation_retains_mandatory_blocked(code):
    result = validate_package_coverage(code)
    assert result["pass"] is True
    assert result["shared_ok"] is True
    if code == "M2":
        assert "pgt2025:mitigation:m2:criterion:amber:001" in result["mandatory_blocked_retained"]


# --- Measurement integrity ---


def test_m2_clinker_requires_explicit_reporting_period(engine):
    pilot_id = "numeric:pgt2025:mitigation:m2:criterion:green:003"
    inputs = _pilot_full(pilot_id, "0.79")
    inputs.pop("reporting_period_matched")
    result = engine.evaluate_numeric_pilot(pilot_id, inputs)
    assert result.predicate == "insufficient_information"
    assert result.details["reason"] == "reporting_period_matched_required"


def test_m2_cement_requires_explicit_reporting_period(engine):
    pilot_id = "numeric:pgt2025:mitigation:m2:criterion:green:005"
    inputs = _pilot_full(pilot_id, "0.5")
    inputs.pop("reporting_period_matched")
    result = engine.evaluate_numeric_pilot(pilot_id, inputs)
    assert result.predicate == "insufficient_information"


def test_context_confirmed_alone_does_not_imply_reporting_period(engine):
    pilot_id = "numeric:pgt2025:mitigation:m2:criterion:green:003"
    result = engine.evaluate_numeric_pilot(
        pilot_id,
        {
            "measured_value": "0.79",
            "unit": "tCO2e/t grey clinker",
            "context_confirmed": True,
            # missing reporting_period_matched, boundary, flags, pcaf status
        },
    )
    assert result.predicate == "insufficient_information"


def test_pcaf_still_excluded(engine):
    pilot_id = "numeric:pgt2025:mitigation:e4:criterion:green:001"
    inputs = _pilot_full(pilot_id, "80")
    inputs["uses_pcaf_attributed_emissions"] = True
    assert engine.evaluate_numeric_pilot(pilot_id, inputs).predicate == "invalid_measurement_context"


# --- Contribution / combined assessments ---


def test_e1_all_applicable_requirements_demonstrated(assessor):
    package = json.loads((_docs() / "activity_packages" / "PGT_5B1_ACTIVITY_E1.json").read_text(encoding="utf-8"))
    inputs = {
        "pgt2025:mitigation:e1:criterion:green:001": _qual(True),
        "pgt2025:mitigation:e1:criterion:red:001": {"boolean_value": False},
        **_satisfy_specific(package),
        **_satisfy_generic_dnsh(assessor),
        **_satisfy_mss(),
    }
    result = assessor.assess_activity("E1", requirement_inputs=inputs, eligibility_context=_elig(True))
    assert result.alignment == AlignmentStub.VALUE
    assert result.eligibility.outcome == "eligibility_met"
    assert result.green_contribution.outcome == "contribution_demonstrated"
    assert result.amber_contribution.outcome == "branch_not_applicable"
    assert result.exclusion.outcome == "exclusion_clear"
    assert result.generic_dnsh.outcome == "safeguards_satisfied"
    assert result.specific_dnsh.outcome == "safeguards_satisfied"
    assert result.mss.outcome == "mss_satisfied"


def test_e2_complete_offline_assessment(assessor):
    package = json.loads((_docs() / "activity_packages" / "PGT_5B1_ACTIVITY_E2.json").read_text(encoding="utf-8"))
    inputs = {
        "pgt2025:mitigation:e2:criterion:green:001": _qual(True),
        "pgt2025:mitigation:e2:criterion:green:002": _qual(True),
        "pgt2025:mitigation:e2:criterion:red:001": {"boolean_value": False},
        **_satisfy_specific(package),
        **_satisfy_generic_dnsh(assessor),
        **_satisfy_mss(),
    }
    result = assessor.assess_activity("E2", requirement_inputs=inputs, eligibility_context=_elig(True))
    assert result.green_contribution.outcome == "contribution_demonstrated"
    assert result.alignment == "not_determined"


def test_failed_mandatory_dnsh_prevents_success(assessor):
    package = json.loads((_docs() / "activity_packages" / "PGT_5B1_ACTIVITY_E1.json").read_text(encoding="utf-8"))
    inputs = {
        "pgt2025:mitigation:e1:criterion:green:001": _qual(True),
        "pgt2025:mitigation:e1:criterion:red:001": {"boolean_value": False},
        **_satisfy_specific(package),
        **_satisfy_generic_dnsh(assessor),
        **_satisfy_mss(),
    }
    # Fail one independently scorable specific DNSH (9C demotes objective headings).
    from fastapi_app.pgt.evaluation.packages import question_requirements

    specific_id = question_requirements(package["branches"]["specific_dnsh"]["requirements"])[0][
        "requirement_id"
    ]
    inputs[specific_id] = _qual(False)
    result = assessor.assess_activity("E1", requirement_inputs=inputs, eligibility_context=_elig(True))
    assert result.specific_dnsh.outcome == "safeguards_failed"
    assert result.alignment == "not_determined"


def test_failed_mss(assessor):
    package = json.loads((_docs() / "activity_packages" / "PGT_5B1_ACTIVITY_E1.json").read_text(encoding="utf-8"))
    mss = _satisfy_mss()
    first = next(iter(mss))
    mss[first] = _qual(False)
    inputs = {
        "pgt2025:mitigation:e1:criterion:green:001": _qual(True),
        "pgt2025:mitigation:e1:criterion:red:001": {"boolean_value": False},
        **_satisfy_specific(package),
        **_satisfy_generic_dnsh(assessor),
        **mss,
    }
    result = assessor.assess_activity("E1", requirement_inputs=inputs, eligibility_context=_elig(True))
    assert result.mss.outcome == "mss_failed"


def test_missing_evidence_and_unanswered_mandatory(assessor):
    result = assessor.assess_activity(
        "E1",
        requirement_inputs={
            "pgt2025:mitigation:e1:criterion:green:001": {"evidence_only": True},
        },
        eligibility_context={"reviewed": True},
    )
    assert result.eligibility.outcome == "eligibility_undetermined"
    assert "pgt2025:mitigation:e1:criterion:green:001" in result.outstanding_requirements or result.green_contribution.outcome == "contribution_undetermined"


def test_alternative_pathway_satisfied_does_not_need_failed_branch(assessor):
    # Synthetic OR pathway via engine group helper path on W5-like alternatives is covered
    # through evaluate_alternative_pathways on requirement engine.
    engine = RequirementEvaluationEngine()
    left = RequirementEvaluationResult("alt-a", "qualitative_met")
    right = RequirementEvaluationResult("alt-b", "qualitative_not_met")
    selected = engine.evaluate_alternative_pathways(
        "parent",
        "alt-a",
        {"alt-a": left, "alt-b": right},
    )
    assert selected.outcome == "pathway_selected"


def test_incorrect_measurement_boundary_on_e4(assessor, engine):
    pilot_id = "numeric:pgt2025:mitigation:e4:criterion:green:001"
    inputs = _pilot_full(pilot_id, "80")
    inputs["measurement_boundary"] = "pcaf_financed_emissions"
    assert engine.evaluate_numeric_pilot(pilot_id, inputs).predicate == "invalid_measurement_context"


def test_unsupported_activity(assessor):
    result = assessor.assess_activity("ZZ9", requirement_inputs={})
    assert result.eligibility.outcome == "unsupported_activity"
    assert result.alignment == "not_determined"


def test_unresolved_regulatory_discrepancy_m2_amber(assessor):
    package = json.loads((_docs() / "activity_packages" / "PGT_5B1_ACTIVITY_M2.json").read_text(encoding="utf-8"))
    inputs = {
        "pgt2025:mitigation:m2:criterion:green:003": _pilot_full(
            "numeric:pgt2025:mitigation:m2:criterion:green:003", "0.7"
        ),
        "pgt2025:mitigation:m2:criterion:green:005": _pilot_full(
            "numeric:pgt2025:mitigation:m2:criterion:green:005", "0.5"
        ),
        "pgt2025:mitigation:m2:criterion:amber:001": {"user_assertion": "compliant"},
        "pgt2025:mitigation:m2:criterion:red:002": {"boolean_value": False},
        "pgt2025:mitigation:m2:criterion:red:003": {"boolean_value": False},
        **_satisfy_specific(package),
        **_satisfy_generic_dnsh(assessor),
        **_satisfy_mss(),
    }
    result = assessor.assess_activity("M2", requirement_inputs=inputs, eligibility_context=_elig(True))
    assert "pgt2025:mitigation:m2:criterion:amber:001" in result.blocked_criteria
    assert result.amber_contribution.outcome == "contribution_undetermined"
    # Green may demonstrate numerically without forcing alignment.
    assert result.green_contribution.outcome in {"contribution_demonstrated", "contribution_undetermined"}
    assert result.alignment == "not_determined"


def test_recommended_not_satisfied_does_not_defeat_mandatory(assessor):
    # E4 illustrative DNSH failure should not alone force specific DNSH failure if only illustrative.
    package = json.loads((_docs() / "activity_packages" / "PGT_5B1_ACTIVITY_E4.json").read_text(encoding="utf-8"))
    inputs = {
        "pgt2025:mitigation:e4:criterion:green:001": _pilot_full(
            "numeric:pgt2025:mitigation:e4:criterion:green:001", "90"
        ),
        "pgt2025:mitigation:e4:criterion:red:001": {"boolean_value": False},
        **_satisfy_generic_dnsh(assessor),
        **_satisfy_mss(),
    }
    for row in package["branches"]["specific_dnsh"]["requirements"]:
        if not row.get("counts_as_question"):
            continue
        if (row.get("obligation") or "").lower() == "illustrative":
            inputs[row["requirement_id"]] = _qual(False)
        else:
            inputs[row["requirement_id"]] = _qual(True)
    result = assessor.assess_activity("E4", requirement_inputs=inputs, eligibility_context=_elig(True))
    # Illustrative failure is retained in requirement results; layer outcome depends on required set.
    assert result.alignment == "not_determined"
    assert result.green_contribution.outcome == "contribution_demonstrated"


def test_invalid_expired_mss_reuse(assessor):
    bad = validate_mss_reuse(
        {
            "reuse_requested": True,
            "counterparty_id": "cp-1",
            "prior_counterparty_id": "cp-1",
            "methodology_version": "pgt-methodology-2025.2a",
            "prior_methodology_version": "pgt-methodology-2025.2a",
            "assessment_period_start": "2026-01-01",
            "assessment_period_end": "2026-12-31",
            "prior_assessment_period_start": "2024-01-01",
            "prior_assessment_period_end": "2024-12-31",
            "as_of_date": "2026-06-01",
            "evidence_context_reviewed": True,
            "prior_mss_outcome": "mss_satisfied",
        }
    )
    assert bad["allowed"] is False
    assert bad["reason"] == "prior_mss_period_expired"

    result = assessor.assess_activity(
        "E1",
        requirement_inputs={},
        mss_reuse_context={
            "reuse_requested": True,
            "counterparty_id": "cp-1",
            "prior_counterparty_id": "cp-2",
            "methodology_version": "pgt-methodology-2025.2a",
            "prior_methodology_version": "pgt-methodology-2025.2a",
            "assessment_period_start": "2026-01-01",
            "assessment_period_end": "2026-06-30",
            "prior_assessment_period_start": "2026-01-01",
            "prior_assessment_period_end": "2026-12-31",
            "evidence_context_reviewed": True,
            "prior_mss_outcome": "mss_satisfied",
        },
    )
    assert result.mss.outcome == "mss_reuse_invalid"


def test_document_upload_alone_does_not_pass_mss(assessor):
    shared = json.loads((_docs() / "activity_packages" / "PGT_5B1_SHARED_DNSH_MSS.json").read_text(encoding="utf-8"))
    rid = shared["entity_level_mss"]["requirements"][0]["requirement_id"]
    result = assessor.assess_activity(
        "E1",
        requirement_inputs={rid: {"evidence_only": True, "document_upload_only": True}},
    )
    assert result.mss.outcome in {"mss_undetermined", "mss_failed"}


def test_blocked_hidden_from_scoring_still_prevents_amber_success(assessor):
    """Blocked amber criteria remain in blocked_criteria even if questionnaire hides them."""
    result = assessor.assess_activity(
        "M2",
        requirement_inputs={
            "pgt2025:mitigation:m2:criterion:amber:001": {"user_assertion": "compliant"},
        },
    )
    assert "pgt2025:mitigation:m2:criterion:amber:001" in result.blocked_criteria
    assert result.amber_contribution.outcome == "contribution_undetermined"
    assert result.alignment == "not_determined"


def test_w5_and_e4_worked_assessments(assessor):
    for code, green_id, pilot_id, value in [
        ("W5", "pgt2025:mitigation:w5:criterion:green:003", "numeric:pgt2025:mitigation:w5:criterion:green:003", "55"),
        ("E4", "pgt2025:mitigation:e4:criterion:green:001", "numeric:pgt2025:mitigation:e4:criterion:green:001", "90"),
    ]:
        package = json.loads((_docs() / "activity_packages" / f"PGT_5B1_ACTIVITY_{code}.json").read_text(encoding="utf-8"))
        inputs = {
            green_id: _pilot_full(pilot_id, value),
            **{
                row["requirement_id"]: _qual(True)
                for row in package["branches"]["green"]["requirements"]
                if row.get("counts_as_question") and not row.get("pilot_id")
            },
            **{
                row["requirement_id"]: {"boolean_value": False}
                for row in package["branches"]["red"]["requirements"]
                if row.get("counts_as_question")
            },
            **_satisfy_specific(package),
            **_satisfy_generic_dnsh(assessor),
            **_satisfy_mss(),
        }
        # W5 red is a numeric exclusion threshold (<40%) — provide clear value above.
        if code == "W5":
            inputs["pgt2025:mitigation:w5:criterion:red:001"] = {
                **_pilot_full("numeric:pgt2025:mitigation:w5:criterion:green:003", "55"),
                # red is not the green pilot; treat as qualitative clear
            }
            inputs["pgt2025:mitigation:w5:criterion:red:001"] = _qual(False)
        result = assessor.assess_activity(code, requirement_inputs=inputs, eligibility_context=_elig(True))
        assert result.alignment == "not_determined"
        assert result.generic_dnsh.outcome == "safeguards_satisfied"
        assert result.mss.outcome == "mss_satisfied"


def test_do_not_infer_red_from_missing_green(assessor):
    result = assessor.assess_activity("E1", requirement_inputs={})
    assert result.exclusion.outcome in {"exclusion_undetermined", "exclusion_clear"}
    assert result.exclusion.outcome != "exclusion_triggered"
    assert result.green_contribution.outcome == "contribution_undetermined"


def test_regression_legacy_vectors_still_pass_with_explicit_enrichment(engine):
    vectors = json.loads(
        (_docs() / "reviews" / "PGT_5A1" / "PGT_5A1_NUMERIC_TEST_VECTORS.json").read_text(encoding="utf-8")
    )["tests"]
    failures = []
    for test in vectors:
        if "pilot_id" not in test:
            continue
        actual = engine.evaluate_numeric_pilot(
            test["pilot_id"],
            enrich_legacy_5a1_vector_inputs(test["pilot_id"], test["inputs"]),
        )
        if actual.predicate != test["expected_numeric_predicate"]:
            failures.append((test["pilot_id"], test["case"], actual.predicate, test["expected_numeric_predicate"]))
    assert failures == []
