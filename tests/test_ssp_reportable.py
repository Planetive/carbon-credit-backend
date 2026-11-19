"""
Phase 6D — reportable SSP holding parent Save and dashboard selection.

In-memory coverage. Isolated Postgres lives in test_ssp_reportable_postgres.py.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.db import get_db
from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.routers import financed_emissions as financed_routes
from fastapi_app.routers import ssp_calculate as ssp_calc_routes
from fastapi_app.routers import ssp_drafts as ssp_routes
from fastapi_app.routers.deps import require_org_context
from fastapi_app.ssp_models import SspCalculation, SspHolding
from fastapi_app.ssp_reportable import (
    SSP_REPORTABLE_SAVE_ENABLED,
    calculation_fingerprint,
    reportable_save_enabled,
    select_component_rows,
)
from tests.test_ssp_calc_phase6c1 import _base_draft
from tests.test_ssp_drafts import (
    COUNTERPARTY_ID,
    INSTANCE_A,
    INSTANCE_B,
    ORG_ID,
    OTHER_ORG_ID,
    SspMemorySession,
    _ctx,
    _draft,
)


def _client(session, org_id=ORG_ID):
    app = FastAPI()
    app.include_router(ssp_routes.router, prefix="/api/v1")
    app.include_router(ssp_calc_routes.router, prefix="/api/v1")
    app.include_router(financed_routes.router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _enable_save(monkeypatch):
    monkeypatch.delenv("SSP_REPORTABLE_SAVE_ENABLED", raising=False)
    monkeypatch.setattr("fastapi_app.ssp_reportable.SSP_REPORTABLE_SAVE_ENABLED", True)


def _calcable_draft(**overrides):
    """Single-pool lookthrough draft with complete reported absolute path."""
    base = _base_draft()
    payload = {
        "financingInstanceId": INSTANCE_A,
        "instanceKey": "securitization-structured-products#1",
        **base,
    }
    payload["deal"] = {
        **payload["deal"],
        "dealName": "6D RMBS",
        "reportingYear": "2024",
        "currency": "PKR",
        "documentationSource": "Trustee",
    }
    payload["holdings"] = [
        {
            **payload["holdings"][0],
            "financingInstanceId": INSTANCE_A,
            "currency": "PKR",
        }
    ]
    payload.update(overrides)
    return payload


def _multi_pool_draft(instance_id=INSTANCE_A):
    return _calcable_draft(
        financingInstanceId=instance_id,
        pools=[
            {
                "poolId": "p1",
                "name": "Pool A",
                "loanIds": ["l1"],
                "loanAllocations": [{"loanId": "l1", "amountInPool": 25}],
            },
            {
                "poolId": "p2",
                "name": "Pool B",
                "loanIds": ["l1"],
                "loanAllocations": [{"loanId": "l1", "amountInPool": 15}],
            },
        ],
        tranches=[
            {
                "trancheId": "t1",
                "name": "Senior",
                "currentOutstandingAmount": 30,
                "linkedPoolIds": [],
            },
            {
                "trancheId": "t2",
                "name": "Junior",
                "currentOutstandingAmount": 10,
                "linkedPoolIds": [],
            },
        ],
        holdings=[
            {
                "holdingId": "h1",
                "name": "Bank",
                "trancheId": "t1",
                "bankOutstandingInvestment": 15,
                "currency": "PKR",
                "financingInstanceId": instance_id,
            }
        ],
    )


def _tranche_specific_draft(instance_id=INSTANCE_B):
    return _calcable_draft(
        financingInstanceId=instance_id,
        eligibility={
            "isStructuredProduct": "yes",
            "underlyingIdentifiable": "yes",
            "structureFamily": "true-sale",
            "collateralFamily": "residential-real-estate",
            "hasTranches": "yes",
            "hasPoolOfPools": "no",
            "poolsLinkedToSpecificTranches": "yes",
        },
        deal={
            "dealName": "6D Tranche-specific",
            "structureType": "rmbs",
            "reportingYear": "2024",
            "hasTranches": "yes",
            "hasPoolOfPools": "no",
            "poolsLinkedToSpecificTranches": "yes",
        },
        collateral=[
            {
                "collateralId": "c1",
                "name": "House",
                "collateralType": "mortgage",
                "attributionDenominator": 100,
                "assetValueAtOrigination": 100,
                "emissionsPath": "reported",
                "scope1Emissions": 0,
                "scope2Emissions": 10,
                "dataQualityScore": 2,
            },
            {
                "collateralId": "c2",
                "name": "House 2",
                "collateralType": "mortgage",
                "attributionDenominator": 100,
                "assetValueAtOrigination": 100,
                "emissionsPath": "reported",
                "scope1Emissions": 0,
                "scope2Emissions": 20,
                "dataQualityScore": 2,
            },
        ],
        loans=[
            {
                "loanId": "l1",
                "name": "L1",
                "collateralIds": ["c1"],
                "currentOutstandingAmount": 40,
            },
            {
                "loanId": "l2",
                "name": "L2",
                "collateralIds": ["c2"],
                "currentOutstandingAmount": 50,
            },
        ],
        pools=[
            {
                "poolId": "p1",
                "name": "Pool A",
                "loanIds": ["l1"],
                "loanAllocations": [{"loanId": "l1", "amountInPool": 40}],
            },
            {
                "poolId": "p2",
                "name": "Pool B",
                "loanIds": ["l2"],
                "loanAllocations": [{"loanId": "l2", "amountInPool": 50}],
            },
        ],
        tranches=[
            {
                "trancheId": "t1",
                "name": "Senior",
                "currentOutstandingAmount": 40,
                "linkedPoolIds": ["p1"],
            },
            {
                "trancheId": "t2",
                "name": "Junior",
                "currentOutstandingAmount": 50,
                "linkedPoolIds": ["p2"],
            },
        ],
        holdings=[
            {
                "holdingId": "h1",
                "name": "Bank",
                "trancheId": "t1",
                "bankOutstandingInvestment": 10,
                "currency": "PKR",
                "financingInstanceId": instance_id,
            }
        ],
    )


def _pop_draft():
    return _calcable_draft(
        eligibility={
            "isStructuredProduct": "yes",
            "underlyingIdentifiable": "yes",
            "structureFamily": "true-sale",
            "collateralFamily": "residential-real-estate",
            "hasTranches": "yes",
            "hasPoolOfPools": "yes",
            "poolsLinkedToSpecificTranches": "no",
        },
        deal={
            "dealName": "6D PoP",
            "structureType": "rmbs",
            "reportingYear": "2024",
            "hasTranches": "yes",
            "hasPoolOfPools": "yes",
        },
        pools=[
            {
                "poolId": "p1",
                "name": "A",
                "loanIds": ["l1"],
                "loanAllocations": [{"loanId": "l1", "amountInPool": 20}],
                "poolCurrentOutstandingAmount": 20,
            },
            {
                "poolId": "p2",
                "name": "B",
                "loanIds": ["l1"],
                "loanAllocations": [{"loanId": "l1", "amountInPool": 20}],
                "poolCurrentOutstandingAmount": 20,
            },
        ],
        poolOfPools={
            "poolOfPoolsId": "pop1",
            "name": "PoP",
            "poolIds": ["p1", "p2"],
            "currentOutstandingAmount": 40,
            "poolAllocations": [
                {"poolId": "p1", "amountInPop": 20},
                {"poolId": "p2", "amountInPop": 20},
            ],
        },
        tranches=[
            {
                "trancheId": "t1",
                "name": "Senior",
                "currentOutstandingAmount": 40,
                "linkedPoolIds": [],
            }
        ],
        holdings=[
            {
                "holdingId": "h1",
                "name": "Bank",
                "trancheId": "t1",
                "bankOutstandingInvestment": 10,
                "currency": "PKR",
                "financingInstanceId": INSTANCE_A,
            }
        ],
    )


def _put(client, instance, draft):
    res = client.put(
        "/api/v1/ssp/drafts",
        json={
            "financing_instance_id": instance,
            "counterparty_id": str(COUNTERPARTY_ID),
            "draft": draft,
        },
    )
    assert res.status_code in (200, 201), res.text
    return res


def _calc(client, instance, draft, **extra):
    body = {
        "financing_instance_id": instance,
        "counterparty_id": str(COUNTERPARTY_ID),
        "draft": draft,
        "persist_preview": False,
        "holding_client_id": (draft.get("holdings") or [{}])[0].get("holdingId"),
    }
    body.update(extra)
    return client.post("/api/v1/ssp/calculate", json=body)


def _save(client, instance, draft, fingerprint, **extra):
    return _calc(
        client,
        instance,
        draft,
        persist_reportable=True,
        expected_fingerprint=fingerprint,
        **extra,
    )


def _rows(session, model):
    tables = getattr(session, "tables", None)
    if tables is not None:
        return list(tables.get(model, []))
    return session.query(model).all()


def _parents(session):
    return _rows(session, FinancedEmission)


def _dashboard_total(session):
    selected, total = select_component_rows(_parents(session))
    return selected, total


def test_release_flag_defaults_off():
    assert SSP_REPORTABLE_SAVE_ENABLED is False
    assert reportable_save_enabled() is False


def test_flag_off_blocks_reportable_save(monkeypatch):
    monkeypatch.delenv("SSP_REPORTABLE_SAVE_ENABLED", raising=False)
    monkeypatch.setattr("fastapi_app.ssp_reportable.SSP_REPORTABLE_SAVE_ENABLED", False)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft)
    assert preview.status_code == 200
    blocked = _save(client, INSTANCE_A, draft, preview.json()["calculation_fingerprint"])
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "SSP_REPORTABLE_SAVE_DISABLED"
    assert _parents(session) == []


def test_01_single_pool_save_dashboard(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["status"] == "complete"
    assert body["financed_emissions"] == pytest.approx(1.0)
    assert body["is_reportable"] is False
    assert body["calculation_fingerprint"]

    saved = _save(client, INSTANCE_A, draft, body["calculation_fingerprint"])
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert payload["is_reportable"] is True
    assert payload["include_in_portfolio"] is True
    assert payload["persisted_reportable"] is True
    assert payload["reportable_record_id"]
    assert payload["formula_id"] == "ssp-lookthrough"

    parents = _parents(session)
    assert len(parents) == 1
    row = parents[0]
    assert row.organization_id == ORG_ID
    assert row.counterparty_id == COUNTERPARTY_ID
    assert row.company_type == "securitization-structured-products"
    assert row.inputs["financing_instance_id"] == INSTANCE_A
    assert row.inputs["reporting_year"] == "2024"
    assert float(row.financed_emissions) == pytest.approx(1.0)
    assert row.results["reporting_role"] == "ssp_parent"
    assert row.results["include_layers_independently"] is False

    for holding in session.tables.get(SspHolding, []):
        assert holding.is_reportable is False
        assert holding.include_in_portfolio is False
    for calc in session.tables.get(SspCalculation, []):
        assert calc.is_reportable is False

    selected, total = _dashboard_total(session)
    assert len(selected) == 1
    assert total == pytest.approx(1.0)


def test_02_multi_pool_save(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _multi_pool_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft)
    assert preview.status_code == 200, preview.text
    assert preview.json()["financed_emissions"] == pytest.approx(1.5)
    saved = _save(client, INSTANCE_A, draft, preview.json()["calculation_fingerprint"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["financed_emissions"] == pytest.approx(1.5)
    assert float(_parents(session)[0].financed_emissions) == pytest.approx(1.5)


def test_03_tranche_specific_save(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _tranche_specific_draft()
    _put(client, INSTANCE_B, draft)
    preview = _calc(client, INSTANCE_B, draft)
    assert preview.status_code == 200, preview.text
    assert preview.json()["financed_emissions"] == pytest.approx(1.0)
    saved = _save(client, INSTANCE_B, draft, preview.json()["calculation_fingerprint"])
    assert saved.status_code == 200, saved.text
    assert float(_parents(session)[0].financed_emissions) == pytest.approx(1.0)


def test_04_repeat_save_no_duplicate(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft).json()
    first = _save(client, INSTANCE_A, draft, preview["calculation_fingerprint"])
    second = _save(client, INSTANCE_A, draft, preview["calculation_fingerprint"])
    assert first.status_code == 200
    assert second.status_code == 200
    assert len(_parents(session)) == 1
    assert first.json()["reportable_record_id"] == second.json()["reportable_record_id"]


def test_05_replace_after_recalculate(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft).json()
    _save(client, INSTANCE_A, draft, preview["calculation_fingerprint"])
    assert float(_parents(session)[0].financed_emissions) == pytest.approx(1.0)

    edited = _calcable_draft()
    edited["holdings"][0]["bankOutstandingInvestment"] = 20
    _put(client, INSTANCE_A, edited)
    preview2 = _calc(client, INSTANCE_A, draft=edited).json()
    assert preview2["financed_emissions"] == pytest.approx(2.0)
    saved = _save(client, INSTANCE_A, edited, preview2["calculation_fingerprint"])
    assert saved.status_code == 200
    assert len(_parents(session)) == 1
    assert float(_parents(session)[0].financed_emissions) == pytest.approx(2.0)


def test_06_stale_fingerprint_rejected(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft).json()
    blocked = _save(client, INSTANCE_A, draft, "deadbeef" * 8)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "SSP_STALE_CALCULATION"
    assert _parents(session) == []
    # Sanity: fingerprint function is stable for same payload
    assert calculation_fingerprint(preview) == preview["calculation_fingerprint"]


def test_07_pop_rejected(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _pop_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft)
    assert preview.status_code == 200
    body = preview.json()
    assert body.get("pool_of_pools")
    blocked = _save(client, INSTANCE_A, draft, body["calculation_fingerprint"])
    assert blocked.status_code == 422
    assert blocked.json()["detail"]["code"] == "SSP_POP_NOT_REPORTABLE"
    assert _parents(session) == []


def test_08_master_trust_rejected(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    draft["deal"]["structureType"] = "master-trust"
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft)
    assert preview.json()["status"] == "unsupported"
    blocked = _save(
        client,
        INSTANCE_A,
        draft,
        preview.json().get("calculation_fingerprint") or "x",
    )
    assert blocked.status_code in (409, 422)
    assert _parents(session) == []


def test_09_org_isolation(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client_a = _client(session, ORG_ID)
    draft = _calcable_draft()
    _put(client_a, INSTANCE_A, draft)
    preview = _calc(client_a, INSTANCE_A, draft).json()
    _save(client_a, INSTANCE_A, draft, preview["calculation_fingerprint"])
    assert len(_parents(session)) == 1

    client_b = _client(session, OTHER_ORG_ID)
    missing = client_b.get(f"/api/v1/ssp/drafts/by-instance/{INSTANCE_A}")
    assert missing.status_code == 404
    listed = client_b.get("/api/v1/financed-emissions")
    assert listed.status_code == 200
    assert listed.json() == []


def test_10_generic_financed_emissions_still_blocks_ssp_formula():
    session = SspMemorySession()
    client = _client(session)
    blocked = client.post(
        "/api/v1/financed-emissions",
        json={
            "calc_kind": "finance",
            "formula_id": "ssp-lookthrough",
            "inputs": {"financing_instance_id": INSTANCE_A, "reporting_year": "2024"},
            "results": {},
            "financed_emissions": 1,
        },
    )
    assert blocked.status_code == 400


def test_11_two_holdings_are_separate_parents(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    d1 = _calcable_draft(financingInstanceId=INSTANCE_A)
    d2 = _calcable_draft(financingInstanceId=INSTANCE_B)
    d2["holdings"][0]["financingInstanceId"] = INSTANCE_B
    d2["holdings"][0]["bankOutstandingInvestment"] = 20
    _put(client, INSTANCE_A, d1)
    _put(client, INSTANCE_B, d2)
    p1 = _calc(client, INSTANCE_A, d1).json()
    p2 = _calc(client, INSTANCE_B, d2).json()
    _save(client, INSTANCE_A, d1, p1["calculation_fingerprint"])
    _save(client, INSTANCE_B, d2, p2["calculation_fingerprint"])
    assert len(_parents(session)) == 2
    selected, total = _dashboard_total(session)
    assert len(selected) == 2
    assert total == pytest.approx(3.0)


def test_12_category15_selector_keeps_ssp_with_aggregate(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft).json()
    _save(client, INSTANCE_A, draft, preview["calculation_fingerprint"])

    # Simulate a counterparty aggregate already in portfolio
    session.add(
        FinancedEmission(
            id=uuid.uuid4(),
            organization_id=ORG_ID,
            user_id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
            counterparty_id=COUNTERPARTY_ID,
            calc_kind="finance",
            formula_id="aggregate",
            formula_name="Aggregate",
            inputs={"reporting_year": "2024"},
            results={},
            financed_emissions=50,
            status="completed",
        )
    )
    session.commit()
    selected, total = _dashboard_total(session)
    formulas = {row.formula_id for row in selected}
    assert "aggregate" in formulas
    assert "ssp-lookthrough" in formulas
    assert total == pytest.approx(51.0)
