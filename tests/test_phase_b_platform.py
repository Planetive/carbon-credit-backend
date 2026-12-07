"""Phase B platform controls. In-memory only. Never opens DATABASE_URL."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_models import Profile, User, UserOrganization
from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.factor_library_models import FactorLibraryEntry
from fastapi_app.ghg_models import EmissionActivity, EmissionAssessment
from fastapi_app.platform.routers import router as platform_router
from fastapi_app.auth_security import create_access_token
from fastapi_app.platform.tenancy.models import (
    OrganizationIndustry,
    OrganizationModuleGrant,
    OrganizationProfile,
    PlatformAdminEvent,
    PlatformAdministrator,
)
from fastapi_app.routers import calc as calc_routes
from fastapi_app.routers import calc_extended as extended_routes
from fastapi_app.routers import emission_activities as activity_routes
from fastapi_app.routers import factor_library as library_routes
from fastapi_app.routers import financed_emissions as financed_routes
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import (
    ORG_A,
    ORG_B,
    USER_A,
    _activity,
    _assessment,
    _library_entry,
    _user,
)
from tests.test_uop_drafts import UopMemorySession

FACILITY_B = uuid.UUID("eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")


def _ctx(org_id, role="admin", user_id=USER_A) -> OrgContext:
    return OrgContext(user=_user(user_id), organization_id=org_id, role=role)


def _api(session, org_id, role="admin"):
    app = FastAPI()
    app.include_router(activity_routes.router, prefix="/api/v1")
    app.include_router(platform_router, prefix="/api/v1")
    app.include_router(calc_routes.router, prefix="/api/v1")
    app.include_router(extended_routes.router, prefix="/api/v1")
    app.include_router(financed_routes.router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id, role)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _enforce(session, org_id, *module_codes):
    session.add(
        OrganizationProfile(
            organization_id=org_id,
            customer_type="corporate_operator",
            access_mode="enforced",
            countries=["PK"],
            configuration={"reporting_year": 2026},
        )
    )
    for code in module_codes:
        session.add(
            OrganizationModuleGrant(
                organization_id=org_id,
                module_code=code,
                enabled=True,
                review_note="synthetic",
            )
        )


def _post_activity(client, assessment_id, **overrides):
    payload = {
        "assessment_id": str(assessment_id),
        "scope": 1,
        "category": "imported",
        "method": "activity_data",
        "quantity": "10",
        "unit": "kg",
        "emissions_tco2e": "4",
    }
    payload.update(overrides)
    return client.post("/api/v1/emission-activities", json=payload)


def test_legacy_mode_keeps_active_modules_without_a_grant():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    session.add(assessment)
    client = _api(session, ORG_A)
    created = _post_activity(client, assessment.id)
    assert created.status_code == 201
    body = created.json()
    assert body["raw"]["result_authority"] == "client_supplied_not_verified"
    assert body["raw"]["reportable"] is False
    capabilities = client.get("/api/v1/workspace/capabilities")
    assert capabilities.status_code == 200
    modules = {row["code"]: row for row in capabilities.json()["modules"]}
    assert capabilities.json()["access_mode"] == "legacy"
    assert modules["corporate_stationary"]["entitled"] is True
    assert modules["corporate_stationary"]["reporting_eligible"] is True
    assert modules["corporate_stationary"]["methods"][0]["reportable"] is True
    assert modules["pcaf_uop"]["entitled"] is True
    assert modules["pcaf_uop"]["reporting_eligible"] is False
    assert modules["pcaf_securitization"]["reporting_eligible"] is False
    assert all(method["reportable"] is False for method in modules["pcaf_uop"]["methods"])
    assert modules["corporate_legacy_import"]["methods"][0]["reportable"] is False
    assert modules["chem_pta_process"]["entitled"] is False
    assert modules["chem_pta_process"]["callable"] is False
    assert modules["purchased_cooling"]["status"] == "deferred"
    assert modules["market_based_electricity"]["callable"] is False
    assert modules["og_flaring_venting"]["status"] == "preview"


def test_enforced_mode_requires_an_explicit_grant_and_ignores_planned_grants():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    session.add(assessment)
    _enforce(session, ORG_A, "chem_pta_process")
    client = _api(session, ORG_A)
    missing = _post_activity(client, assessment.id)
    assert missing.status_code == 403
    session.add(
        OrganizationModuleGrant(
            organization_id=ORG_A,
            module_code="corporate_legacy_import",
            enabled=True,
            review_note="synthetic import",
        )
    )
    allowed = _post_activity(client, assessment.id)
    assert allowed.status_code == 201
    capabilities = client.get("/api/v1/modules").json()
    modules = {row["code"]: row for row in capabilities["modules"]}
    assert modules["chem_pta_process"]["grant_present"] is True
    assert modules["chem_pta_process"]["entitled"] is False
    assert modules["chem_pta_process"]["methods"] == []
    assert modules["corporate_legacy_import"]["entitled"] is True
    assert modules["corporate_stationary"]["entitled"] is False


def test_generic_endpoint_rejects_scientific_methods_and_client_verified_claims():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    session.add(assessment)
    client = _api(session, ORG_A)
    scientific = _post_activity(client, assessment.id, method="epa_stationary")
    assert scientific.status_code == 422
    unknown = _post_activity(client, assessment.id, method="pta_process_v1")
    assert unknown.status_code == 422
    assert session.tables[EmissionActivity] == []


def test_viewer_cannot_write_unless_the_membership_permission_says_so():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    session.add(assessment)
    denied = _post_activity(_api(session, ORG_A, role="viewer"), assessment.id)
    assert denied.status_code == 403
    session.add(
        UserOrganization(
            id=uuid.uuid4(),
            user_id=USER_A,
            organization_id=ORG_A,
            role="viewer",
            status="active",
            permissions={"can_view": True, "can_edit_activities": True},
        )
    )
    allowed = _post_activity(_api(session, ORG_A, role="viewer"), assessment.id)
    assert allowed.status_code == 201


def test_identical_quantities_insert_twice_and_idempotency_keys_do_not():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    session.add(assessment)
    client = _api(session, ORG_A)
    first = _post_activity(client, assessment.id, quantity="10", unit="kg")
    second = _post_activity(client, assessment.id, quantity="10", unit="kg")
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]

    retry = _post_activity(
        client,
        assessment.id,
        idempotency_key="batch-1",
        quantity="3",
        unit="t",
    )
    again = _post_activity(
        client,
        assessment.id,
        idempotency_key="batch-1",
        quantity="3",
        unit="t",
    )
    conflict = _post_activity(
        client,
        assessment.id,
        idempotency_key="batch-1",
        quantity="8",
        unit="t",
    )
    payload_conflict = _post_activity(
        client,
        assessment.id,
        idempotency_key="batch-1",
        quantity="3",
        unit="t",
        emissions_tco2e="9",
    )
    assert retry.status_code == 201
    assert again.status_code == 200
    assert again.json()["id"] == retry.json()["id"]
    assert again.json()["emissions_tco2e"] == retry.json()["emissions_tco2e"]
    assert conflict.status_code == 409
    assert payload_conflict.status_code == 409
    keyed = [
        row
        for row in session.tables[EmissionActivity]
        if row.idempotency_key == "batch-1"
    ]
    assert len(keyed) == 1


def test_generic_endpoint_cannot_patch_or_delete_a_scientific_activity():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    scientific = _activity(ORG_A, assessment.id)
    session.add(assessment)
    session.add(scientific)
    client = _api(session, ORG_A)
    patched = client.patch(
        f"/api/v1/emission-activities/{scientific.id}",
        json={"emissions_tco2e": "99"},
    )
    deleted = client.delete(f"/api/v1/emission-activities/{scientific.id}")
    assert patched.status_code == 422
    assert deleted.status_code == 422
    assert scientific.emissions_tco2e == Decimal("1.5")


def test_facility_must_belong_to_the_activity_organization():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    session.add(assessment)
    from fastapi_app.platform.tenancy.models import Facility

    session.add(
        Facility(
            id=FACILITY_B,
            organization_id=ORG_B,
            name="Other plant",
            status="active",
        )
    )
    client = _api(session, ORG_A)
    response = _post_activity(client, assessment.id, facility_id=str(FACILITY_B))
    assert response.status_code == 404
    own = client.post(
        "/api/v1/facilities",
        json={"name": "Plant A", "country_code": "PK"},
    )
    assert own.status_code == 201
    saved = _post_activity(client, assessment.id, facility_id=own.json()["id"])
    assert saved.status_code == 201
    assert saved.json()["facility_id"] == own.json()["id"]
    viewer = _api(session, ORG_A, role="viewer")
    blocked = viewer.post("/api/v1/facilities", json={"name": "Nope"})
    assert blocked.status_code == 403


def test_multi_industry_profile_does_not_read_user_type():
    session = UopMemorySession()
    profile = Profile(
        id=uuid.uuid4(),
        user_id=USER_A,
        display_name="Synthetic",
        user_type="financial_institution",
        current_organization_id=ORG_A,
    )
    session.add(profile)
    client = _api(session, ORG_A)
    saved = client.put(
        "/api/v1/organization/profile",
        json={
            "customer_type": "mixed",
            "access_mode": "legacy",
            "countries": ["PK", "GB"],
            "configuration": {"inventory_boundary": "operational"},
        },
    )
    assert saved.status_code == 200
    assert profile.user_type == "financial_institution"
    industries = client.put(
        "/api/v1/organization/industries",
        json={
            "industries": [
                {"industry_code": "chemical_manufacturing", "is_primary": True},
                {"industry_code": "oil_and_gas", "is_primary": False},
            ]
        },
    )
    assert industries.status_code == 200
    codes = {row["industry_code"]: row["is_primary"] for row in industries.json()["industries"]}
    assert codes == {"chemical_manufacturing": True, "oil_and_gas": False}
    two_primary = client.put(
        "/api/v1/organization/industries",
        json={
            "industries": [
                {"industry_code": "chemical_manufacturing", "is_primary": True},
                {"industry_code": "agriculture", "is_primary": True},
            ]
        },
    )
    assert two_primary.status_code == 422
    unknown = client.put(
        "/api/v1/organization/industries",
        json={"industries": [{"industry_code": "utilities", "is_primary": True}]},
    )
    assert unknown.status_code == 422
    assert len(session.tables[OrganizationIndustry]) == 2
    viewer = _api(session, ORG_A, role="viewer")
    assert viewer.put(
        "/api/v1/organization/profile",
        json={"customer_type": "corporate_operator"},
    ).status_code == 403


def test_disabled_grant_and_calc_router_follow_enforced_mode():
    session = UopMemorySession()
    _enforce(session, ORG_A)
    session.add(
        OrganizationModuleGrant(
            organization_id=ORG_A,
            module_code="corporate_stationary",
            enabled=False,
            review_note="disabled",
        )
    )
    client = _api(session, ORG_A)
    blocked = client.post("/api/v1/calc/epa/stationary/records", json={})
    assert blocked.status_code == 403
    session.tables[OrganizationModuleGrant][-1].enabled = True
    reached = client.post("/api/v1/calc/epa/stationary/records", json={})
    assert reached.status_code == 422


def test_facilitated_create_needs_its_own_grant_in_enforced_mode():
    session = UopMemorySession()
    _enforce(session, ORG_A, "pcaf_financed")
    client = _api(session, ORG_A)
    response = client.post(
        "/api/v1/financed-emissions",
        json={"calc_kind": "facilitated", "inputs": {}, "results": {}},
    )
    assert response.status_code == 403


def test_private_factor_stays_hidden_from_another_organization():
    session = UopMemorySession()
    shared = _library_entry(None, status="approved")
    private_b = _library_entry(ORG_B, status="approved")
    session.add(shared)
    session.add(private_b)
    visible = {row.id for row in library_routes._visible_entries(session, _ctx(ORG_A))}
    assert shared.id in visible
    assert private_b.id not in visible
    assert isinstance(shared, FactorLibraryEntry)


def test_registry_industries_match_the_constraint_vocabulary():
    from fastapi_app.platform.modules.registry import INDUSTRY_CODES, MODULES

    allowed = set(INDUSTRY_CODES)
    for spec in MODULES.values():
        assert set(spec.industries).issubset(allowed)
        if spec.status != "active":
            assert spec.callable is False
            assert spec.reporting_eligible is False
        else:
            assert spec.reporting_eligible is any(method.reportable for method in spec.methods)


def test_every_calc_route_maps_to_exactly_one_module():
    from fastapi_app.platform.modules.route_modules import module_for_calc_path
    from fastapi_app.routers import calc as calc_routes
    from fastapi_app.routers import calc_extended as extended_routes

    for router in (calc_routes.router, extended_routes.router):
        for route in router.routes:
            path = getattr(route, "path", "")
            if not path:
                continue
            assert module_for_calc_path("/api/v1" + path), path


def test_stationary_grant_does_not_open_mobile_or_flaring():
    session = UopMemorySession()
    _enforce(session, ORG_A, "corporate_stationary")
    client = _api(session, ORG_A)
    mobile = client.post("/api/v1/calc/epa/mobile", json={})
    flaring = client.post("/api/v1/calc/ipcc/flaring", json={})
    stationary = client.post("/api/v1/calc/epa/stationary/records", json={})
    assert mobile.status_code == 403
    assert flaring.status_code == 403
    assert stationary.status_code == 422


def test_customer_cannot_change_access_mode_or_grant_a_module():
    session = UopMemorySession()
    session.add(
        OrganizationProfile(
            organization_id=ORG_A,
            customer_type="corporate_operator",
            access_mode="enforced",
            countries=[],
            configuration={},
        )
    )
    client = _api(session, ORG_A)
    saved = client.put(
        "/api/v1/organization/profile",
        json={
            "customer_type": "mixed",
            "access_mode": "legacy",
            "countries": ["PK"],
            "configuration": {"inventory_boundary": "operational"},
        },
    )
    assert saved.status_code == 200
    assert saved.json()["access_mode"] == "enforced"
    assert saved.json()["customer_type"] == "mixed"
    grant = client.put(
        f"/api/v1/platform/organizations/{ORG_A}/modules/corporate_stationary",
        json={"enabled": True, "review_note": "customer must not grant this"},
    )
    assert grant.status_code == 401


def test_platform_admin_can_set_access_and_a_single_grant(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "phase-b1-admin-key")
    monkeypatch.setattr(
        "fastapi_app.auth_security.JWT_SECRET", "phase-c1-unit-secret-value"
    )
    session = UopMemorySession()
    admin = _user(USER_A)
    session.add(admin)
    session.add(PlatformAdministrator(user_id=USER_A))
    app = FastAPI()
    app.include_router(platform_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: session
    client = TestClient(app)
    headers = {
        "X-Admin-Key": "phase-b1-admin-key",
        "Authorization": f"Bearer {create_access_token(USER_A, {'email': admin.email})}",
    }
    key_only = client.put(
        f"/api/v1/platform/organizations/{ORG_A}/access",
        headers={"X-Admin-Key": "phase-b1-admin-key"},
        json={
            "access_mode": "enforced",
            "customer_type": "financial_institution",
            "actor": "platform.reviewer",
            "review_note": "Opened by platform review",
        },
    )
    assert key_only.status_code == 401
    opened = client.put(
        f"/api/v1/platform/organizations/{ORG_A}/access",
        headers=headers,
        json={
            "access_mode": "enforced",
            "customer_type": "financial_institution",
            "actor": "platform.reviewer",
            "review_note": "Opened by platform review",
        },
    )
    assert opened.status_code == 200
    assert opened.json()["access_mode"] == "enforced"
    assert session.tables[PlatformAdminEvent][0].actor == str(USER_A)
    assert session.tables[PlatformAdminEvent][0].detail["administrator_email"] == admin.email
    granted = client.put(
        f"/api/v1/platform/organizations/{ORG_A}/modules/pcaf_financed",
        headers=headers,
        json={"enabled": True, "actor": "platform.reviewer", "review_note": "Reviewed financed emissions grant"},
    )
    assert granted.status_code == 200
    assert granted.json()["module_code"] == "pcaf_financed"
    unknown = client.put(
        f"/api/v1/platform/organizations/{ORG_A}/modules/not_a_module",
        headers=headers,
        json={"enabled": True, "actor": "platform.reviewer", "review_note": "Reviewed unknown module"},
    )
    assert unknown.status_code == 422


def test_new_organization_starts_enforced_without_module_grants():
    from fastapi_app.auth_org import get_current_org_context
    from fastapi_app.routers import organizations as org_routes

    session = UopMemorySession()
    app = FastAPI()
    app.include_router(org_routes.router, prefix="/api/v1")
    app.dependency_overrides[get_current_org_context] = lambda: _ctx(ORG_A)
    app.dependency_overrides[get_db] = lambda: session
    created = TestClient(app).post("/api/v1/organizations", json={"name": "New operator"})
    assert created.status_code == 201
    profiles = session.tables[OrganizationProfile]
    assert len(profiles) == 1
    assert profiles[0].access_mode == "enforced"
    assert profiles[0].customer_type == "corporate_operator"
    assert session.tables[OrganizationModuleGrant] == []


def test_facilitated_root_requires_authentication_and_the_module():
    from fastapi_app.main import app
    from fastapi_app.routers.deps import require_org_context as org_dependency

    body = {"formula_id": "missing-formula", "company_type": "listed", "inputs": {}}
    anonymous_finance = TestClient(app).post("/finance-emission", json=body)
    anonymous = TestClient(app).post("/facilitated-emission", json=body)
    assert anonymous_finance.status_code in (401, 403)
    assert anonymous.status_code in (401, 403)

    session = UopMemorySession()
    _enforce(session, ORG_A)
    app.dependency_overrides[org_dependency] = lambda: _ctx(ORG_A)
    app.dependency_overrides[get_db] = lambda: session
    try:
        blocked = TestClient(app).post("/facilitated-emission", json=body)
        assert blocked.status_code == 403
        session.add(
            OrganizationModuleGrant(
                organization_id=ORG_A,
                module_code="pcaf_facilitated",
                enabled=True,
                review_note="synthetic facilitated",
            )
        )
        reached = TestClient(app).post("/facilitated-emission", json=body)
        assert reached.status_code == 400
        assert reached.headers.get("x-result-authority") == "preview-not-reportable"
    finally:
        app.dependency_overrides.clear()
