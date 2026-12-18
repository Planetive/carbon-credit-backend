"""PGT.9B — five additional local-pilot activities + 9A gap checks.

Under package 2025.2a.4, W3 green and W4 amber are methodology-restricted;
9B green coverage therefore excludes W3, and amber asserts the W4 block.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID, uuid4

import pytest

from fastapi_app.pgt import classification_service
from fastapi_app.pgt.evaluation import ClassificationEngine
from fastapi_app.pgt.evaluation.classification import INCOMPLETE_ACTIVITIES, PRIORITY_CLASSIFIABLE
from fastapi_app.pgt.evaluation.local_numeric import LOCAL_MANDATORY_NUMERIC
from fastapi_app.pgt.evaluation.packages import (
    PACKAGE_VERSION,
    SUPPORTED_ACTIVITY_CODES,
    load_activity_package,
    load_package_manifest,
    load_shared_framework,
    question_requirements,
)
from fastapi_app.pgt.models import PgtAssessment, PgtAssessmentActivity, PgtRevision
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from tests.test_phase_a_tenant_isolation import USER_A
from tests.test_uop_drafts import UopMemorySession

ORG_A = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
COUNTERPARTY = UUID("11111111-1111-1111-1111-111111111111")
PREPARER = USER_A
INSTANCE = "pgt-9b-instance"
VERSION = "pgt-methodology-2025.2a"

PHASE_9B = ("B2", "B3", "E8", "W3", "W4")
PHASE_9B_GREEN = ("B2", "B3", "E8", "W4")  # W3 green blocked (incomplete PEPA) under 2a.4
PHASE_9A = ("E10", "E11", "E12", "T2", "T8", "M7", "W2")
PHASE_9C = ("B1", "E5", "T1", "M6", "M8")
CUMULATIVE = ("E1", "E2", "E4", *PHASE_9A, *PHASE_9B, *PHASE_9C)


@pytest.fixture
def taxonomy_on(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("PGT_ISOLATED_ENVIRONMENT", "1")
    monkeypatch.setenv("APP_ENV", "isolated_local")


def _ready(session: UopMemorySession, org_id=ORG_A) -> None:
    session.add(
        OrganizationProfile(
            organization_id=org_id,
            customer_type="financial_institution",
            access_mode="enforced",
            countries=["PK"],
            configuration={},
        )
    )
    session.add(
        OrganizationModuleGrant(
            organization_id=org_id,
            module_code="pgt_taxonomy",
            enabled=True,
            review_note="synthetic",
        )
    )
    session.add(
        Counterparty(
            id=COUNTERPARTY,
            user_id=USER_A,
            name="Synthetic borrower",
            sector="Energy",
            geography="PK",
            counterparty_type="corporate",
            organization_id=org_id,
        )
    )


def _shared_ok() -> dict:
    shared = load_shared_framework()
    out = {
        row["requirement_id"]: {"reviewed_qualitative_met": True}
        for row in shared["generic_dnsh"]["requirements"]
        if row.get("counts_as_question")
    }
    out.update(
        {
            row["requirement_id"]: {"reviewed_qualitative_met": True}
            for row in shared["entity_level_mss"]["requirements"]
            if row.get("counts_as_question")
        }
    )
    return out


def _elig(code: str, ok: bool = True, *, period_end: str = "2025-12-31") -> dict:
    base = {
        "activity_description": "Pilot facility matching printed card" if ok else "",
        "technology_project_type": "Technology within activity scope" if ok else "",
        "financed_purpose": "Capex financing for eligible activity" if ok else "",
        "applicable_scope": "Pakistan Green Taxonomy printed activity card" if ok else "",
        "activity_description_confirmed": ok,
        "technology_matches_card": ok,
        "financed_purpose_in_scope": ok,
        "applicable_scope_confirmed": ok,
        "evidence_document_ids": (["00000000-0000-4000-8000-000000000091"] if ok else []),
        "reviewer_confirmed": ok,
        "assessment_period_end": period_end,
    }
    if ok and code == "E10":
        base["technology_project_type"] = "Battery storage; qualifying parent activity: E1"
        base["financed_purpose"] = "Storage linked to Taxonomy-eligible solar generation"
        base["qualifying_parent_activity_code"] = "E1"
        base["storage_linked_to_taxonomy_eligible_parent"] = True
    return base


def _fill_dnsh_and_red(code: str, inputs: dict) -> None:
    package = load_activity_package(code)
    for row in package["branches"]["specific_dnsh"]["requirements"]:
        if row.get("evaluation_mode") in {
            "non_question",
            "structural_parent_or_fragment",
            "compound_parent",
            "branch_applicability_selector",
            "blocked",
        }:
            continue
        if row.get("absorbed_into"):
            continue
        if row.get("counts_as_question") or row.get("evaluation_mode") in {
            "manual_judgement",
            "provisionally_automatically_evaluable",
        }:
            inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}
    for row in question_requirements(package["branches"]["red"]["requirements"]):
        text = (row.get("text") or "").strip().lower()
        if text in {"n.a.", "n.a", "na"}:
            continue
        if row.get("evaluation_mode") == "blocked":
            continue
        inputs[row["requirement_id"]] = {"boolean_value": False}


def _answer_pathway_groups(package: dict, branch: str, inputs: dict) -> bool:
    """Satisfy one pathway group (members + one nested_any member when present)."""
    meta = package["branches"].get(branch) or {}
    groups = meta.get("pathway_groups") or []
    if not groups:
        return False
    group = groups[0]
    for mid in group.get("members") or []:
        inputs[mid] = {"reviewed_qualitative_met": True}
    nested = list(group.get("nested_any") or [])
    if nested:
        inputs[nested[0]] = {"reviewed_qualitative_met": True}
    return True


def _success_inputs(code: str, *, pathway: str = "green") -> dict:
    package = load_activity_package(code)
    inputs = _shared_ok()
    _fill_dnsh_and_red(code, inputs)

    green_qs = question_requirements(package["branches"]["green"]["requirements"])
    green_meta = package["branches"].get("green") or {}
    logic = green_meta.get("logic") or "all"

    def _is_contribution_candidate(row: dict) -> bool:
        if row.get("evaluation_mode") == "blocked":
            return False
        if row["requirement_id"] in LOCAL_MANDATORY_NUMERIC:
            return False
        obl = (row.get("obligation") or "not_specified").lower()
        return obl in {"mandatory", "not_specified", "conditional"}

    if pathway == "green":
        if green_meta.get("pathway_groups"):
            # Fail flat alternatives then satisfy one pathway group (B2).
            for row in green_qs:
                if row.get("evaluation_mode") == "blocked":
                    continue
                if row["requirement_id"] in LOCAL_MANDATORY_NUMERIC:
                    continue
                inputs[row["requirement_id"]] = {"reviewed_qualitative_met": False}
            _answer_pathway_groups(package, "green", inputs)
        elif logic == "any":
            for row in green_qs:
                if not _is_contribution_candidate(row):
                    continue
                inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}
                break
        else:
            for row in green_qs:
                if row.get("evaluation_mode") == "blocked":
                    continue
                if row["requirement_id"] in LOCAL_MANDATORY_NUMERIC:
                    continue
                inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}
    else:
        for row in green_qs:
            if row.get("evaluation_mode") == "blocked":
                continue
            if row["requirement_id"] in LOCAL_MANDATORY_NUMERIC:
                continue
            inputs[row["requirement_id"]] = {"reviewed_qualitative_met": False}
        amber_meta = package["branches"].get("amber") or {}
        if amber_meta.get("pathway_groups"):
            _answer_pathway_groups(package, "amber", inputs)
        else:
            for row in question_requirements(amber_meta.get("requirements") or []):
                if row.get("evaluation_mode") == "blocked":
                    continue
                inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}

    if code == "E11" and pathway == "green":
        inputs["pgt2025:mitigation:e11:criterion:green:001"] = {
            "measured_value": "2.5",
            "unit": "tCO2e/t hydrogen",
            "measurement_boundary": "verified_lifecycle",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
            "metric": "Hydrogen production lifecycle GHG emissions intensity",
            "activity_code": "E11",
        }
    if code == "E4" and pathway == "green":
        inputs["pgt2025:mitigation:e4:criterion:green:001"] = {
            "measured_value": "90",
            "unit": "gCO2e/kWh",
            "measurement_boundary": "verified_lifecycle",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
            "metric": "Power plant lifecycle emissions intensity",
            "activity_code": "E4",
        }
    if code == "E5" and pathway == "green":
        inputs["pgt2025:mitigation:e5:criterion:green:002"] = {
            "measured_value": "80",
            "unit": "gCO2e/kWh",
            "measurement_boundary": "verified_lifecycle",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
            "metric": "Bioenergy lifecycle GHG emissions intensity",
            "activity_code": "E5",
        }
    if code == "B3" and pathway == "green":
        # Prefer non-numeric listed measure for general green success.
        # Conditioned measures require technical-study evidence (PGT.10A.1).
        rid = "pgt2025:mitigation:b3:criterion:green:014"
        inputs[rid] = {
            "reviewed_qualitative_met": True,
            "technical_study_demonstrating_impact": True,
        }
        # Always-eligible alternative without conditioned-measure gate.
        inputs["pgt2025:mitigation:b3:criterion:green:019"] = {
            "reviewed_qualitative_met": True
        }

    return inputs


def _seed(session, *, activity_code: str, responses=None, eligibility=None):
    assessment = PgtAssessment(
        organization_id=ORG_A,
        counterparty_id=COUNTERPARTY,
        financing_instance_id=INSTANCE,
        reporting_year=2025,
        period_start=date(2025, 1, 1),
        period_end=date(2025, 12, 31),
        methodology_version=VERSION,
        currency="PKR",
        amount_basis="outstanding_financing",
        status="draft",
        lock_version=1,
        created_by=PREPARER,
    )
    session.add(assessment)
    session.flush()
    activity = PgtAssessmentActivity(
        organization_id=ORG_A,
        assessment_id=assessment.id,
        activity_code=activity_code,
        entry_route="listed_card",
        line_role="whole_facility",
    )
    session.add(activity)
    session.flush()
    response_rows = []
    for rid, payload in (responses or {}).items():
        response_rows.append(
            {
                "assessment_activity_id": str(activity.id),
                "requirement_id": rid,
                "answer_type": "numeric"
                if "measured_value" in payload
                else ("boolean" if "boolean_value" in payload else "qualitative"),
                "state": "compliant",
                "boolean_value": payload.get("boolean_value"),
                "selection_value": "yes" if payload.get("reviewed_qualitative_met") is True else None,
                "numeric_value": payload.get("measured_value"),
                "unit": payload.get("unit"),
            }
        )
    for row in response_rows:
        if row.get("selection_value") == "yes" and row.get("boolean_value") is None:
            row["boolean_value"] = True
    snapshot = {
        "id": str(assessment.id),
        "counterparty_id": str(COUNTERPARTY),
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
        "methodology_version": VERSION,
        "financing_context": {"snapshot_id": str(uuid4())},
        "eligibility_context": eligibility or _elig(activity_code, True),
        "activities": [
            {
                "id": str(activity.id),
                "activity_code": activity_code,
                "entry_route": "listed_card",
                "eligibility_context": eligibility or _elig(activity_code, True),
            }
        ],
        "responses": response_rows,
    }
    revision = PgtRevision(
        organization_id=ORG_A,
        assessment_id=assessment.id,
        revision_no=1,
        snapshot=snapshot,
        created_by=PREPARER,
    )
    session.add(revision)
    session.flush()
    return assessment, activity, revision


def test_runtime_package_9b_manifest():
    """9B codes remain classifiable under the current package (2a.4 supersedes 2a.3)."""
    manifest = load_package_manifest()
    assert manifest["package_version"] == PACKAGE_VERSION
    assert (
        PACKAGE_VERSION.endswith("2025.2a.5")
        or PACKAGE_VERSION.endswith("2025.2a.4")
        or PACKAGE_VERSION.endswith("2025.2a.3")
    )
    assert str(manifest.get("supersedes") or "").startswith("pgt-evaluation-package-2025.2a.")
    for code in PHASE_9B:
        assert code in SUPPORTED_ACTIVITY_CODES
        assert code in PRIORITY_CLASSIFIABLE
        pkg = load_activity_package(code)
        assert pkg["classification_enabled"] is False
    assert "M2" in INCOMPLETE_ACTIVITIES and "W5" in INCOMPLETE_ACTIVITIES


@pytest.mark.parametrize("code", list(PHASE_9B_GREEN))
def test_phase_9b_green_success(taxonomy_on, monkeypatch, code):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    engine_inputs = _success_inputs(code)
    assessment, activity, revision = _seed(
        session, activity_code=code, responses=engine_inputs, eligibility=_elig(code)
    )

    monkeypatch.setattr(
        classification_service,
        "derive_requirement_inputs_from_snapshot",
        lambda *a, **k: dict(engine_inputs),
    )
    result = classification_service.evaluate_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    assert result["proposed_outcome"] == "green_aligned", (code, result.get("proposed_outcome"), result.get("reasons"))
    assert result["reportable"] is False and result["local_pilot"] is True


def test_w3_green_blocked_under_2a4():
    prop = ClassificationEngine().classify(
        "W3",
        requirement_inputs=_success_inputs("W3", pathway="green"),
        eligibility_context=_elig("W3"),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    assert prop.proposed_outcome in {"methodology_blocked", "undetermined"}


@pytest.mark.parametrize("code", ["W3", "E8"])
def test_phase_9b_amber_success(code):
    prop = ClassificationEngine().classify(
        code,
        requirement_inputs=_success_inputs(code, pathway="amber"),
        eligibility_context=_elig(code),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    assert prop.proposed_outcome == "amber_aligned"


def test_w4_amber_blocked_under_2a4():
    prop = ClassificationEngine().classify(
        "W4",
        requirement_inputs=_success_inputs("W4", pathway="amber"),
        eligibility_context=_elig("W4"),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    assert prop.proposed_outcome in {"methodology_blocked", "undetermined"}


def test_e11_threshold_boundary_and_bypass():
    rid = "pgt2025:mitigation:e11:criterion:green:001"
    base_meas = {
        "unit": "tCO2e/t hydrogen",
        "measurement_boundary": "verified_lifecycle",
        "context_confirmed": True,
        "reporting_period_matched": True,
        "uses_pcaf_attributed_emissions": False,
        "metric": "Hydrogen production lifecycle GHG emissions intensity",
        "activity_code": "E11",
    }
    engine = ClassificationEngine()

    def run(extra):
        inputs = _success_inputs("E11")
        inputs[rid] = {**base_meas, **extra}
        return engine.classify(
            "E11",
            requirement_inputs=inputs,
            eligibility_context=_elig("E11"),
            preparer_id="p",
            assessment_revision_id="r",
        )

    assert run({"measured_value": "3"}).proposed_outcome == "green_aligned"  # boundary
    assert run({"measured_value": "3.01"}).proposed_outcome in {"undetermined", "not_aligned"}
    # Qualitative alone cannot bypass.
    inputs = _success_inputs("E11")
    inputs[rid] = {"reviewed_qualitative_met": True}
    bypass = engine.classify(
        "E11",
        requirement_inputs=inputs,
        eligibility_context=_elig("E11"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert bypass.proposed_outcome == "undetermined"
    assert bypass.dimensions["green_substantial_contribution"] == "contribution_undetermined"


def test_e10_requires_parent_linkage():
    inputs = _success_inputs("E10")
    missing = ClassificationEngine().classify(
        "E10",
        requirement_inputs=inputs,
        eligibility_context=_elig("E1"),  # no E10 parent fields
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert missing.proposed_outcome in {"undetermined", "not_eligible"}
    assert missing.dimensions["activity_eligibility"] != "eligibility_met" or missing.proposed_outcome != "green_aligned"


def test_t8_amber_expires_after_2030():
    inputs = _success_inputs("T8", pathway="amber")
    expired = ClassificationEngine().classify(
        "T8",
        requirement_inputs=inputs,
        eligibility_context=_elig("T8", period_end="2031-01-01"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert expired.dimensions["amber_substantial_contribution"] == "contribution_not_demonstrated"
    assert expired.proposed_outcome != "amber_aligned"


def test_e12_conditional_energy_label_na():
    inputs = _success_inputs("E12")
    rid = "pgt2025:mitigation:e12:criterion:specific_dnsh:002"
    inputs[rid] = {
        "not_applicable_with_justification": True,
        "justification": "Pumps out of scope for this waste-heat exchanger package",
    }
    prop = ClassificationEngine().classify(
        "E12",
        requirement_inputs=inputs,
        eligibility_context=_elig("E12"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert prop.proposed_outcome == "green_aligned"
    assert prop.dimensions["environmental_safeguards"]["specific_dnsh"] == "safeguards_satisfied"


def test_m7_alternative_pathways_any_logic():
    pkg = load_activity_package("M7")
    assert (pkg["branches"]["green"] or {}).get("logic") == "any"
    inputs = _shared_ok()
    _fill_dnsh_and_red("M7", inputs)
    # Only one non-blocked green pathway answered (avoid M9-linked blocked green:006).
    green_qs = question_requirements(pkg["branches"]["green"]["requirements"])
    chosen = next(r for r in green_qs if r.get("evaluation_mode") != "blocked")
    inputs[chosen["requirement_id"]] = {"reviewed_qualitative_met": True}
    prop = ClassificationEngine().classify(
        "M7",
        requirement_inputs=inputs,
        eligibility_context=_elig("M7"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert prop.proposed_outcome == "green_aligned"


def test_w2_green_amber_exclusion():
    green = ClassificationEngine().classify(
        "W2",
        requirement_inputs=_success_inputs("W2"),
        eligibility_context=_elig("W2"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert green.proposed_outcome == "green_aligned"
    amber = ClassificationEngine().classify(
        "W2",
        requirement_inputs=_success_inputs("W2", pathway="amber"),
        eligibility_context=_elig("W2"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert amber.proposed_outcome == "amber_aligned"
    # Trigger exclusion
    inputs = _success_inputs("W2")
    for row in question_requirements(load_activity_package("W2")["branches"]["red"]["requirements"]):
        inputs[row["requirement_id"]] = {"boolean_value": True}
        break
    excluded = ClassificationEngine().classify(
        "W2",
        requirement_inputs=inputs,
        eligibility_context=_elig("W2"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert excluded.proposed_outcome == "not_aligned"


def test_cumulative_priority_includes_9b_and_current_total():
    for code in CUMULATIVE:
        assert code in PRIORITY_CLASSIFIABLE
    # 2a.4 expands to 20; tolerate 15 if an older package were still mounted.
    assert len(PRIORITY_CLASSIFIABLE) in {15, 20}
    for code in PHASE_9B:
        assert code in PRIORITY_CLASSIFIABLE
