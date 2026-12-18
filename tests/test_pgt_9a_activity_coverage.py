"""PGT.9A — seven additional local-pilot classifiable activities (not official/reportable)."""

from __future__ import annotations

from datetime import date
from uuid import UUID, uuid4

import pytest

from fastapi_app.pgt import classification_service
from fastapi_app.pgt.evaluation import ClassificationEngine
from fastapi_app.pgt.evaluation.classification import INCOMPLETE_ACTIVITIES, PRIORITY_CLASSIFIABLE
from fastapi_app.pgt.evaluation.packages import (
    PACKAGE_VERSION,
    SUPPORTED_ACTIVITY_CODES,
    load_activity_package,
    load_package_manifest,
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
INSTANCE = "pgt-9a-instance"
VERSION = "pgt-methodology-2025.2a"

PHASE_9A = ("E10", "E11", "E12", "T2", "T8", "M7", "W2")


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
    from fastapi_app.pgt.evaluation.packages import load_shared_framework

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


def _elig(ok: bool = True, *, activity_code: str = "E10") -> dict:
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
        "assessment_period_end": "2025-12-31",
    }
    if ok and activity_code == "E10":
        base["technology_project_type"] = "Battery storage; qualifying parent activity: E1"
        base["financed_purpose"] = "Storage linked to Taxonomy-eligible solar generation"
        base["qualifying_parent_activity_code"] = "E1"
        base["storage_linked_to_taxonomy_eligible_parent"] = True
    return base


