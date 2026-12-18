"""PGT.9C — five new activities + methodology corrections under package 2025.2a.4."""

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
INSTANCE = "pgt-9c-instance"
VERSION = "pgt-methodology-2025.2a"

PHASE_9C = ("B1", "E5", "T1", "M6", "M8")
PHASE_9B = ("B2", "B3", "E8", "W3", "W4")
PHASE_9A = ("E10", "E11", "E12", "T2", "T8", "M7", "W2")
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
    return {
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


def _inject_local_numeric(code: str, inputs: dict, *, measured_value: str) -> None:
    if code == "E5":
        inputs["pgt2025:mitigation:e5:criterion:green:002"] = {
            "measured_value": measured_value,
            "unit": "gCO2e/kWh",
            "measurement_boundary": "verified_lifecycle",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
            "metric": "Bioenergy lifecycle GHG emissions intensity",
            "activity_code": "E5",
        }
    elif code == "B3":
        inputs["pgt2025:mitigation:b3:criterion:green:016"] = {
            "measured_value": measured_value,
            "unit": "GWP",
            "measurement_boundary": "heat_pump_refrigerant",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
            "metric": "Electric heat pump refrigerant GWP",
            "activity_code": "B3",
            "technical_study_demonstrating_impact": True,
            "applicable_energy_efficiency_requirements_met": True,
        }
    elif code == "E11":
        inputs["pgt2025:mitigation:e11:criterion:green:001"] = {
            "measured_value": measured_value,
            "unit": "tCO2e/t hydrogen",
            "measurement_boundary": "verified_lifecycle",
            "context_confirmed": True,
            "reporting_period_matched": True,
            "uses_pcaf_attributed_emissions": False,
            "metric": "Hydrogen production lifecycle GHG emissions intensity",
            "activity_code": "E11",
        }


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
        # PGT.10A.1 — never treat headings / examples / sector labels as OR success anchors.
        text = (row.get("text") or "").strip()
        if text.startswith("Examples of"):
            return False
        if text in {
            "Energy",
            "Mobility",
            "Waste",
            "Water",
            "ICT",
            "Landscape",
            "Land public transport",
            "Water transport",
            "Applicable certifications",
        }:
            return False
        if text.startswith("Option ") and ":" in text and "must" not in text.lower():
            return False
        obl = (row.get("obligation") or "not_specified").lower()
        # Illustrative / recommended alone cannot demonstrate contribution under engine rules.
        return obl in {"mandatory", "not_specified", "conditional"}

    if pathway == "green":
        if green_meta.get("pathway_groups"):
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

    if code == "E5" and pathway == "green":
        _inject_local_numeric("E5", inputs, measured_value="80")
    if code == "B2" and pathway == "green" and not green_meta.get("pathway_groups"):
        # Fallback single pathway if groups absent.
        rid = "pgt2025:mitigation:b2:criterion:green:003"
        inputs[rid] = {"reviewed_qualitative_met": True}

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


def test_runtime_package_9c_manifest():
    manifest = load_package_manifest()
    assert manifest["package_version"] == PACKAGE_VERSION
    assert PACKAGE_VERSION.endswith("2025.2a.5") or PACKAGE_VERSION.endswith("2025.2a.4")
    assert manifest["supersedes"] in {
        "pgt-evaluation-package-2025.2a.3",
        "pgt-evaluation-package-2025.2a.4",
    }
    assert len(PRIORITY_CLASSIFIABLE) == 20
    for code in CUMULATIVE:
        assert code in PRIORITY_CLASSIFIABLE
        assert code in SUPPORTED_ACTIVITY_CODES
    assert "M2" in INCOMPLETE_ACTIVITIES and "W5" in INCOMPLETE_ACTIVITIES


@pytest.mark.parametrize("code", list(PHASE_9C) + ["B2"])
def test_phase_9c_green_success(taxonomy_on, monkeypatch, code):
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


def test_w3_amber_success_and_green_blocked():
    amber = ClassificationEngine().classify(
        "W3",
        requirement_inputs=_success_inputs("W3", pathway="amber"),
        eligibility_context=_elig("W3"),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    assert amber.proposed_outcome == "amber_aligned"

    green = ClassificationEngine().classify(
        "W3",
        requirement_inputs=_success_inputs("W3", pathway="green"),
        eligibility_context=_elig("W3"),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    assert green.proposed_outcome in {"methodology_blocked", "undetermined"}


def test_w4_green_success_and_amber_blocked():
    green = ClassificationEngine().classify(
        "W4",
        requirement_inputs=_success_inputs("W4", pathway="green"),
        eligibility_context=_elig("W4"),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    assert green.proposed_outcome == "green_aligned"

    amber = ClassificationEngine().classify(
        "W4",
        requirement_inputs=_success_inputs("W4", pathway="amber"),
        eligibility_context=_elig("W4"),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    assert amber.proposed_outcome in {"methodology_blocked", "undetermined"}


def test_e8_green_via_non_1b_alternative():
    pkg = load_activity_package("E8")
    blocked = [
        r["requirement_id"]
        for r in pkg["branches"]["green"]["requirements"]
        if r.get("evaluation_mode") == "blocked"
    ]
    assert "pgt2025:mitigation:e8:criterion:green:007" in blocked

    inputs = _shared_ok()
    _fill_dnsh_and_red("E8", inputs)
    for row in question_requirements(pkg["branches"]["green"]["requirements"]):
        if row.get("evaluation_mode") == "blocked":
            continue
        inputs[row["requirement_id"]] = {"reviewed_qualitative_met": False}
    # Option 1(a) 67% capacity path (non-1b) — mandatory numeric, not qualitative.
    inputs["pgt2025:mitigation:e8:criterion:green:005"] = {
        "measured_value": "70",
        "unit": "percent",
        "measurement_boundary": "grid_connected_capacity_5yr_average",
        "context_confirmed": True,
        "reporting_period_matched": True,
        "uses_pcaf_attributed_emissions": False,
        "metric": "Connected generation capacity share below 100 gCO2e/kWh",
        "activity_code": "E8",
    }
    # Also allow a non-numeric modernisation alternative if capacity contract rejects.
    inputs["pgt2025:mitigation:e8:criterion:green:009"] = {"reviewed_qualitative_met": True}
    prop = ClassificationEngine().classify(
        "E8",
        requirement_inputs=inputs,
        eligibility_context=_elig("E8"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert prop.proposed_outcome == "green_aligned"
    assert "unused_blocked_green_alternatives_ignored_under_or_logic" in (
        prop.proposal_meta.get("reasons") or []
    )


def test_m7_via_non_m9_alternative():
    pkg = load_activity_package("M7")
    blocked = [
        r["requirement_id"]
        for r in pkg["branches"]["green"]["requirements"]
        if r.get("evaluation_mode") == "blocked"
    ]
    assert "pgt2025:mitigation:m7:criterion:green:006" in blocked

    inputs = _shared_ok()
    _fill_dnsh_and_red("M7", inputs)
    for row in question_requirements(pkg["branches"]["green"]["requirements"]):
        if row.get("evaluation_mode") == "blocked":
            continue
        inputs[row["requirement_id"]] = {"reviewed_qualitative_met": False}
    inputs["pgt2025:mitigation:m7:criterion:green:003"] = {"reviewed_qualitative_met": True}
    prop = ClassificationEngine().classify(
        "M7",
        requirement_inputs=inputs,
        eligibility_context=_elig("M7"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert prop.proposed_outcome == "green_aligned"


def test_e5_numeric_threshold_fail_and_qualitative_bypass():
    rid = "pgt2025:mitigation:e5:criterion:green:002"
    engine = ClassificationEngine()

    over = _success_inputs("E5")
    _inject_local_numeric("E5", over, measured_value="100")  # not < 100
    fail = engine.classify(
        "E5",
        requirement_inputs=over,
        eligibility_context=_elig("E5"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert fail.proposed_outcome in {"undetermined", "not_aligned"}
    assert fail.dimensions["green_substantial_contribution"] in {
        "contribution_undetermined",
        "contribution_not_demonstrated",
    }

    bypass = _success_inputs("E5")
    bypass[rid] = {"reviewed_qualitative_met": True}
    blocked = engine.classify(
        "E5",
        requirement_inputs=bypass,
        eligibility_context=_elig("E5"),
        preparer_id="p",
        assessment_revision_id="r",
    )
    assert blocked.proposed_outcome == "undetermined"
    assert blocked.dimensions["green_substantial_contribution"] == "contribution_undetermined"


def test_b3_heat_pump_gwp_boundary():
    rid = "pgt2025:mitigation:b3:criterion:green:016"
    engine = ClassificationEngine()

    def run(value: str):
        inputs = _shared_ok()
        _fill_dnsh_and_red("B3", inputs)
        for row in question_requirements(load_activity_package("B3")["branches"]["green"]["requirements"]):
            if row["requirement_id"] == rid:
                continue
            if row["requirement_id"] in LOCAL_MANDATORY_NUMERIC:
                continue
            inputs[row["requirement_id"]] = {"reviewed_qualitative_met": False}
        _inject_local_numeric("B3", inputs, measured_value=value)
        return engine.classify(
            "B3",
            requirement_inputs=inputs,
            eligibility_context=_elig("B3"),
            preparer_id="p",
            assessment_revision_id="r",
        )

    assert run("675").proposed_outcome == "green_aligned"
    assert run("675.01").proposed_outcome in {"undetermined", "not_aligned"}


def test_m2_w5_still_incomplete():
    assert "M2" in INCOMPLETE_ACTIVITIES and "W5" in INCOMPLETE_ACTIVITIES
    for code in ("M2", "W5"):
        prop = ClassificationEngine().classify(
            code,
            requirement_inputs=_success_inputs(code) if code in SUPPORTED_ACTIVITY_CODES else {},
            eligibility_context=_elig(code),
            preparer_id="p",
            assessment_revision_id="r",
        )
        assert prop.proposed_outcome not in {"green_aligned", "amber_aligned"}
