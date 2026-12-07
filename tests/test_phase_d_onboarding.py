"""Phase D onboarding. In-memory only. Answers never create grants."""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.platform.modules.registry import MODULES
from fastapi_app.platform.onboarding.recommend import build_recommendation
from fastapi_app.platform.routers import router as platform_router
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Organization
from fastapi_app.routers import calc as calc_routes
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_uop_drafts import UopMemorySession

ORG = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")


class _Capability:
    def __init__(self, spec, entitled: bool):
        self.code = spec.code
        self.name = spec.name
        self.description = spec.description
        self.status = spec.status
        self.industries = spec.industries
        self.methods = spec.methods
        self.entitled = entitled and spec.status == "active"
        self.callable = self.entitled
        self.reporting_eligible = bool(self.entitled and spec.reporting_eligible)


def _modules(*entitled: str):
    granted = set(entitled)
    return [_Capability(spec, spec.code in granted) for spec in MODULES.values()]


def _codes(items):
    return {item["module_code"] for item in items}


def test_bank_recommends_portfolio_without_authorizing_it():
    result = build_recommendation(
        {
            "customer_type": "financial_institution",
            "primary_industry": "financial_services",
            "secondary_industries": [],
            "buy_electricity": "yes",
            "lend": "yes",
            "facilitate": "no",
            "burn_fuel": "no",
        },
        _modules(),
    )
    recommended = _codes(result["recommended"])
    assert "pcaf_financed" in recommended
    assert "corporate_electricity" in recommended
    assert "pcaf_facilitated" not in recommended
    assert "chem_pta_process" not in recommended
    assert result["authorized"] == []
    financed = next(item for item in result["recommended"] if item["module_code"] == "pcaf_financed")
    assert financed["authorized"] is False
    assert financed["availability_label"] == "Suggested"


def test_oil_and_gas_flaring_stays_unavailable():
    result = build_recommendation(
        {
            "customer_type": "corporate_operator",
            "primary_industry": "oil_and_gas",
            "secondary_industries": [],
            "burn_fuel": "yes",
            "flare": "yes",
            "wastewater": "unknown",
        },
        _modules("corporate_stationary"),
    )
    flaring = next(item for item in result["recommended"] if item["module_code"] == "og_flaring_venting")
    assert flaring["availability_label"] == "Not available yet"
    assert flaring["callable"] is False
    assert flaring["uncertain"] is False
    wastewater = next(item for item in result["recommended"] if item["module_code"] == "shared_wastewater")
    assert wastewater["uncertain"] is True
    assert wastewater["authorized"] is False
    assert "corporate_stationary" in _codes(result["authorized"])
    assert "epa_stationary" in {row["method_id"] for row in result["reportable_methods"]}


def test_chemical_manufacturer_does_not_enable_pta():
    result = build_recommendation(
        {
            "customer_type": "corporate_operator",
            "primary_industry": "chemical_manufacturing",
            "secondary_industries": [],
            "burn_fuel": "yes",
            "pta": "yes",
            "wastewater": "yes",
            "sf6": "no",
            "lend": "no",
        },
        _modules(),
    )
    recommended = _codes(result["recommended"])
    assert "corporate_stationary" in recommended
    assert "chem_pta_process" in recommended
    assert "shared_wastewater" in recommended
    assert "shared_sf6" not in recommended
    assert "pcaf_financed" not in recommended
    pta = next(item for item in result["recommended"] if item["module_code"] == "chem_pta_process")
    assert pta["status"] == "planned"
    assert pta["callable"] is False
    assert result["available_methods"] == []


def test_technology_company_hides_process_questions():
    result = build_recommendation(
        {
            "customer_type": "corporate_operator",
            "primary_industry": "technology",
            "secondary_industries": [],
            "buy_electricity": "yes",
            "burn_fuel": "not_applicable",
        },
        _modules(),
    )
    assert _codes(result["recommended"]) == {"corporate_electricity"}
    assert "shared_sf6" not in _codes(result["unsupported"])
    assert "market_based_electricity" in _codes(result["unsupported"])
    assert "purchased_cooling" in _codes(result["unsupported"])


