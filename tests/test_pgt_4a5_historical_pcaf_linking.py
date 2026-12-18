"""PGT.4A.5 historical PCAF ↔ Financing Register linking."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.financing_register.models import FinancingFacility
from fastapi_app.financing_register.router import router as fr_router
from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from fastapi_app.routers.deps import require_org_context
from fastapi_app.pgt.exports import _money_cell, build_portfolio_xlsx
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_uop_drafts import UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
CP_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
CP_A2 = uuid.UUID("11111111-1111-1111-1111-111111111112")
CP_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
FR = "/api/v1/financing-facilities"


def _ctx(org_id, role="admin", user_id=USER_A):
    return OrgContext(user=_user(user_id), organization_id=org_id, role=role)


def _client(session, org_id=ORG_A, role="admin"):
    app = FastAPI()
    app.include_router(fr_router, prefix="/api/v1")

    def _override():
        return _ctx(org_id, role=role)

    app.dependency_overrides[require_org_context] = _override
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _profile(session, org_id, *, modules):
    session.add(
        OrganizationProfile(
            organization_id=org_id,
            customer_type="financial_institution",
            access_mode="enforced",
            countries=["PK"],
            configuration={},
        )
    )
    for code in modules:
        session.add(
            OrganizationModuleGrant(
                organization_id=org_id,
                module_code=code,
                enabled=True,
                review_note="synthetic",
            )
        )


def _counterparty(session, org_id, counterparty_id, name="Borrower"):
    session.add(
        Counterparty(
            id=counterparty_id,
            user_id=USER_A,
            name=name,
            sector="Energy",
            geography="PK",
            counterparty_type="corporate",
            organization_id=org_id,
        )
    )


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    db = UopMemorySession()
    _profile(db, ORG_A, modules=("financing_register", "pcaf_financed", "pgt_taxonomy"))
    _counterparty(db, ORG_A, CP_A, "Borrower A")
    _counterparty(db, ORG_A, CP_A2, "Borrower A2")
    _profile(db, ORG_B, modules=("financing_register", "pcaf_financed"))
    _counterparty(db, ORG_B, CP_B, "Borrower B")
    return db, _client(db)


def _pcaf(db, *, instance: str | None, counterparty_id=CP_A, year="2024", formula="business-loan", org=ORG_A):
    inputs = {}
    if instance is not None:
        inputs["financing_instance_id"] = instance
    if year is not None:
        inputs["reporting_year"] = year
    row = FinancedEmission(
        organization_id=org,
        user_id=USER_A,
        counterparty_id=counterparty_id,
        calc_kind="finance",
        formula_id=formula,
        formula_name=formula,
        inputs=inputs,
        results={"reporting_year": year} if year else {},
        financed_emissions=Decimal("12.5"),
        attribution_factor=Decimal("0.4"),
        status="completed",
    )
    db.add(row)
    return row


def test_discovery_classifies_linked_unlinked_ambiguous_missing(env):
    db, client = env
    _pcaf(db, instance="key-linked", year="2023")
    _pcaf(db, instance="key-linked", year="2024")
    db.add(
        FinancingFacility(
            organization_id=ORG_A,
            counterparty_id=CP_A,
            instance_key="key-linked",
            facility_reference="REF-LINKED",
            instrument_type="term_loan",
            currency="PKR",
            created_by=USER_A,
        )
    )
    _pcaf(db, instance="key-linkable", year="2025")
    _pcaf(db, instance="key-ambiguous", counterparty_id=CP_A, year="2024")
    _pcaf(db, instance="key-ambiguous", counterparty_id=CP_A2, year="2024")
    _pcaf(db, instance=None, year="2022")

    body = client.get(f"{FR}/historical-pcaf/discovery").json()
    assert body["summary"]["already_linked"] == 1
    assert body["summary"]["unlinked_linkable"] == 1
    assert body["summary"]["duplicate_or_ambiguous"] == 1
    assert body["summary"]["missing_identifiers"] >= 1
    assert body["rules"]["never_infer_amounts"] is True
    linkable = body["unlinked_linkable"][0]
    assert linkable["financing_instance_id"] == "key-linkable"
    assert linkable["linkable"] is True
    assert "2025" in linkable["reporting_years"]


def test_confirm_link_requires_confirmation_and_preserves_null_amounts(env):
    db, client = env
    _pcaf(db, instance="hist-1", year="2025")

    denied = client.post(
        f"{FR}/historical-pcaf/link",
        json={
            "financing_instance_id": "hist-1",
            "counterparty_id": str(CP_A),
            "currency": "PKR",
            "confirm_historical_link": False,
        },
        headers={"Idempotency-Key": "hist-deny"},
    )
    assert denied.status_code == 422

    with_snapshot = client.post(
        f"{FR}/historical-pcaf/link",
        json={
            "financing_instance_id": "hist-1",
            "counterparty_id": str(CP_A),
            "currency": "PKR",
            "confirm_historical_link": True,
            "facility_reference": "HIST-PCAF-1",
            "initial_snapshot": {
                "reporting_year": 2025,
                "period_start": "2025-01-01",
                "period_end": "2025-12-31",
                "as_of_date": "2025-12-31",
                "outstanding_amount": "100.00",
            },
        },
        headers={"Idempotency-Key": "hist-snap"},
    )
    assert with_snapshot.status_code == 422

    ok = client.post(
        f"{FR}/historical-pcaf/link",
        json={
            "financing_instance_id": "hist-1",
            "counterparty_id": str(CP_A),
            "currency": "PKR",
            "confirm_historical_link": True,
            "facility_reference": "HIST-PCAF-1",
            "instrument_type": "term_loan",
        },
        headers={"Idempotency-Key": "hist-ok"},
    )
    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert body["historical_pcaf_link"] is True
    assert body["amounts_inferred"] is False
    assert body["pcaf_rows_preserved"] is True
    assert body["facility"]["instance_key"] == "hist-1"
    assert body["facility"]["latest_effective_snapshot"] is None

    rows = [r for r in db.query(FinancedEmission).all() if (r.inputs or {}).get("financing_instance_id") == "hist-1"]
    assert len(rows) == 1
    assert rows[0].financed_emissions == Decimal("12.5")

    again = client.post(
        f"{FR}/historical-pcaf/link",
        json={
            "financing_instance_id": "hist-1",
            "counterparty_id": str(CP_A),
            "currency": "PKR",
            "confirm_historical_link": True,
            "facility_reference": "HIST-PCAF-1-DUP",
        },
        headers={"Idempotency-Key": "hist-dup"},
    )
    assert again.status_code == 409


def test_cross_counterparty_and_org_isolation(env):
    db, client = env
    _pcaf(db, instance="cp-owned", counterparty_id=CP_A)
    wrong = client.post(
        f"{FR}/historical-pcaf/link",
        json={
            "financing_instance_id": "cp-owned",
            "counterparty_id": str(CP_A2),
            "currency": "PKR",
            "confirm_historical_link": True,
            "facility_reference": "WRONG-CP",
        },
        headers={"Idempotency-Key": "wrong-cp"},
    )
    assert wrong.status_code == 422

    foreign = _client(db, org_id=ORG_B)
    discovery = foreign.get(f"{FR}/historical-pcaf/discovery").json()
    assert all(row.get("financing_instance_id") != "cp-owned" for row in discovery.get("unlinked_linkable") or [])


def test_excel_money_preserves_high_precision_as_text():
    value, force_text = _money_cell("987654321012345678.91")
    assert force_text is True
    assert value == "987654321012345678.91"
    small, force_small = _money_cell("12500000.50")
    assert force_small is False
    assert small == Decimal("12500000.50")

    payload = build_portfolio_xlsx(
        {
            "label": "Local Pilot — Not Reportable",
            "reportable": False,
            "official": False,
            "generated_at": "2026-01-01T00:00:00Z",
            "reporting_boundary": "test",
            "disclaimer": "Local Pilot — Not Reportable",
            "filters": {
                "reporting_year": 2025,
                "currency": "PKR",
                "amount_basis": "outstanding_financing",
                "exclude_synthetic_walkthrough": True,
                "exclude_extreme_amounts": True,
            },
            "financing": {
                "total": "987654321012345678.91",
                "assessed": "0.00",
                "unassessed": "987654321012345678.91",
                "coverage_ratio": "0.0000",
            },
            "classification_local_pilot": {"approved_green": "0.00", "approved_amber": "0.00"},
            "financing_reconciliation": {"exclusive_facility_roles": {}, "exclusive_sum": "0.00", "balanced": True},
            "sector_breakdown": [],
            "activity_breakdown": [],
            "outstanding_assessments_and_evidence": [],
            "assessment_identifiers": [],
            "data_quality_limitations": {"limitations": []},
            "methodology_and_boundary": {"sources_reviewed": [], "boundary": "test"},
        }
    )
    assert payload[:2] == b"PK"
