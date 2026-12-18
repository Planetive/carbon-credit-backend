"""PGT.7 reporting and export authorization / reconciliation checks."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.db import get_db
from fastapi_app.pgt.router import router as pgt_router
from fastapi_app.routers.deps import require_org_context
from tests.test_pgt_6_portfolio_analytics import (
    ORG_A,
    ORG_B,
    PGT,
    USER_A,
    _activity,
    _assessment,
    _client,
    _ctx,
    _facility,
    _proposal,
    _ready,
    _snap,
)
from tests.test_phase_a_tenant_isolation import _user
from tests.test_uop_drafts import UopMemorySession


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    monkeypatch.setenv("PGT_CLASSIFICATION_ENABLED", "1")
    db = UopMemorySession()
    _ready(db)
    return db, _client(db)


def test_portfolio_report_and_exports_match_overview(env):
    db, client = env
    facility = _facility(db, instance="rep-1")
    _snap(db, facility, outstanding="1000.00")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")
    _proposal(db, assessment, activity, outcome="green_aligned")

    params = {"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"}
    overview = client.get(f"{PGT}/portfolio/overview", params=params).json()
    report = client.get(f"{PGT}/portfolio/report", params=params).json()
    assert report["label"] == "Local Pilot — Not Reportable"
    assert report["reportable"] is False
    assert report["official"] is False
    assert report["financing"]["total"] == overview["financing"]["total"]
    assert report["classification_local_pilot"]["approved_green"] == overview["classification_local_pilot"]["approved_green"]
    assert report["financing_reconciliation"]["balanced"] is True
    assert report["methodology_and_boundary"]["official_template_invented"] is False

    pdf = client.get(f"{PGT}/portfolio/report/export", params={**params, "format": "pdf"})
    xlsx = client.get(f"{PGT}/portfolio/report/export", params={**params, "format": "xlsx"})
    assert pdf.status_code == 200
    assert xlsx.status_code == 200
    assert pdf.headers["content-type"].startswith("application/pdf")
    assert "spreadsheetml" in xlsx.headers["content-type"]
    assert pdf.content[:4] == b"%PDF"
    assert xlsx.content[:2] == b"PK"


def test_assessment_report_export_tenant_isolation(env):
    db, client = env
    facility = _facility(db, instance="rep-assess")
    _snap(db, facility, outstanding="50.00")
    assessment = _assessment(db, facility)
    activity = _activity(db, assessment, "E1", role="whole_facility")
    _proposal(db, assessment, activity, outcome="green_aligned")

    report = client.get(f"{PGT}/assessments/{assessment.id}/report")
    assert report.status_code == 200
    body = report.json()
    assert body["label"] == "Local Pilot — Not Reportable"
    assert body["borrower_and_financing"]["assessment_id"] == str(assessment.id)

    pdf = client.get(f"{PGT}/assessments/{assessment.id}/report/export", params={"format": "pdf"})
    assert pdf.status_code == 200
    assert pdf.content[:4] == b"%PDF"

    # Foreign org cannot read the assessment report.
    app = FastAPI()
    app.include_router(pgt_router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(ORG_B, role="admin", user_id=USER_A)
    app.dependency_overrides[get_db] = lambda: db
    foreign = TestClient(app)
    denied = foreign.get(f"{PGT}/assessments/{assessment.id}/report")
    assert denied.status_code in {403, 404}


def test_currency_and_year_filtering_on_report(env):
    db, client = env
    pkr = _facility(db, instance="pkr-y")
    usd = _facility(db, instance="usd-y")
    _snap(db, pkr, outstanding="100.00", year=2025)
    _snap(db, usd, outstanding="200.00", currency="USD", year=2025)
    _snap(db, pkr, outstanding="9.00", year=2024)
    a = _assessment(db, pkr, year=2025)
    _proposal(db, a, _activity(db, a, "E1", role="whole_facility"), outcome="green_aligned")

    pkr_body = client.get(
        f"{PGT}/portfolio/report",
        params={"reporting_year": 2025, "currency": "PKR", "amount_basis": "outstanding_financing"},
    ).json()
    usd_body = client.get(
        f"{PGT}/portfolio/report",
        params={"reporting_year": 2025, "currency": "USD", "amount_basis": "outstanding_financing"},
    ).json()
    assert pkr_body["financing"]["total"] == "100.00"
    assert usd_body["financing"]["total"] == "200.00"
    assert pkr_body["classification_local_pilot"]["approved_green"] == "100.00"
    assert usd_body["classification_local_pilot"]["approved_green"] in {"0.00", None} or Decimal(
        usd_body["classification_local_pilot"]["approved_green"] or "0"
    ) == Decimal("0")
