"""PGT.10A.1 — structural false-positive fixes, numeric enforcement, self-contained package."""

from __future__ import annotations

from datetime import date
from uuid import UUID, uuid4

import pytest

from fastapi_app.pgt.evaluation import ClassificationEngine
from fastapi_app.pgt.evaluation.classification import PRIORITY_CLASSIFIABLE
from fastapi_app.pgt.evaluation.local_numeric import LOCAL_MANDATORY_NUMERIC, evaluate_local_mandatory_numeric
from fastapi_app.pgt.evaluation.packages import (
    PACKAGE_VERSION,
    clear_package_caches,
    load_activity_package,
    load_package_manifest,
    question_requirements,
    runtime_package_dir,
)
from fastapi_app.pgt.evaluation.pilots import load_pilot_definitions
from fastapi_app.pgt.models import PgtAssessment, PgtAssessmentActivity, PgtRevision
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from fastapi_app.pgt import classification_service
from tests.test_phase_a_tenant_isolation import USER_A
from tests.test_pgt_9c_activity_coverage import (
    COUNTERPARTY,
    ORG_A,
    VERSION,
    _elig,
    _fill_dnsh_and_red,
    _ready,
    _shared_ok,
)
from tests.test_uop_drafts import UopMemorySession

FALSE_POSITIVE_IDS = (
    ("B1", "green", "green:001"),
    ("B3", "green", "green:042"),
    ("E8", "green", "green:002"),
    ("T1", "green", "green:005"),
    ("T1", "amber", "amber:001"),
    ("T1", "amber", "amber:004"),
    ("E5", "green", "green:001"),
    ("B3", "green", "green:047"),  # Mobility
    ("B1", "green", "green:022"),  # Applicable certifications
)


@pytest.fixture(autouse=True)
def _reload_packages():
    clear_package_caches()
    load_pilot_definitions.cache_clear()
    yield
    clear_package_caches()
    load_pilot_definitions.cache_clear()


