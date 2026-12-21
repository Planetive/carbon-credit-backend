"""PGT.6.1 portfolio integrity — reconciliation, stale, conflicts, evidence, decimals."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import HTTPException

from fastapi_app.financing_register.models import FinancingFacility, FinancingPositionSnapshot
from fastapi_app.pgt import classification_service
from fastapi_app.pgt.classification_models import PgtActivityEligibility, PgtClassificationProposal
from fastapi_app.pgt.document_models import PgtDocument
from fastapi_app.pgt.documents import _today as evidence_business_today
from fastapi_app.pgt.models import PgtActivityObjective, PgtAssessment, PgtAssessmentActivity
from tests.test_pgt_6_portfolio_analytics import (
    COUNTERPARTY,
    ORG_A,
    PGT,
    USER_A,
    VERSION,
    _activity,
    _assessment,
    _client,
    _ctx,
    _facility,
    _proposal,
    _ready,
    _snap,
)
from tests.test_uop_drafts import UopMemorySession


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    db = UopMemorySession()
    _ready(db)
    return db, _client(db)


def test_reconciliation_exclusive_roles_balance(env):
    db, client = env
    assessed = _facility(db, instance="rec-assessed")
    unassessed = _facility(db, instance="rec-unassessed")
    _snap(db, assessed, outstanding="1000.00")
    _snap(db, unassessed, outstanding="250.00")
    assessment = _assessment(db, assessed)
    green = _activity(db, assessment, "E1", amount="400.00")
    pending = _activity(db, assessment, "E2", amount="200.00")
    _proposal(db, assessment, green, outcome="green_aligned")
    _proposal(db, assessment, pending, status="submitted_for_review", outcome="green_aligned")

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()
    assert body["financing"]["total"] == "1250.00"
    assert body["financing"]["assessed"] == "1000.00"
    assert body["financing"]["unassessed"] == "250.00"
    assert body["reconciliation"]["balanced"] is True
    roles = body["reconciliation"]["exclusive_facility_roles"]
    exclusive_sum = sum(Decimal(roles[k]) for k in roles)
    assert exclusive_sum == Decimal("1250.00")
    assert body["classification_local_pilot"]["approved_green"] == "400.00"
    assert body["classification_local_pilot"]["pending_review"] == "200.00"
    assert body["classification_local_pilot"]["unallocated"] == "400.00"


def test_allocation_conflict_not_silently_capped(env):
    db, client = env
    facility = _facility(db, instance="conflict")
    _snap(db, facility, outstanding="100.00")
    assessment = _assessment(db, facility)
    a1 = _activity(db, assessment, "E1", amount="80.00")
    a2 = _activity(db, assessment, "E2", amount="80.00")
    _proposal(db, assessment, a1, outcome="green_aligned")
    _proposal(db, assessment, a2, outcome="amber_aligned")

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()
    assert body["classification_local_pilot"]["approved_green"] == "0.00"
    assert body["classification_local_pilot"]["approved_amber"] == "0.00"
    assert body["classification_local_pilot"]["allocation_conflict"] == "100.00"
    assert body["reconciliation"]["allocation_conflicts"]
    assert body["reconciliation"]["balanced"] is True
    roles = body["reconciliation"]["exclusive_facility_roles"]
    assert roles["assessed_bound_conflicted"] == "100.00"


def test_stale_latest_does_not_resurrect_older_approval(env):
    db, client = env
    facility = _facility(db, instance="stale-res")
    _snap(db, facility, outstanding="300.00")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")
    older = _proposal(db, assessment, activity, outcome="green_aligned", status="approved_local_pilot")
    older.created_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
    newer = _proposal(db, assessment, activity, outcome="green_aligned", status="superseded_stale")
    newer.created_at = datetime(2025, 6, 1, tzinfo=timezone.utc)

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()
    assert body["classification_local_pilot"]["approved_green"] == "0.00"
    assert body["classification_local_pilot"]["stale_current"] == "300.00"
    assert body["data_quality"]["stale_not_resurrected_from_older_proposals"] is True


def test_prior_package_approval_requires_reassessment(env):
    """Approvals under an older evaluation package are not treated as current under 2a.4."""
    db, client = env
    facility = _facility(db, instance="pkg-reassess")
    _snap(db, facility, outstanding="275.00")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")
    _proposal(
        db,
        assessment,
        activity,
        outcome="green_aligned",
        package_version="pgt-evaluation-package-2025.2a.3",
    )

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()
    assert body["classification_local_pilot"]["approved_green"] == "0.00"
    assert body["classification_local_pilot"]["package_reassessment_required"] == "275.00"
    assert body["data_quality"]["prior_package_approvals_require_reassessment"] is True
    assert any(
        row.get("reason") == "approval_package_version_differs_from_active_runtime_reassessment_required"
        for row in body.get("outstanding") or []
    )


def test_exclude_synthetic_and_provenance_fixtures(env, monkeypatch):
    db, client = env
    demo = _facility(db, instance="demo-ok")
    walk = _facility(db, instance="walk-syn")
    # Provenance-tagged synthetic fixture (amount magnitude alone must not exclude).
    extreme = _facility(db, instance="extreme", reference="TEST-EXTREME-SMOKE")
    extreme.purpose = "Precision smoke [synthetic-test-fixture]"
    large_legit = _facility(db, instance="large-legit", reference="CORP-FACILITY-LARGE")
    _snap(db, demo, outstanding="100.00")
    _snap(db, walk, outstanding="50.00")
    _snap(db, extreme, outstanding="987654321012345678.91")
    _snap(db, large_legit, outstanding="1500000000000.00")  # > 1e12, legitimate
    a_demo = _assessment(db, demo, idempotency="pgt-61-demo-e1-green-y2025")
    a_walk = _assessment(db, walk, idempotency="pgt-5c1-e1-green-y2025")
    act = _activity(db, a_demo, "E1", role="whole_facility")
    _proposal(db, a_demo, act, outcome="green_aligned")
    walk_act = _activity(db, a_walk, "E1", role="whole_facility")
    _proposal(db, a_walk, walk_act, outcome="green_aligned")

    filtered = client.get(
        f"{PGT}/portfolio/overview",
        params={
            "reporting_year": 2025,
            "currency": "PKR",
            "amount_basis": "outstanding_financing",
            "exclude_synthetic_walkthrough": True,
            "exclude_extreme_amounts": True,
        },
    ).json()
    # demo 100 + walk facility 50 (assessment excluded) + large legitimate 1.5e12;
    # synthetic-tagged extreme fixture excluded by provenance, not by amount size.
    assert filtered["financing"]["total"] == "1500000000150.00"
    assert filtered["financing"]["excluded_synthetic_test_facility_count"] == 1
    assert filtered["filters"]["extreme_exclusion_uses_amount_threshold"] is False
    assert filtered["classification_local_pilot"]["approved_green"] == "100.00"
    assert filtered["assessments"]["count"] == 1

    from fastapi_app.routers.deps import require_org_context

    params = {"reporting_year": 2025, "currency": "PKR", "exclude_synthetic_walkthrough": False}
    assert client.get(f"{PGT}/portfolio/overview", params=params).status_code == 403
    ctx = _ctx(ORG_A)
    ctx.user.email = "analyst@planetive.org"
    client.app.dependency_overrides[require_org_context] = lambda: ctx
    from fastapi_app.portfolio_models import Organization
    db.add(Organization(id=ORG_A, name="Demo bank", is_active=True))
    for path in ("report", "report/export"):
        assert client.get(f"{PGT}/portfolio/{path}", params=params).status_code == 422

    inclusive = client.get(
        f"{PGT}/portfolio/overview",
        params={
            "reporting_year": 2025,
            "currency": "PKR",
            "amount_basis": "outstanding_financing",
            "exclude_synthetic_walkthrough": False,
            "exclude_extreme_amounts": False,
        },
    ).json()
    assert inclusive["financing"]["total"] == "987655821012345828.91"
    assert inclusive["assessments"]["count"] == 2
    assert inclusive["classification_local_pilot"]["approved_green"] == "150.00"


def _overview(client):
    return client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()


def _evidence_document(
    db,
    *,
    doc_id,
    expiry_date,
    review_status="accepted",
    scan_status="clean",
    issue_date=date(2024, 1, 1),
):
    db.add(
        PgtDocument(
            id=doc_id,
            organization_id=ORG_A,
            counterparty_id=COUNTERPARTY,
            original_filename="intensity.pdf",
            media_type="application/pdf",
            size_bytes=10,
            sha256="a" * 64,
            storage_key=uuid.uuid4(),
            category="technical",
            issue_date=issue_date,
            expiry_date=expiry_date,
            uploaded_by=USER_A,
            scan_status=scan_status,
            review_status=review_status,
        )
    )


def _approved_facility_with_evidence(
    db,
    *,
    instance,
    doc_id,
    store_document=True,
    expiry_date=None,
    review_status="accepted",
    scan_status="clean",
):
    facility = _facility(db, instance=instance)
    _snap(db, facility, outstanding="75.00")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")
    if store_document:
        _evidence_document(
            db,
            doc_id=doc_id,
            expiry_date=expiry_date,
            review_status=review_status,
            scan_status=scan_status,
        )
    proposal = _proposal(db, assessment, activity, outcome="green_aligned")
    proposal.evidence_refs = [{"document_id": str(doc_id)}]
    return proposal


def _assert_evidence_blocked(body, proposal):
    assert body["classification_local_pilot"]["approved_green"] == "0.00"
    assert body["classification_local_pilot"]["evidence_blocked"] == "75.00"
    assert body["reconciliation"]["balanced"] is True
    assert body["reconciliation"]["exclusive_facility_roles"]["assessed_bound_classified"] == "75.00"
    assert proposal.status == "approved_local_pilot"
    assert any(
        row.get("reason") == "evidence_cannot_support_current_positive" for row in body.get("outstanding") or []
    )


def test_evidence_expiry_blocks_positive_without_assessment_edit(env):
    db, client = env
    doc_id = uuid.uuid4()
    proposal = _approved_facility_with_evidence(
        db,
        instance="ev-exp",
        doc_id=doc_id,
        expiry_date=evidence_business_today() - timedelta(days=1),
    )

    body = _overview(client)
    _assert_evidence_blocked(body, proposal)


def test_rejected_or_revoked_evidence_blocks_positive(env):
    db, client = env
    proposal = _approved_facility_with_evidence(
        db,
        instance="ev-rej",
        doc_id=uuid.uuid4(),
        expiry_date=evidence_business_today() + timedelta(days=30),
        review_status="rejected",
    )
    _assert_evidence_blocked(_overview(client), proposal)


def test_superseded_evidence_blocks_positive(env):
    db, client = env
    proposal = _approved_facility_with_evidence(
        db,
        instance="ev-sup",
        doc_id=uuid.uuid4(),
        expiry_date=evidence_business_today() + timedelta(days=30),
        review_status="superseded",
    )
    _assert_evidence_blocked(_overview(client), proposal)


def test_missing_referenced_evidence_blocks_positive(env):
    db, client = env
    proposal = _approved_facility_with_evidence(
        db,
        instance="ev-miss",
        doc_id=uuid.uuid4(),
        store_document=False,
    )
    _assert_evidence_blocked(_overview(client), proposal)


def test_evidence_expiry_blocks_when_local_date_is_ahead_of_utc(env, monkeypatch):
    """Karachi midnight expires evidence even while a UTC host is still on the previous date."""
    db, client = env
    karachi_today = date(2026, 12, 20)
    monkeypatch.setattr("fastapi_app.pgt.documents._today", lambda: karachi_today)
    monkeypatch.setattr("fastapi_app.pgt.portfolio.document_validity_today", lambda: karachi_today)
    proposal = _approved_facility_with_evidence(
        db,
        instance="ev-skew",
        doc_id=uuid.uuid4(),
        expiry_date=karachi_today - timedelta(days=1),
    )
    _assert_evidence_blocked(_overview(client), proposal)


def test_current_unexpired_evidence_keeps_approved_green(env):
    db, client = env
    proposal = _approved_facility_with_evidence(
        db,
        instance="ev-ok",
        doc_id=uuid.uuid4(),
        expiry_date=evidence_business_today() + timedelta(days=30),
        review_status="reviewed",
    )
    body = _overview(client)
    assert body["classification_local_pilot"]["approved_green"] == "75.00"
    assert body["classification_local_pilot"]["evidence_blocked"] == "0.00"
    assert body["reconciliation"]["balanced"] is True
    assert proposal.status == "approved_local_pilot"


def test_material_eligibility_change_clears_reviewer_confirmation(monkeypatch, env):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    db, _ = env
    facility = _facility(db, instance="elig-clear")
    _snap(db, facility, outstanding="10")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")
    db.add(
        PgtActivityEligibility(
            organization_id=ORG_A,
            assessment_id=assessment.id,
            assessment_activity_id=activity.id,
            activity_description="solar rooftop",
            technology_project_type="PV",
            financed_purpose="generation",
            applicable_scope="facility",
            activity_description_confirmed=True,
            technology_matches_card=True,
            financed_purpose_in_scope=True,
            applicable_scope_confirmed=True,
            evidence_document_ids=[str(uuid.uuid4())],
            reviewer_confirmed=True,
            reviewer_note="ok",
            updated_by=USER_A,
        )
    )

    from fastapi_app.pgt import service as real_service

    monkeypatch.setattr(real_service, "_assessment", lambda *_a, **_k: assessment)
    monkeypatch.setattr(real_service, "_lock", lambda *_a, **_k: None)
    monkeypatch.setattr(real_service, "_activity_for", lambda *_a, **_k: activity)
    monkeypatch.setattr(real_service, "_bump", lambda *_a, **_k: None)
    monkeypatch.setattr(real_service, "_append_revision", lambda *_a, **_k: None)
    monkeypatch.setattr(real_service, "_audit", lambda *_a, **_k: None)

    result = classification_service.save_eligibility(
        db,
        ORG_A,
        USER_A,
        assessment.id,
        activity.id,
        {
            "expected_lock_version": 1,
            "activity_description": "solar rooftop UPDATED",
            "technology_project_type": "PV",
            "financed_purpose": "generation",
            "applicable_scope": "facility",
            "activity_description_confirmed": True,
            "technology_matches_card": True,
            "financed_purpose_in_scope": True,
            "applicable_scope_confirmed": True,
            "evidence_document_ids": [],
            "reviewer_confirmed": False,
        },
        actor_can_approve=False,
    )
    assert result["reviewer_confirmed"] is False
    assert result["reviewer_note"] is None


def test_decimal_strings_survive_extreme_precision(env):
    db, client = env
    facility = _facility(db, instance="prec")
    _snap(db, facility, outstanding="999999999999.99")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")
    _proposal(db, assessment, activity, outcome="green_aligned")

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={
            "reporting_year": 2025,
            "currency": "PKR",
            "amount_basis": "outstanding_financing",
        },
    ).json()
    assert body["financing"]["total"] == "999999999999.99"
    assert body["classification_local_pilot"]["approved_green"] == "999999999999.99"
    assert "." in body["financing"]["total"]
    # Must remain a decimal string, not a float-lossy number type in JSON consumption path.
    assert Decimal(body["financing"]["total"]) == Decimal("999999999999.99")
