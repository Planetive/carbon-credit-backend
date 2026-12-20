"""PGT.5C local-pilot classification integration tests (in-memory + engine)."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.pgt import classification_service
from fastapi_app.pgt.classification_models import PgtClassificationProposal
from fastapi_app.pgt.evaluation import ClassificationEngine
from fastapi_app.pgt.evaluation.packages import load_shared_framework, shared_question_requirement_ids
from fastapi_app.pgt.models import (
    PgtAssessment,
    PgtAssessmentActivity,
    PgtRevision,
)
from fastapi_app.pgt.router import router as pgt_router
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_uop_drafts import UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
COUNTERPARTY = uuid.UUID("11111111-1111-1111-1111-111111111111")
PREPARER = USER_A
APPROVER = uuid.UUID("99999999-9999-4999-8999-999999999999")
INSTANCE = "fin-pgt-5c-001"
VERSION = "pgt-methodology-2025.2a"


def _ctx(org_id, role="admin", user_id=USER_A):
    return OrgContext(user=_user(user_id), organization_id=org_id, role=role)


def _client(session, org_id, user_id=USER_A, role="admin"):
    app = FastAPI()
    app.include_router(pgt_router, prefix="/api/v1")

    def _override(org_id=org_id, user_id=user_id, role=role):
        return _ctx(org_id, role=role, user_id=user_id)

    app.dependency_overrides[require_org_context] = _override
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _ready(session, org_id=ORG_A):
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
    session.add(
        FinancedEmission(
            organization_id=org_id,
            user_id=USER_A,
            counterparty_id=COUNTERPARTY,
            formula_id="listed_equity",
            inputs={"financing_instance_id": INSTANCE},
            results={},
        )
    )


def _elig(ok: bool = True, *, substantive: bool | None = None) -> dict:
    """Eligibility fixture aligned with derive_eligibility_context substantive rules.

    Boolean confirmations alone are insufficient: narrative fields, evidence IDs,
    and reviewer_confirmed must be present before True flags are accepted.
    """
    use_substantive = ok if substantive is None else substantive
    return {
        "activity_description": "Grid-connected solar PV generation" if use_substantive else "",
        "technology_project_type": "Utility-scale solar photovoltaic" if use_substantive else "",
        "financed_purpose": "Construction and operation of solar PV plant" if use_substantive else "",
        "applicable_scope": "Pakistan Green Taxonomy mitigation E1 electricity generation" if use_substantive else "",
        "activity_description_confirmed": ok,
        "technology_matches_card": ok,
        "financed_purpose_in_scope": ok,
        "applicable_scope_confirmed": ok,
        "evidence_document_ids": (
            ["00000000-0000-4000-8000-000000000099"] if use_substantive else []
        ),
        "reviewer_confirmed": bool(use_substantive),
    }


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


def _e1_success_inputs() -> dict:
    from fastapi_app.pgt.evaluation.packages import load_activity_package, question_requirements

    inputs = _shared_ok()
    package = load_activity_package("E1")
    for row in question_requirements(package["branches"]["specific_dnsh"]["requirements"]):
        inputs[row["requirement_id"]] = {"reviewed_qualitative_met": True}
    inputs["pgt2025:mitigation:e1:criterion:green:001"] = {"reviewed_qualitative_met": True}
    inputs["pgt2025:mitigation:e1:criterion:red:001"] = {"boolean_value": False}
    return inputs


def _seed_assessment(session, *, activity_code="E1", responses=None, eligibility=None):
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
    # Map qualitative into snapshot-friendly form for derive_requirement_inputs.
    for row in response_rows:
        if row.get("selection_value") == "yes":
            row["state"] = "compliant"
            row["boolean_value"] = True
    snapshot = {
        "id": str(assessment.id),
        "counterparty_id": str(COUNTERPARTY),
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
        "methodology_version": VERSION,
        "financing_context": {"snapshot_id": str(uuid.uuid4())},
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
        "mss": {"file_id": None, "responses": []},
        "evidence": [],
        "documents": [],
    }
    # Put MSS answers into mss.responses for shared MSS IDs.
    mss_responses = []
    activity_responses = []
    for row in response_rows:
        rid = row["requirement_id"]
        mapped = {
            "requirement_id": rid,
            "answer_type": row["answer_type"],
            "state": "compliant",
            "boolean_value": True if row.get("boolean_value") is True or row.get("selection_value") == "yes" else row.get("boolean_value"),
            "selection_value": row.get("selection_value"),
            "numeric_value": row.get("numeric_value"),
            "unit": row.get("unit"),
            "assessment_activity_id": str(activity.id),
        }
        if rid.startswith("pgt2025:mss:") or ":mss:" in rid:
            mss_responses.append({k: v for k, v in mapped.items() if k != "assessment_activity_id"})
        else:
            activity_responses.append(mapped)
    snapshot["responses"] = activity_responses
    snapshot["mss"]["responses"] = mss_responses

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


@pytest.fixture
def taxonomy_on(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")


def test_flag_off_evaluate_rejected(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "0")
    session = UopMemorySession()
    _ready(session)
    assessment, activity, revision = _seed_assessment(session, responses=_e1_success_inputs())
    client = _client(session, ORG_A)
    response = client.post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment.id}/revisions/{revision.id}"
        f"/activities/{activity.id}/classification/evaluate",
        json={},
    )
    assert response.status_code == 404


def test_catalogue_exposes_classification_local_pilot_flag(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "0")
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    body = client.get("/api/v1/pgt-taxonomy/catalogue").json()
    assert body["classification_enabled"] is False
    assert body["classification_local_pilot_enabled"] is False
    assert body["reference"]["assessment_coverage_count"] == len(body["reference"]["assessment_coverage_codes"])
    assert body["reference"]["assessment_coverage_count"] == 22
    assert len(body["reference"]["classifiable_local_pilot"]) == 20
    assert body["reference"]["retained_incomplete"] == ["M2", "W5"]
    assert body["reference"]["pathway_counts"]["listed"] == 146
    assert body["reference"]["pathway_counts"]["climate_change_mitigation"] == 55
    assert body["reference"]["pathway_counts"]["climate_change_adaptation"] == 77
    assert body["reference"]["pathway_counts"]["land_use_multiple_objectives"] == 7
    assert body["reference"]["pathway_counts"]["tourism"] == 7
    assert body["reference"]["official"] is False
    assert body["reference"]["reportable"] is False
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    body = client.get("/api/v1/pgt-taxonomy/catalogue").json()
    assert body["classification_local_pilot_enabled"] is True
    assert body["classification_enabled"] is False


def test_catalogue_activity_reference_does_not_assign_alignment(taxonomy_on):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    listed = client.get("/api/v1/pgt-taxonomy/catalogue/activities/M1")
    assert listed.status_code == 200
    body = listed.json()
    assert body["alignment"] is None
    assert body["coverage"]["listed_in_official_catalogue"] is True
    assert body["coverage"]["not_yet_supported_for_classification"] is True
    assert body["technical_screening"]["green"]
    covered = client.get("/api/v1/pgt-taxonomy/catalogue/activities/E1").json()
    assert covered["coverage"]["supported_by_assessment_engine"] is True
    assert covered["coverage"]["supported_for_local_pilot_classification"] is True
    restricted = client.get("/api/v1/pgt-taxonomy/catalogue/activities/W3").json()
    assert "green" in restricted["coverage"]["restricted_pathways"]
    incomplete = client.get("/api/v1/pgt-taxonomy/catalogue/activities/M2").json()
    assert incomplete["coverage"]["incomplete_methodology"] is True
    assert incomplete["coverage"]["supported_for_local_pilot_classification"] is False
    missing = client.get("/api/v1/pgt-taxonomy/catalogue/activities/ZZZ")
    assert missing.status_code == 404


def test_evaluate_e1_success_path(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    # Build inputs already in engine form; seed snapshot with mapped answers.
    engine_inputs = _e1_success_inputs()
    assessment, activity, revision = _seed_assessment(
        session,
        activity_code="E1",
        responses=engine_inputs,
        eligibility=_elig(True),
    )

    # Prefer service-level evaluate with engine path by patching derive to use engine inputs
    # when snapshot mapping of qualitative is imperfect in memory fixtures.
    original = classification_service.derive_requirement_inputs_from_snapshot

    def _patched(*args, **kwargs):
        mapped = original(*args, **kwargs)
        # Ensure green + safeguards present for success path.
        mapped.update(engine_inputs)
        return mapped

    monkeypatch.setattr(classification_service, "derive_requirement_inputs_from_snapshot", _patched)

    result = classification_service.evaluate_revision(
        session,
        ORG_A,
        PREPARER,
        assessment.id,
        revision.id,
        activity.id,
    )
    assert result["reportable"] is False
    assert result["official"] is False
    assert result["local_pilot"] is True
    assert result["label"] == "Local Pilot — Not Reportable"
    assert result["proposed_outcome"] == "green_aligned"
    assert result["status"] == "draft_proposal"
    assert result["package_version"]
    stored = session.query(PgtClassificationProposal).first()
    assert stored is not None
    assert stored.reportable is False
    assert stored.official is False


def test_evaluate_e1_rejects_boolean_only_eligibility_without_substantive_review(taxonomy_on, monkeypatch):
    """Negative: True confirmation flags without narrative/evidence/reviewer stay not_eligible."""
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    engine_inputs = _e1_success_inputs()
    # Booleans True but missing texts/evidence/reviewer_confirmed → derive forces False.
    weak = _elig(True, substantive=False)
    weak["activity_description_confirmed"] = True
    weak["technology_matches_card"] = True
    weak["financed_purpose_in_scope"] = True
    weak["applicable_scope_confirmed"] = True
    assessment, activity, revision = _seed_assessment(
        session, activity_code="E1", responses=engine_inputs, eligibility=weak
    )

    def _patched(*args, **kwargs):
        return dict(engine_inputs)

    monkeypatch.setattr(classification_service, "derive_requirement_inputs_from_snapshot", _patched)
    result = classification_service.evaluate_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    assert result["proposed_outcome"] == "not_eligible"
    assert result["reportable"] is False


def test_derive_eligibility_context_requires_substantive_fields():
    activity = {"id": "act-1", "eligibility_context": _elig(True)}
    ctx = classification_service.derive_eligibility_context({"activities": [activity]}, activity)
    assert ctx["activity_description_confirmed"] is True
    assert ctx["technology_matches_card"] is True

    weak_activity = {"id": "act-2", "eligibility_context": _elig(True, substantive=False)}
    weak_activity["eligibility_context"]["activity_description_confirmed"] = True
    weak = classification_service.derive_eligibility_context({"activities": [weak_activity]}, weak_activity)
    assert weak.get("activity_description_confirmed") is False


def test_w5_m2_cannot_positive_classify(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    for code in ("W5", "M2"):
        proposal = ClassificationEngine().classify(
            code,
            requirement_inputs=_shared_ok(),
            eligibility_context=_elig(True),
            preparer_id=str(PREPARER),
            assessment_revision_id="rev",
        )
        assert proposal.proposed_outcome not in {"green_aligned", "amber_aligned"}


def test_self_approval_rejected(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    engine_inputs = _e1_success_inputs()
    assessment, activity, revision = _seed_assessment(session, responses=engine_inputs)

    def _patched(*args, **kwargs):
        return dict(engine_inputs)

    monkeypatch.setattr(classification_service, "derive_requirement_inputs_from_snapshot", _patched)
    proposal = classification_service.evaluate_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    classification_service.submit_for_review(
        session, ORG_A, PREPARER, assessment.id, uuid.UUID(proposal["id"])
    )
    with pytest.raises(HTTPException) as exc:
        classification_service.decide_proposal(
            session,
            ORG_A,
            PREPARER,
            assessment.id,
            uuid.UUID(proposal["id"]),
            {
                "decision": "approved_local_pilot",
                "decision_rationale": "Looks good",
                "evidence_references": [{"ref": "doc-1"}],
            },
        )
    assert exc.value.status_code == 409


def test_stale_revision_rejected(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    assessment, activity, revision = _seed_assessment(session, responses=_e1_success_inputs())
    newer = PgtRevision(
        organization_id=ORG_A,
        assessment_id=assessment.id,
        revision_no=2,
        snapshot=revision.snapshot,
        created_by=PREPARER,
    )
    session.add(newer)
    session.flush()
    with pytest.raises(HTTPException) as exc:
        classification_service.evaluate_revision(
            session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
        )
    assert exc.value.status_code == 409
    assert "stale" in exc.value.detail.lower()


def test_outstanding_dnsh_mss_on_incomplete_inputs(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    proposal = ClassificationEngine().classify(
        "E1",
        requirement_inputs={},
        eligibility_context=_elig(True),
        preparer_id=str(PREPARER),
        assessment_revision_id="rev",
    )
    outstanding = set(proposal.assessment["outstanding_requirements"])
    shared = shared_question_requirement_ids()
    assert any(rid in outstanding for rid in shared["generic_dnsh"])
    assert any(rid in outstanding for rid in shared["mss"])
    assert proposal.proposed_outcome == "undetermined"
    assert proposal.assessment["evidence_limitations"]


def test_decide_approve_local_pilot_never_reportable(taxonomy_on, monkeypatch):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    session = UopMemorySession()
    _ready(session)
    engine_inputs = _e1_success_inputs()
    assessment, activity, revision = _seed_assessment(session, responses=engine_inputs)
    monkeypatch.setattr(
        classification_service,
        "derive_requirement_inputs_from_snapshot",
        lambda *a, **k: dict(engine_inputs),
    )
    proposal = classification_service.evaluate_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    classification_service.submit_for_review(
        session, ORG_A, PREPARER, assessment.id, uuid.UUID(proposal["id"])
    )
    decided = classification_service.decide_proposal(
        session,
        ORG_A,
        APPROVER,
        assessment.id,
        uuid.UUID(proposal["id"]),
        {
            "decision": "approved_local_pilot",
            "decision_rationale": "Local pilot review complete",
            "evidence_references": [{"ref": "evidence-1"}],
            "proposed_outcome": "green_aligned",  # ignored if different; still not reportable
            "reviewed": True,
        },
    )
    assert decided["status"] == "approved_local_pilot"
    assert decided["reportable"] is False
    assert decided["official"] is False
    assert decided["approval"]["reportable"] is False
    assert decided["approval"]["official"] is False


def test_migration_0039_declares_local_pilot_invariants():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    forward = (root / "db/migrations/0039_pgt_classification_local_pilot.sql").read_text(encoding="utf-8")
    rollback = (root / "db/migrations/0039_pgt_classification_local_pilot_rollback.sql").read_text(
        encoding="utf-8"
    )
    assert "reportable = false" in forward
    assert "official = false" in forward
    assert "FORCE ROW LEVEL SECURITY" in forward
    assert "pgt_classification_proposal" in forward
    assert "pgt_classification_approval" in forward
    assert "prepared_by <> approved_by" in forward
    assert "DROP TABLE IF EXISTS public.pgt_classification_approval" in rollback