@pytest.fixture
def taxonomy_on(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("PGT_ISOLATED_ENVIRONMENT", "1")
    monkeypatch.setenv("APP_ENV", "isolated_local")


def test_package_version_is_2a5_and_self_contained():
    assert PACKAGE_VERSION == "pgt-evaluation-package-2025.2a.5"
    manifest = load_package_manifest()
    assert manifest["package_version"] == PACKAGE_VERSION
    assert manifest.get("self_contained") is True
    assert manifest.get("frontend_docs_dependency") is False
    bundle = runtime_package_dir() / "PGT_EVALUATOR_RULES_BUNDLE.json"
    assert bundle.is_file()
    # Prior packages preserved.
    root = runtime_package_dir().parent
    assert (root / "pgt-evaluation-package-2025.2a.4").is_dir()
    assert (root / "pgt-evaluation-package-2025.2a.3").is_dir()


def test_evaluator_loads_without_frontend_candidate(monkeypatch, tmp_path):
    """Backend-only: even if SPA docs path is gone, runtime bundle must work."""
    from fastapi_app.pgt.evaluation import engine as eng_mod
    from fastapi_app.pgt.evaluation import pilots as pilots_mod

    monkeypatch.setattr(
        eng_mod,
        "_docs_pgt_candidate_fallback",
        lambda: tmp_path / "missing_candidate.json",
    )
    monkeypatch.setattr(
        pilots_mod,
        "_legacy_candidate3_path",
        lambda: tmp_path / "missing_candidate.json",
    )
    load_pilot_definitions.cache_clear()
    pilots = load_pilot_definitions()
    assert "numeric:pgt2025:mitigation:e4:criterion:green:001" in pilots
    engine = eng_mod.RequirementEvaluationEngine()
    assert engine.candidate_path.name == "PGT_EVALUATOR_RULES_BUNDLE.json"


@pytest.mark.parametrize("code,branch,suffix", FALSE_POSITIVE_IDS)
def test_structural_headings_not_in_question_requirements(code, branch, suffix):
    package = load_activity_package(code)
    rows = package["branches"][branch]["requirements"]
    row = next(r for r in rows if r["requirement_id"].endswith(suffix))
    assert row.get("evaluation_mode") in {
        "structural_parent_or_fragment",
        "non_question",
        "compound_parent",
        "branch_applicability_selector",
    }
    assert row["requirement_id"] not in {
        q["requirement_id"] for q in question_requirements(rows)
    }


def _green_outcome(proposal) -> str:
    return proposal.dimensions["green_substantial_contribution"]


def _amber_outcome(proposal) -> str:
    return proposal.dimensions["amber_substantial_contribution"]


def test_heading_only_response_does_not_demonstrate_contribution():
    engine = ClassificationEngine()
    for code, branch, suffix in FALSE_POSITIVE_IDS[:5]:
        package = load_activity_package(code)
        rid = next(
            r["requirement_id"]
            for r in package["branches"][branch]["requirements"]
            if r["requirement_id"].endswith(suffix)
        )
        inputs = _shared_ok()
        _fill_dnsh_and_red(code, inputs)
        inputs[rid] = {"reviewed_qualitative_met": True}
        result = engine.classify(
            code,
            requirement_inputs=inputs,
            eligibility_context=_elig(code, period_end="2029-12-31"),
        )
        layer = _green_outcome(result) if branch == "green" else _amber_outcome(result)
        assert layer != "contribution_demonstrated", (code, suffix, layer)


def test_b1_certification_name_alone_does_not_demonstrate():
    engine = ClassificationEngine()
    inputs = _shared_ok()
    _fill_dnsh_and_red("B1", inputs)
    inputs["pgt2025:mitigation:b1:criterion:green:023"] = {"reviewed_qualitative_met": True}  # LEED name
    result = engine.classify(
        "B1",
        requirement_inputs=inputs,
        eligibility_context=_elig("B1", period_end="2029-12-31"),
    )
    assert _green_outcome(result) != "contribution_demonstrated"


def test_b1_residential_savings_pathway_demonstrates():
    engine = ClassificationEngine()
    inputs = _shared_ok()
    _fill_dnsh_and_red("B1", inputs)
    inputs["pgt2025:mitigation:b1:criterion:green:004"] = {"reviewed_qualitative_met": True}
    result = engine.classify(
        "B1",
        requirement_inputs=inputs,
        eligibility_context=_elig("B1", period_end="2029-12-31"),
    )
    assert _green_outcome(result) == "contribution_demonstrated"


def test_b1_operational_intensity_requires_period_and_rejects_after_2030():
    engine = ClassificationEngine()
    inputs = _shared_ok()
    _fill_dnsh_and_red("B1", inputs)
    inputs["pgt2025:mitigation:b1:criterion:green:019"] = {
        "measured_value": "20",
        "unit": "kgCO2e/m2/year",
        "measurement_boundary": "building_operational",
        "context_confirmed": True,
        "reporting_period_matched": True,
        "uses_pcaf_attributed_emissions": False,
        "assessment_period_end": "2031-01-01",
        "metric": "Building operational emissions intensity",
        "activity_code": "B1",
    }
    result = engine.classify(
        "B1",
        requirement_inputs=inputs,
        eligibility_context=_elig("B1", period_end="2031-01-01"),
    )
    assert _green_outcome(result) != "contribution_demonstrated"


def test_b3_heat_pump_gwp_alone_insufficient():
    out = evaluate_local_mandatory_numeric(
        "pgt2025:mitigation:b3:criterion:green:016",
        {
            "measured_value": "500",
            "unit": "GWP",
            "measurement_boundary": "heat_pump_refrigerant",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
        },
    )
    assert out.outcome == "insufficient_information"
    assert "technical_study" in (out.details or {}).get("reason", "")


def test_b3_heat_pump_with_efficiency_and_study_passes():
    out = evaluate_local_mandatory_numeric(
        "pgt2025:mitigation:b3:criterion:green:016",
        {
            "measured_value": "500",
            "unit": "GWP",
            "measurement_boundary": "heat_pump_refrigerant",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
            "technical_study_demonstrating_impact": True,
            "applicable_energy_efficiency_requirements_met": True,
        },
    )
    assert out.outcome == "threshold_met"


def test_negative_measured_value_rejected():
    out = evaluate_local_mandatory_numeric(
        "pgt2025:mitigation:e11:criterion:green:001",
        {
            "measured_value": "-1",
            "unit": "tCO2e/t hydrogen",
            "measurement_boundary": "verified_lifecycle",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
        },
    )
    assert out.outcome == "invalid_measurement_context"
    assert (out.details or {}).get("reason") == "negative_value_not_permitted"


def test_incorrect_unit_rejected():
    out = evaluate_local_mandatory_numeric(
        "pgt2025:mitigation:e11:criterion:green:001",
        {
            "measured_value": "2",
            "unit": "kgCO2e/t hydrogen",
            "measurement_boundary": "verified_lifecycle",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
        },
    )
    assert out.outcome == "invalid_measurement_context"


def test_amber_missing_period_end_does_not_bypass_window():
    engine = ClassificationEngine()
    inputs = _shared_ok()
    _fill_dnsh_and_red("T1", inputs)
    inputs["pgt2025:mitigation:t1:criterion:amber:002"] = {
        "measured_value": "10",
        "unit": "gCO2e/passenger-km",
        "measurement_boundary": "vehicle_fleet_direct",
        "context_confirmed": True,
        "reporting_period_matched": True,
        "uses_pcaf_attributed_emissions": False,
        "activity_code": "T1",
        "metric": "Direct emissions per passenger-km",
    }
    elig = _elig("T1", ok=True)
    elig.pop("assessment_period_end", None)
    result = engine.classify("T1", requirement_inputs=inputs, eligibility_context=elig)
    assert _amber_outcome(result) in {
        "contribution_undetermined",
        "contribution_not_demonstrated",
    }
    assert _amber_outcome(result) != "contribution_demonstrated"


def test_t1_diesel_hybrid_promoted_and_usable():
    package = load_activity_package("T1")
    hybrid = next(
        r
        for r in package["branches"]["amber"]["requirements"]
        if r["requirement_id"].endswith("amber:003")
    )
    assert hybrid.get("counts_as_question") is True
    assert hybrid.get("evaluation_mode") != "compound_parent"


def test_e8_option_1b_still_blocked():
    package = load_activity_package("E8")
    opt = next(
        r
        for r in package["branches"]["green"]["requirements"]
        if r["requirement_id"].endswith("green:007")
    )
    assert opt.get("blocked") is True


def test_b1_amber_is_non_question():
    package = load_activity_package("B1")
    for row in package["branches"]["amber"]["requirements"]:
        assert row.get("evaluation_mode") == "non_question"
        assert row.get("counts_as_question") is False


def test_persisted_api_heading_only_b1_not_approved(taxonomy_on):
    inputs = _shared_ok()
    _fill_dnsh_and_red("B1", inputs)
    inputs["pgt2025:mitigation:b1:criterion:green:001"] = {"reviewed_qualitative_met": True}
    result = ClassificationEngine().classify(
        "B1",
        requirement_inputs=inputs,
        eligibility_context=_elig("B1", period_end="2029-12-31"),
        preparer_id=str(USER_A),
        assessment_revision_id=str(uuid4()),
    )
    assert _green_outcome(result) != "contribution_demonstrated"
    assert result.proposed_outcome != "green_aligned"