def test_agriculture_marks_farming_as_planned():
    result = build_recommendation(
        {
            "customer_type": "corporate_operator",
            "primary_industry": "agriculture",
            "secondary_industries": [],
            "farming": "yes",
            "buy_electricity": "unknown",
        },
        _modules(),
    )
    recommended = _codes(result["recommended"])
    assert {"ag_fertilizer", "ag_soil", "ag_livestock", "corporate_electricity"} <= recommended
    fertilizer = next(item for item in result["recommended"] if item["module_code"] == "ag_fertilizer")
    assert fertilizer["availability_label"] == "Not available yet"
    electricity = next(item for item in result["recommended"] if item["module_code"] == "corporate_electricity")
    assert electricity["uncertain"] is True
    assert electricity["authorized"] is False


def test_mixed_group_keeps_finance_and_process_separate():
    result = build_recommendation(
        {
            "customer_type": "mixed",
            "primary_industry": "financial_services",
            "secondary_industries": ["chemical_manufacturing"],
            "lend": "yes",
            "pta": "yes",
            "burn_fuel": "yes",
        },
        _modules("pcaf_financed"),
    )
    assert "pcaf_financed" in _codes(result["authorized"])
    assert "chem_pta_process" in _codes(result["recommended"])
    pta = next(item for item in result["recommended"] if item["module_code"] == "chem_pta_process")
    assert pta["authorized"] is False
    assert "finance" in {row["method_id"] for row in result["reportable_methods"]}
    assert "uop-separate-lookthrough" not in {row["method_id"] for row in result["reportable_methods"]}


def _api(session, role="admin"):
    app = FastAPI()
    app.include_router(platform_router, prefix="/api/v1")
    app.include_router(calc_routes.router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: OrgContext(
        user=_user(USER_A),
        organization_id=ORG,
        role=role,
    )
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _session():
    session = UopMemorySession()
    session.add(Organization(id=ORG, name="Synthetic Chemical"))
    session.add(
        OrganizationProfile(
            organization_id=ORG,
            customer_type="corporate_operator",
            access_mode="enforced",
            countries=[],
            configuration={},
        )
    )
    return session


def test_saved_answers_do_not_grant_a_module_and_a_viewer_inherits_them():
    session = _session()
    admin = _api(session)
    industries = admin.get("/api/v1/industries")
    assert industries.status_code == 200
    assert "chemical_manufacturing" in {row["code"] for row in industries.json()}
    saved = admin.put(
        "/api/v1/organization/onboarding",
        json={
            "confirm_legal_name": True,
            "answers": {
                "customer_type": "corporate_operator",
                "legal_name": "Synthetic Chemical Ltd",
                "countries": ["pk"],
                "primary_industry": "chemical_manufacturing",
                "secondary_industries": [],
                "site_count": "by_site",
                "facilities": [{"name": "Plant 1", "country_code": "pk"}],
                "objectives": ["inventory"],
                "burn_fuel": "yes",
                "pta": "yes",
            },
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["status"] == "in_progress"
    assert body["resume_section"] == "activities"
    assert body["answers"]["countries"] == ["PK"]
    assert session.tables[OrganizationModuleGrant] == []
    profile = session.tables[OrganizationProfile][0]
    assert profile.access_mode == "enforced"
    assert profile.customer_type == "corporate_operator"
    assert session.tables[Organization][0].name == "Synthetic Chemical Ltd"
    blocked = admin.post("/api/v1/calc/uk/refrigerant", json={"quantity": 2, "factor": 3})
    assert blocked.status_code == 403
    viewer = _api(session, role="viewer")
    inherited = viewer.get("/api/v1/organization/onboarding")
    assert inherited.status_code == 200
    assert inherited.json()["answers"]["pta"] == "yes"
    denied = viewer.put(
        "/api/v1/organization/onboarding",
        json={"answers": {"burn_fuel": "no"}},
    )
    assert denied.status_code == 403
    activities = next(section for section in body["sections"] if section["code"] == "activities")
    prompts = {question["code"] for question in activities["questions"]}
    assert "pta" in prompts
    assert "lend" not in prompts
    assert "flare" not in prompts
