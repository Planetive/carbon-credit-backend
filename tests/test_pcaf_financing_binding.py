"""FI.1 PCAF financing binding. In-memory API checks. No production database."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.financing_register.models import FinancingFacility, FinancingPositionSnapshot
from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.pcaf_financing import formula_supports_binding, supported_structures
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from fastapi_app.routers.deps import require_org_context
from fastapi_app.routers.financed_emissions import router as financed_router
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_uop_drafts import UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
CP_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
CP_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
INSTANCE = "facility-loan-1"


def _ctx(org_id, role="admin"):
    return OrgContext(user=_user(USER_A), organization_id=org_id, role=role)


def _client(session, org_id):
    app = FastAPI()
    app.include_router(financed_router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _ready(session, org_id, counterparty_id):
    session.add(
        OrganizationProfile(
            organization_id=org_id,
            customer_type="financial_institution",
            access_mode="enforced",
            countries=["PK"],
            configuration={},
        )
    )
    for code in ("pcaf_financed", "financing_register"):
        session.add(
            OrganizationModuleGrant(
                organization_id=org_id,
                module_code=code,
                enabled=True,
                review_note="synthetic",
            )
        )
    session.add(
        Counterparty(
            id=counterparty_id,
            user_id=USER_A,
            name="Borrower",
            sector="Manufacturing",
            geography="PK",
            counterparty_type="corporate",
            organization_id=org_id,
        )
    )


def _facility(session, *, org=ORG_A, counterparty=CP_A, instance=INSTANCE, currency="PKR"):
    row = FinancingFacility(
        organization_id=org,
        counterparty_id=counterparty,
        instance_key=instance,
        facility_reference=f"FAC-{instance}",
        instrument_type="term_loan",
        currency=currency,
        status="active",
    )
    session.add(row)
    return row


def _snapshot(session, facility, **changes):
    fields = {
        "reporting_year": 2025,
        "period_start": date(2025, 1, 1),
        "period_end": date(2025, 12, 31),
        "as_of_date": date(2025, 12, 31),
        "currency": facility.currency,
        "is_effective": True,
        "outstanding_amount": Decimal("750.00"),
        "committed_amount": Decimal("1000.00"),
    }
    row = FinancingPositionSnapshot(
        organization_id=facility.organization_id,
        facility_id=facility.id,
        **(fields | changes),
    )
    session.add(row)
    return row


def _payload(facility, snapshot, **overrides):
    body = {
        "calc_kind": "finance",
        "company_type": "unlisted",
        "formula_id": "business-loan",
        "formula_name": "Business loan",
        "counterparty_id": str(CP_A),
        "financed_emissions": "12.5",
        "attribution_factor": "0.1",
        "inputs": {
            "financing_instance_id": facility.instance_key,
            "reporting_year": "2025",
            "outstanding_amount": "750.00",
            "financing_facility_id": str(facility.id),
            "financing_snapshot_id": str(snapshot.id),
            "financing_amount_basis": "outstanding_financing",
            "financing_currency": facility.currency,
            "financing_period_start": "2025-01-01",
            "financing_period_end": "2025-12-31",
        },
        "results": {"financed_emissions": 12.5},
    }
    body.update(overrides)
    return body


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    db = UopMemorySession()
    _ready(db, ORG_A, CP_A)
    _ready(db, ORG_B, CP_B)
    return db


def test_supported_and_deferred_structures():
    assert formula_supports_binding("1a-listed-equity", "finance")
    assert formula_supports_binding("business-loan", "finance")
    assert not formula_supports_binding("aggregate", "finance")
    assert not formula_supports_binding("1a-facilitated-verified-unlisted", "facilitated")
    assert not formula_supports_binding("uop-bond", "finance")
    deferred = {item["id"] for item in supported_structures()["deferred"]}
    assert {"use-of-proceeds", "securitization", "facilitated", "aggregate"} <= deferred


def test_unbound_pcaf_save_remains_available(ready):
    client = _client(ready, ORG_A)
    response = client.post(
        "/api/v1/financed-emissions",
        json={
            "calc_kind": "finance",
            "formula_id": "business-loan",
            "counterparty_id": str(CP_A),
            "inputs": {"outstanding_amount": 100, "reporting_year": "2025"},
            "results": {},
            "financed_emissions": "1.0",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["financing_snapshot_id"] is None
    assert body["financing_context"]["status"] == "unbound"
    assert body["inputs"]["outstanding_amount"] == 100


def test_bound_save_freezes_snapshot_amount_and_rejects_mismatches(ready):
    facility = _facility(ready)
    snapshot = _snapshot(ready, facility)
    client = _client(ready, ORG_A)

    listed = client.get("/api/v1/financed-emissions/financing-facilities", params={"counterparty_id": str(CP_A)})
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"][0]["instance_key"] == INSTANCE

    positions = client.get(
        "/api/v1/financed-emissions/financing-positions",
        params={
            "counterparty_id": str(CP_A),
            "financing_instance_id": INSTANCE,
            "reporting_year": 2025,
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
            "currency": "PKR",
        },
    )
    assert positions.status_code == 200, positions.text
    assert positions.json()["items"][0]["outstanding_amount"] == "750.00"

    saved = client.post("/api/v1/financed-emissions", json=_payload(facility, snapshot))
    assert saved.status_code == 201, saved.text
    record = saved.json()
    assert record["financing_snapshot_id"] == str(snapshot.id)
    assert record["financing_outstanding_amount"] == "750.00"
    assert record["inputs"]["outstanding_amount"] == "750.00"
    assert record["financing_context"]["status"] == "verified"

    mismatch = _payload(facility, snapshot)
    mismatch["inputs"]["outstanding_amount"] = "751.00"
    assert client.post("/api/v1/financed-emissions", json=mismatch).status_code == 422

    wrong_currency = _payload(facility, snapshot)
    wrong_currency["inputs"]["financing_currency"] = "USD"
    assert client.post("/api/v1/financed-emissions", json=wrong_currency).status_code == 422

    wrong_period = _payload(facility, snapshot)
    wrong_period["inputs"]["financing_period_start"] = "2025-02-01"
    assert client.post("/api/v1/financed-emissions", json=wrong_period).status_code == 422

    other = _client(ready, ORG_B)
    foreign = other.post("/api/v1/financed-emissions", json=_payload(facility, snapshot, counterparty_id=str(CP_B)))
    assert foreign.status_code == 422


def test_snapshot_correction_does_not_rewrite_saved_calculation(ready):
    facility = _facility(ready)
    snapshot = _snapshot(ready, facility)
    client = _client(ready, ORG_A)
    saved = client.post("/api/v1/financed-emissions", json=_payload(facility, snapshot)).json()

    snapshot.is_effective = False
    snapshot.superseded_by_id = uuid.uuid4()
    replacement = _snapshot(ready, facility, outstanding_amount=Decimal("700.00"), as_of_date=date(2025, 12, 30))

    loaded = client.get(f"/api/v1/financed-emissions/{saved['id']}")
    assert loaded.status_code == 200, loaded.text
    body = loaded.json()
    assert body["inputs"]["outstanding_amount"] == "750.00"
    assert body["financed_emissions"] == "12.500000" or float(body["financed_emissions"]) == 12.5
    assert body["financing_outstanding_amount"] == "750.00"
    assert body["financing_context"]["status"] == "superseded"
    assert body["financing_context"]["amount"] == "750.00"

    rebound = _payload(facility, replacement)
    rebound["inputs"]["outstanding_amount"] = "700.00"
    rejected = client.patch(f"/api/v1/financed-emissions/{saved['id']}", json={
        "inputs": _payload(facility, snapshot)["inputs"],
        "financing_snapshot_id": str(snapshot.id),
        "financing_facility_id": str(facility.id),
    })
    assert rejected.status_code == 409

    accepted = client.patch(f"/api/v1/financed-emissions/{saved['id']}", json={
        "inputs": rebound["inputs"],
        "financing_facility_id": str(facility.id),
        "financing_snapshot_id": str(replacement.id),
        "financing_amount_basis": "outstanding_financing",
        "financing_currency": "PKR",
        "financing_period_start": "2025-01-01",
        "financing_period_end": "2025-12-31",
        "financed_emissions": "11.0",
    })
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["financing_snapshot_id"] == str(replacement.id)
    assert accepted.json()["inputs"]["outstanding_amount"] == "700.00"


def test_deferred_formula_cannot_bind(ready):
    facility = _facility(ready)
    snapshot = _snapshot(ready, facility)
    client = _client(ready, ORG_A)
    payload = _payload(facility, snapshot)
    payload["formula_id"] = "aggregate"
    assert client.post("/api/v1/financed-emissions", json=payload).status_code == 422
    payload["formula_id"] = "business-loan"
    payload["calc_kind"] = "facilitated"
    assert client.post("/api/v1/financed-emissions", json=payload).status_code in (403, 422)
