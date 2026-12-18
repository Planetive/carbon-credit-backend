"""PGT.6 portfolio aggregation — local-pilot analytics only."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.financing_register.models import FinancingFacility, FinancingPositionSnapshot
from fastapi_app.pgt import classification_service
from fastapi_app.pgt.classification_models import PgtClassificationProposal
from fastapi_app.pgt.models import PgtActivityObjective, PgtAssessment, PgtAssessmentActivity
from fastapi_app.pgt.router import router as pgt_router
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_uop_drafts import UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
COUNTERPARTY = uuid.UUID("11111111-1111-1111-1111-111111111111")
VERSION = "pgt-methodology-2025.2a"
PGT = "/api/v1/pgt-taxonomy"


def _ctx(org_id, role="admin", user_id=USER_A):
    return OrgContext(user=_user(user_id), organization_id=org_id, role=role)


def _client(session, org_id=ORG_A, user_id=USER_A, role="admin"):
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
            id=COUNTERPARTY if org_id == ORG_A else uuid.uuid4(),
            user_id=USER_A,
            name="Synthetic borrower",
            sector="Energy",
            geography="PK",
            counterparty_type="corporate",
            organization_id=org_id,
        )
    )


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    db = UopMemorySession()
    _ready(db)
    return db, _client(db)


def _facility(db, *, instance: str, org=ORG_A, counterparty_id=COUNTERPARTY, reference: str | None = None, purpose: str | None = None):
    facility = FinancingFacility(
        organization_id=org,
        counterparty_id=counterparty_id,
        instance_key=instance,
        facility_reference=reference or f"REF-{instance}",
        instrument_type="term_loan",
        currency="PKR",
        purpose=purpose,
    )
    db.add(facility)
    return facility


def _snap(db, facility, *, outstanding, committed=None, currency="PKR", year=2025, missing=False, zero=False):
    amount = None if missing else (Decimal("0") if zero else Decimal(str(outstanding)))
    row = FinancingPositionSnapshot(
        organization_id=facility.organization_id,
        facility_id=facility.id,
        reporting_year=year,
        period_start=date(year, 1, 1),
        period_end=date(year, 12, 31),
        as_of_date=date(year, 12, 31),
        currency=currency,
        is_effective=True,
        outstanding_amount=amount,
        committed_amount=Decimal(str(committed)) if committed is not None else Decimal("0"),
    )
    db.add(row)
    return row


def _assessment(
    db,
    facility,
    *,
    year=2025,
    currency="PKR",
    basis="outstanding_financing",
    status="draft",
    idempotency=None,
    snapshot=None,
    bind=True,
):
    snap_id = None
    if bind:
        if snapshot is None:
            snaps = (
                db.query(FinancingPositionSnapshot)
                .filter_by(facility_id=facility.id, is_effective=True)
                .all()
            )
            snapshot = snaps[0] if snaps else None
        snap_id = snapshot.id if snapshot is not None else None
    assessment = PgtAssessment(
        organization_id=facility.organization_id,
        counterparty_id=facility.counterparty_id,
        financing_instance_id=facility.instance_key,
        financing_facility_id=facility.id,
        financing_snapshot_id=snap_id,
        reporting_year=year,
        period_start=date(year, 1, 1),
        period_end=date(year, 12, 31),
        methodology_version=VERSION,
        currency=currency,
        amount_basis=basis,
        status=status,
        created_by=USER_A,
        idempotency_key=idempotency,
    )
    db.add(assessment)
    return assessment


def _activity(db, assessment, code, *, share=None, amount=None, role="component", objectives=None):
    activity = PgtAssessmentActivity(
        organization_id=assessment.organization_id,
        assessment_id=assessment.id,
        activity_code=code,
        entry_route="listed_card",
        line_role=role,
        allocation_share=Decimal(str(share)) if share is not None else None,
        allocation_amount=Decimal(str(amount)) if amount is not None else None,
    )
    db.add(activity)
    for objective in objectives or ["climate_change_mitigation"]:
        db.add(
            PgtActivityObjective(
                organization_id=assessment.organization_id,
                assessment_activity_id=activity.id,
                objective_code=objective,
            )
        )
    return activity


def _proposal(
    db,
    assessment,
    activity,
    *,
    status="approved_local_pilot",
    outcome="green_aligned",
    eligibility_met=True,
    package_version=None,
):
    from fastapi_app.pgt.evaluation.packages import PACKAGE_VERSION

    row = PgtClassificationProposal(
        organization_id=assessment.organization_id,
        assessment_id=assessment.id,
        assessment_activity_id=activity.id,
        activity_code=activity.activity_code or "E1",
        revision_id=uuid.uuid4(),
        status=status,
        proposed_outcome=outcome,
        reportable=False,
        official=False,
        engine_version="test-engine",
        package_version=package_version or PACKAGE_VERSION,
        methodology_version=VERSION,
        candidate_version="test-candidate",
        evidence_refs=[],
        prepared_by=USER_A,
        snapshot={
            "dimensions": {
                "activity_eligibility": "eligibility_met" if eligibility_met else "eligibility_not_met",
            }
        },
        created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    return row


def test_portfolio_aggregates_multi_facility_multi_activity_without_double_count(env):
    db, client = env
    f1 = _facility(db, instance="fac-1")
    f2 = _facility(db, instance="fac-2")
    _snap(db, f1, outstanding="1000.00")
    _snap(db, f2, outstanding="500.00")
    a1 = _assessment(db, f1, status="in_progress")
    act_e1 = _activity(
        db,
        a1,
        "E1",
        share="0.60",
        objectives=["climate_change_mitigation", "pollution_prevention_and_control"],
    )
    act_e2 = _activity(db, a1, "E2", share="0.40")
    _proposal(db, a1, act_e1, outcome="green_aligned")
    _proposal(db, a1, act_e2, outcome="amber_aligned")
    a2 = _assessment(db, f2)
    act_m1 = _activity(db, a2, "M1", role="whole_facility")
    _proposal(db, a2, act_m1, outcome="unsupported_activity", status="approved_local_pilot")

    result = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    )
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["label"] == "Local Pilot — Not Reportable"
    assert body["reportable"] is False
    assert body["official"] is False
    assert body["financing"]["total"] == "1500.00"
    assert body["financing"]["assessed"] == "1500.00"
    assert body["classification_local_pilot"]["approved_green"] == "600.00"
    assert body["classification_local_pilot"]["approved_amber"] == "400.00"
    assert body["classification_local_pilot"]["unsupported"] == "500.00"
    assert body["classification_local_pilot"]["unallocated"] == "0.00"
    e1_rows = [row for row in body["activity_breakdown"] if row["activity_code"] == "E1"]
    assert e1_rows and e1_rows[0]["amount"] == "600.00"


def test_portfolio_excludes_stale_and_keeps_unallocated_zero_missing_currency(env):
    db, client = env
    known = _facility(db, instance="known")
    zero = _facility(db, instance="zero")
    missing = _facility(db, instance="missing")
    usd = _facility(db, instance="usd")
    _snap(db, known, outstanding="200.00")
    _snap(db, zero, outstanding="0", zero=True)
    _snap(db, missing, outstanding="0", missing=True)
    _snap(db, usd, outstanding="50.00", currency="USD")

    assessment = _assessment(db, known)
    partial = _activity(db, assessment, "E1", amount="50.00")
    stale_act = _activity(db, assessment, "E2", amount="50.00")
    _proposal(db, assessment, partial, outcome="green_aligned")
    _proposal(db, assessment, stale_act, status="superseded_stale", outcome="green_aligned")

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()
    assert body["financing"]["total"] == "200.00"
    assert body["financing"]["zero_amount_facilities"] == 1
    assert body["financing"]["missing_amount_facilities"] == 1
    assert body["classification_local_pilot"]["approved_green"] == "50.00"
    assert body["classification_local_pilot"]["stale_current"] == "50.00"
    # Stale proposal is excluded from Green; remaining facility amount stays unallocated.
    assert body["classification_local_pilot"]["unallocated"] == "100.00"
    assert body["reconciliation"]["balanced"] is True

    usd_body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "USD", "amount_basis": "outstanding_financing"},
    ).json()
    assert usd_body["financing"]["total"] == "50.00"
    assert usd_body["classification_local_pilot"]["approved_green"] == "0.00"


def test_portfolio_committed_basis_hides_classification_buckets(env):
    db, client = env
    facility = _facility(db, instance="commit-only")
    _snap(db, facility, outstanding="100.00", committed="250.00")
    assessment = _assessment(db, facility, basis="committed_financing")
    activity = _activity(db, assessment, "E1", role="whole_facility")
    _proposal(db, assessment, activity, outcome="green_aligned")

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "committed_financing"},
    ).json()
    assert body["financing"]["total"] == "250.00"
    assert body["classification_buckets_available"] is False
    assert body["classification_local_pilot"]["approved_green"] is None


def test_portfolio_cross_org_isolation(env):
    db, client = env
    cp_b = uuid.UUID("22222222-2222-2222-2222-222222222222")
    db.add(
        OrganizationProfile(
            organization_id=ORG_B,
            customer_type="financial_institution",
            access_mode="enforced",
            countries=["PK"],
            configuration={},
        )
    )
    db.add(
        Counterparty(
            id=cp_b,
            user_id=USER_A,
            name="Foreign borrower",
            sector="Energy",
            geography="PK",
            counterparty_type="corporate",
            organization_id=ORG_B,
        )
    )
    foreign = _facility(db, instance="foreign", org=ORG_B, counterparty_id=cp_b)
    _snap(db, foreign, outstanding="999.00")
    local = _facility(db, instance="local")
    _snap(db, local, outstanding="10.00")

    body = client.get(
        f"{PGT}/portfolio/overview",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()
    assert body["financing"]["total"] == "10.00"
    assert body["financing"]["facility_count"] == 1


def test_save_eligibility_rejects_preparer_reviewer_flag(monkeypatch, env):
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    db, _ = env
    facility = _facility(db, instance="elig-gate")
    _snap(db, facility, outstanding="10")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")

    from fastapi_app.pgt import service as real_service

    monkeypatch.setattr(real_service, "_assessment", lambda *_a, **_k: assessment)
    monkeypatch.setattr(real_service, "_lock", lambda *_a, **_k: None)
    monkeypatch.setattr(real_service, "_activity_for", lambda *_a, **_k: activity)
    monkeypatch.setattr(real_service, "_bump", lambda *_a, **_k: None)
    monkeypatch.setattr(real_service, "_append_revision", lambda *_a, **_k: None)
    monkeypatch.setattr(real_service, "_audit", lambda *_a, **_k: None)

    with pytest.raises(HTTPException) as raised:
        classification_service.save_eligibility(
            db,
            ORG_A,
            USER_A,
            assessment.id,
            activity.id,
            {
                "expected_lock_version": 1,
                "activity_description": "x",
                "technology_project_type": "y",
                "financed_purpose": "z",
                "applicable_scope": "s",
                "activity_description_confirmed": True,
                "technology_matches_card": True,
                "financed_purpose_in_scope": True,
                "applicable_scope_confirmed": True,
                "evidence_document_ids": [str(uuid.uuid4())],
                "reviewer_confirmed": True,
                "reviewer_note": "forged",
            },
            actor_can_approve=False,
        )
    assert raised.value.status_code == 403
