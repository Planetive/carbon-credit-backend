import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from fastapi_app.pgt import classification_service
from fastapi_app.pgt.classification_models import PgtClassificationProposal, PgtIndicativeClassification
from fastapi_app.pgt.models import PgtRevision
from tests.test_pgt_5c_classification_integration import (
    ORG_A, PREPARER, _client, _e1_success_inputs, _elig, _ready, _seed_assessment,
)
from tests.test_uop_drafts import UopMemorySession
from tests.test_pgt_6_portfolio_analytics import _activity, _assessment, _facility, _ready as _portfolio_ready, _snap


@pytest.fixture
def pgt_enabled(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    monkeypatch.setenv("PGT_INDICATIVE_CLASSIFICATION_ENABLED", "1")


def test_indicative_positive_result_without_documents_stays_out_of_formal_proposals(pgt_enabled):
    session = UopMemorySession()
    _ready(session)
    eligibility = _elig(True)
    eligibility["evidence_document_ids"] = []
    eligibility["reviewer_confirmed"] = False
    assessment, activity, revision = _seed_assessment(
        session, responses=_e1_success_inputs(), eligibility=eligibility
    )

    result = classification_service.evaluate_indicative_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )

    assert result["proposed_outcome"] == "green_aligned"
    assert result["status"] == "evidence_verification_pending"
    assert result["indicative"] is True
    assert result["reportable"] is False and result["official"] is False
    assert session.query(PgtIndicativeClassification).first() is not None
    assert session.query(PgtClassificationProposal).first() is None
    with pytest.raises(HTTPException) as exc:
        classification_service.submit_for_review(
            session, ORG_A, PREPARER, assessment.id, uuid.UUID(result["id"])
        )
    assert exc.value.status_code == 404


def test_indicative_results_are_organization_scoped(pgt_enabled):
    session = UopMemorySession()
    _ready(session)
    assessment, activity, revision = _seed_assessment(session, responses={})
    classification_service.evaluate_indicative_revision(
        session, ORG_A, PREPARER, assessment.id, revision.id, activity.id
    )
    with pytest.raises(HTTPException) as exc:
        classification_service.get_indicative_history(
            session, uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"), assessment.id
        )
    assert exc.value.status_code == 404
    assert _client(session, ORG_A).get(
        f"/api/v1/pgt-taxonomy/assessments/{assessment.id}/classification/indicative"
    ).status_code == 200


def test_indicative_portfolio_uses_latest_revision_and_counts_allocation_once(pgt_enabled, monkeypatch):
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    session = UopMemorySession()
    _portfolio_ready(session)
    facility = _facility(session, instance="indicative-portfolio")
    _snap(session, facility, outstanding="1000.00")
    assessment = _assessment(session, facility)
    activity = _activity(session, assessment, "E1", role="whole_facility")
    old_revision = PgtRevision(
        organization_id=ORG_A, assessment_id=assessment.id, revision_no=1,
        snapshot={}, created_by=PREPARER,
    )
    latest_revision = PgtRevision(
        organization_id=ORG_A, assessment_id=assessment.id, revision_no=2,
        snapshot={}, created_by=PREPARER,
    )
    session.add(old_revision)
    session.add(latest_revision)
    now = datetime.now(timezone.utc)
    rows = [
        PgtIndicativeClassification(
            organization_id=ORG_A, assessment_id=assessment.id,
            assessment_activity_id=activity.id, revision_id=old_revision.id,
            activity_code="E1", proposed_outcome="green_aligned", snapshot={}, prepared_by=PREPARER,
            created_at=now, reportable=False, official=False,
        ),
        PgtIndicativeClassification(
            organization_id=ORG_A, assessment_id=assessment.id,
            assessment_activity_id=activity.id, revision_id=latest_revision.id,
            activity_code="E1", proposed_outcome="amber_aligned", snapshot={}, prepared_by=PREPARER,
            created_at=now, reportable=False, official=False,
        ),
        PgtIndicativeClassification(
            organization_id=ORG_A, assessment_id=assessment.id,
            assessment_activity_id=activity.id, revision_id=latest_revision.id,
            activity_code="E1", proposed_outcome="green_aligned", snapshot={}, prepared_by=PREPARER,
            created_at=now + timedelta(seconds=1), reportable=False, official=False,
        ),
    ]
    for row in rows:
        session.add(row)

    client = _client(session, ORG_A)
    params = {"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"}
    indicative = client.get("/api/v1/pgt-taxonomy/portfolio/overview", params={**params, "classification_view": "indicative"}).json()
    verified = client.get("/api/v1/pgt-taxonomy/portfolio/overview", params={**params, "classification_view": "verified"}).json()
    report = client.get("/api/v1/pgt-taxonomy/portfolio/report", params={**params, "classification_view": "indicative"}).json()

    assert indicative["financing"]["total"] == "1000.00"
    assert indicative["classification_local_pilot"]["indicative_green"] == "1000.00"
    assert indicative["classification_local_pilot"]["indicative_amber"] == "0.00"
    assert indicative["classification_local_pilot"]["assessment_count"] == 1
    assert indicative["reportable"] is False and indicative["official"] is False
    assert verified["classification_local_pilot"]["approved_green"] == "0.00"
    assert report["classification_local_pilot"]["view"] == "verified"
    assert report["reportable"] is False and report["official"] is False


def test_indicative_routes_keep_editor_and_tenant_scope(pgt_enabled):
    session = UopMemorySession()
    _ready(session)
    assessment, activity, revision = _seed_assessment(session, responses={})
    payload = {
        "expected_lock_version": 1,
    }
    denied = _client(session, ORG_A, role="viewer").post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment.id}/revisions/{revision.id}"
        f"/activities/{activity.id}/classification/indicative",
        json=payload,
    )
    assert denied.status_code == 403

    cross_tenant = _client(session, uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")).get(
        f"/api/v1/pgt-taxonomy/assessments/{assessment.id}/classification/indicative"
    )
    assert cross_tenant.status_code == 403