def _success_inputs(code: str) -> dict:
    from fastapi_app.pgt.evaluation.local_numeric import LOCAL_MANDATORY_NUMERIC

    package = load_activity_package(code)
    inputs = _shared_ok()
    # Include scored DNSH questions and any remaining manual DNSH rows the scorer still reads.
    for row in package["branches"]["specific_dnsh"]["requirements"]:
        if row.get("evaluation_mode") in {
            "non_question",
            "structural_parent_or_fragment",
            "compound_parent",
            "branch_applicability_selector",
        }:
            continue
        if row.get("absorbed_into"):
            continue
        if row.get("counts_as_question") or row.get("evaluation_mode") in {
            "manual_judgement",
            "provisionally_automatically_evaluable",
        }:
            inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}
    logic = (package["branches"].get("green") or {}).get("logic") or "all"
    green_qs = question_requirements(package["branches"]["green"]["requirements"])
    if logic == "any" and green_qs:
        for row in green_qs:
            if row["requirement_id"] in LOCAL_MANDATORY_NUMERIC:
                continue
            inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}
            break
    else:
        for row in green_qs:
            if row["requirement_id"] in LOCAL_MANDATORY_NUMERIC:
                continue
            inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}
    if code == "E11":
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
    # Red/exclusion: boolean false means the exclusion condition is NOT present.
    for row in question_requirements(package["branches"]["red"]["requirements"]):
        rid = row["requirement_id"]
        text = (row.get("text") or "").strip().lower()
        if text in {"n.a.", "n.a", "na"}:
            continue
        inputs[rid] = {"boolean_value": False}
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
                "answer_type": "boolean" if "boolean_value" in payload else "qualitative",
                "state": "compliant",
                "boolean_value": payload.get("boolean_value"),
                "selection_value": "yes" if payload.get("reviewed_qualitative_met") is True else None,
                "numeric_value": payload.get("measured_value"),
                "unit": payload.get("unit"),
            }
        )
    for row in response_rows:
        if row.get("selection_value") == "yes":
            row["boolean_value"] = True
    snapshot = {
        "id": str(assessment.id),
        "counterparty_id": str(COUNTERPARTY),
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
        "methodology_version": VERSION,
        "financing_context": {"snapshot_id": str(uuid4())},
        "eligibility_context": eligibility or _elig(True),
        "activities": [
            {
                "id": str(activity.id),
                "activity_code": activity_code,
                "entry_route": "listed_card",
                "eligibility_context": eligibility or _elig(True),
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


def test_runtime_package_9a_manifest_and_codes():
    manifest = load_package_manifest()
    assert manifest["package_version"] == PACKAGE_VERSION
    assert PACKAGE_VERSION.startswith("pgt-evaluation-package-2025.2a.")
    for code in PHASE_9A:
        assert code in SUPPORTED_ACTIVITY_CODES
        assert code in PRIORITY_CLASSIFIABLE
        pkg = load_activity_package(code)
        assert pkg["activity_code"] == code
        assert pkg["classification_enabled"] is False
        assert pkg["executable"] is False
        blocked = pkg["readiness"].get("blocked_mandatory_requirement_ids") or []
        if code == "M7":
            # PGT.9C: M9-linked heat-pump pathway blocked (DISC-03); other M7 paths remain classifiable.
            assert blocked == ["pgt2025:mitigation:m7:criterion:green:006"]
        else:
            assert not blocked
    assert "M2" in INCOMPLETE_ACTIVITIES and "W5" in INCOMPLETE_ACTIVITIES
    assert "M2" not in PRIORITY_CLASSIFIABLE and "W5" not in PRIORITY_CLASSIFIABLE


@pytest.mark.parametrize("code", list(PHASE_9A))
def test_phase_9a_green_success_path(taxonomy_on, monkeypatch, code):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    engine_inputs = _success_inputs(code)
    assessment, activity, revision = _seed(
        session, activity_code=code, responses=engine_inputs, eligibility=_elig(True, activity_code=code)
    )

    def _patched(*args, **kwargs):
        return dict(engine_inputs)

    monkeypatch.setattr(classification_service, "derive_requirement_inputs_from_snapshot", _patched)
    result = classification_service.evaluate_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    assert result["reportable"] is False
    assert result["official"] is False
    assert result["local_pilot"] is True
    assert result["proposed_outcome"] == "green_aligned", (code, result.get("proposed_outcome"), result.get("reasons"))
    assert result["package_version"] == PACKAGE_VERSION


@pytest.mark.parametrize("code", list(PHASE_9A))
def test_phase_9a_incomplete_safeguards_undetermined(taxonomy_on, monkeypatch, code):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    engine_inputs = _success_inputs(code)
    # Drop generic DNSH answers → safeguards incomplete.
    from fastapi_app.pgt.evaluation.packages import load_shared_framework, question_requirements as qr

    shared = load_shared_framework()
    for row in qr(shared["generic_dnsh"]["requirements"]):
        engine_inputs.pop(row["requirement_id"], None)
    assessment, activity, revision = _seed(
        session, activity_code=code, responses=engine_inputs, eligibility=_elig(True, activity_code=code)
    )

    def _patched(*args, **kwargs):
        return dict(engine_inputs)

    monkeypatch.setattr(classification_service, "derive_requirement_inputs_from_snapshot", _patched)
    result = classification_service.evaluate_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    assert result["proposed_outcome"] in {"undetermined", "not_aligned"}
    assert result["reportable"] is False


def test_phase_9a_not_eligible_without_substantive_eligibility(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    code = "E10"
    session = UopMemorySession()
    _ready(session)
    engine_inputs = _success_inputs(code)
    assessment, activity, revision = _seed(
        session, activity_code=code, responses=engine_inputs, eligibility=_elig(False, activity_code=code)
    )

    def _patched(*args, **kwargs):
        return dict(engine_inputs)

    monkeypatch.setattr(classification_service, "derive_requirement_inputs_from_snapshot", _patched)
    result = classification_service.evaluate_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    assert result["proposed_outcome"] == "not_eligible"


def test_w5_m2_still_cannot_positive_classify():
    for code in ("W5", "M2"):
        proposal = ClassificationEngine().classify(
            code,
            requirement_inputs=_shared_ok(),
            eligibility_context=_elig(True),
            preparer_id=str(PREPARER),
            assessment_revision_id="rev",
        )
        assert proposal.proposed_outcome not in {"green_aligned", "amber_aligned"}
