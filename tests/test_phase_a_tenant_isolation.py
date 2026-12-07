"""Phase A tenant-isolation checks. In-memory only. Never opens DATABASE_URL.

These tests use synthetic organizations. Cross-organization, factor, and
self-edited user_type cases stay here. Viewer writes, unregistered methods,
and inactive memberships now expect the Phase B controls.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_models import Profile, User, UserOrganization
from fastapi_app.auth_org import OrgContext, resolve_org_for_user
from fastapi_app.db import get_db
from fastapi_app.factor_library_models import FactorLibraryEntry
from fastapi_app.ghg_models import EmissionActivity, EmissionAssessment, FinancedEmission
from fastapi_app.routers import calc as calc_routes
from fastapi_app.routers import emission_activities as activity_routes
from fastapi_app.routers import emission_assessments as assessment_routes
from fastapi_app.routers import factor_library as library_routes
from fastapi_app.routers import financed_emissions as financed_routes
from fastapi_app.routers import profiles as profile_routes
from fastapi_app.routers.deps import get_current_org_context, require_org_context
from tests.test_uop_drafts import MemoryQuery, UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
USER_A = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
OTHER_USER = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")


def _user(user_id=USER_A) -> User:
    return User(id=user_id, email="synthetic@example.com", password_hash="x")


def _ctx(org_id, role: str = "admin", user_id=USER_A) -> OrgContext:
    return OrgContext(user=_user(user_id), organization_id=org_id, role=role)


class _ProfileColumnQuery:
    def __init__(self, session: UopMemorySession):
        self.session = session
        self.user_id = None

    def filter(self, *clauses):
        for clause in clauses:
            right = getattr(clause, "right", None)
            self.user_id = getattr(right, "value", right)
        return self

    def scalar(self):
        for profile in self.session.tables[Profile]:
            if profile.user_id == self.user_id:
                return profile.current_organization_id
        return None


class ResolveSession(UopMemorySession):
    """Supports the column query used by resolve_org_for_user."""

    def query(self, model):
        key = getattr(model, "key", None)
        if key == "current_organization_id":
            return _ProfileColumnQuery(self)
        return MemoryQuery(self, model)


def _api(session, org_id, role="admin", *, include_profile=False):
    app = FastAPI()
    app.include_router(activity_routes.router, prefix="/api/v1")
    app.include_router(assessment_routes.router, prefix="/api/v1")
    app.include_router(financed_routes.router, prefix="/api/v1")
    app.include_router(library_routes.router, prefix="/api/v1")
    if include_profile:
        app.include_router(profile_routes.router, prefix="/api/v1")
        app.dependency_overrides[get_current_org_context] = lambda: _ctx(org_id, role)
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id, role)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _assessment(org_id) -> EmissionAssessment:
    now = datetime.now(timezone.utc)
    return EmissionAssessment(
        id=uuid.uuid4(),
        organization_id=org_id,
        user_id=USER_A,
        framework="epa",
        reporting_period="2026",
        status="draft",
        totals={},
        created_at=now,
        updated_at=now,
    )


def _activity(org_id, assessment_id, category="stationary") -> EmissionActivity:
    now = datetime.now(timezone.utc)
    return EmissionActivity(
        id=uuid.uuid4(),
        assessment_id=assessment_id,
        organization_id=org_id,
        user_id=USER_A,
        scope=1,
        category=category,
        method="epa_stationary",
        emissions_tco2e=Decimal("1.5"),
        raw={"synthetic": True},
        legacy_source="api",
        created_at=now,
        updated_at=now,
    )


def _financed(org_id) -> FinancedEmission:
    now = datetime.now(timezone.utc)
    return FinancedEmission(
        id=uuid.uuid4(),
        organization_id=org_id,
        user_id=USER_A,
        calc_kind="finance",
        inputs={},
        results={},
        financed_emissions=Decimal("3"),
        status="completed",
        created_at=now,
        updated_at=now,
    )


def _library_entry(org_id, status="approved") -> FactorLibraryEntry:
    return FactorLibraryEntry(
        id=uuid.uuid4(),
        publication_id=uuid.uuid4(),
        category="purchased_electricity",
        library_class="physical",
        geography="Synthetic",
        sector_or_activity="electricity",
        activity_key="electricity",
        factor_value=Decimal("0.5"),
        numerator_unit="kg CO2e",
        denominator_unit="kWh",
        unit="kg CO2e/kWh",
        applicable_year=2026,
        publication_year=2026,
        gas="CO2e",
        source_organization="synthetic",
        status=status,
        organization_id=org_id,
    )


def test_activity_list_get_and_write_stay_inside_the_callers_organization():
    session = UopMemorySession()
    assessment_a = _assessment(ORG_A)
    assessment_b = _assessment(ORG_B)
    activity_b = _activity(ORG_B, assessment_b.id, category="private-b")
    session.add(assessment_a)
    session.add(assessment_b)
    session.add(_activity(ORG_A, assessment_a.id, category="visible-a"))
    session.add(activity_b)
    client = _api(session, ORG_A)

    listed = client.get("/api/v1/emission-activities")
    assert listed.status_code == 200
    categories = [row["category"] for row in listed.json()]
    assert categories == ["visible-a"]

    missing = client.get(f"/api/v1/emission-activities/{activity_b.id}")
    assert missing.status_code == 404
    blocked = client.patch(
        f"/api/v1/emission-activities/{activity_b.id}",
        json={"category": "tampered"},
    )
    assert blocked.status_code == 404
    deleted = client.delete(f"/api/v1/emission-activities/{activity_b.id}")
    assert deleted.status_code == 404
    assert activity_b.category == "private-b"

    cross_create = client.post(
        "/api/v1/emission-activities",
        json={
            "assessment_id": str(assessment_b.id),
            "scope": 1,
            "category": "should-not-save",
            "method": "pta_process_v1",
        },
    )
    assert cross_create.status_code == 404


def test_assessment_and_financed_lists_exclude_the_other_organization():
    session = UopMemorySession()
    session.add(_assessment(ORG_A))
    session.add(_assessment(ORG_B))
    session.add(_financed(ORG_A))
    session.add(_financed(ORG_B))
    client = _api(session, ORG_A)

    assessments = client.get("/api/v1/emission-assessments")
    financed = client.get("/api/v1/financed-emissions")
    assert assessments.status_code == 200
    assert financed.status_code == 200
    assert len(assessments.json()) == 1
    assert assessments.json()[0]["organization_id"] == str(ORG_A)
    assert len(financed.json()) == 1
    assert financed.json()[0]["organization_id"] == str(ORG_A)


def test_viewer_writes_are_rejected_and_unregistered_methods_are_rejected():
    session = UopMemorySession()
    assessment = _assessment(ORG_A)
    session.add(assessment)
    viewer = _api(session, ORG_A, role="viewer")
    denied = viewer.post(
        "/api/v1/emission-activities",
        json={
            "assessment_id": str(assessment.id),
            "scope": 1,
            "category": "process",
            "method": "activity_data",
        },
    )
    assert denied.status_code == 403

    admin = _api(session, ORG_A, role="admin")
    unregistered = admin.post(
        "/api/v1/emission-activities",
        json={
            "assessment_id": str(assessment.id),
            "scope": 1,
            "category": "process",
            "method": "pta_process_v1",
        },
    )
    assert unregistered.status_code == 422
    assert session.tables[EmissionActivity] == []


def test_calc_routes_require_membership_and_do_not_declare_a_role_check():
    names = set()
    for route in list(calc_routes.router.routes) + list(activity_routes.router.routes):
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        for dep in dependant.dependencies:
            names.add(getattr(dep.call, "__name__", ""))
    assert "require_org_context" in names
    assert "require_org_admin" not in names


def test_private_factor_is_hidden_and_cannot_be_approved_by_another_organization():
    session = UopMemorySession()
    shared = _library_entry(None, status="approved")
    private_b = _library_entry(ORG_B, status="approved")
    pending_b = _library_entry(ORG_B, status="pending_review")
    session.add(shared)
    session.add(private_b)
    session.add(pending_b)

    visible = library_routes._visible_entries(session, _ctx(ORG_A))
    visible_ids = {row.id for row in visible}
    assert shared.id in visible_ids
    assert private_b.id not in visible_ids
    assert pending_b.id not in visible_ids

    original = library_routes.table_exists
    library_routes.table_exists = lambda *args, **kwargs: True
    try:
        client = _api(session, ORG_A, role="admin")
        response = client.post(
            f"/api/v1/factor-library/{pending_b.id}/approve",
            json={"notes": "no"},
        )
    finally:
        library_routes.table_exists = original
    assert response.status_code == 403
    assert pending_b.status == "pending_review"


def test_organization_switch_rejects_a_non_member_and_allows_a_member():
    session = ResolveSession()
    profile = Profile(
        id=uuid.uuid4(),
        user_id=USER_A,
        display_name="Synthetic",
        user_type="corporate",
        current_organization_id=ORG_A,
    )
    session.add(profile)
    session.add(
        UserOrganization(
            id=uuid.uuid4(),
            user_id=USER_A,
            organization_id=ORG_A,
            role="admin",
            status="active",
        )
    )
    client = _api(session, ORG_A, include_profile=True)

    denied = client.patch(
        "/api/v1/me/profile",
        json={"current_organization_id": str(ORG_B)},
    )
    assert denied.status_code == 403
    assert profile.current_organization_id == ORG_A

    session.add(
        UserOrganization(
            id=uuid.uuid4(),
            user_id=USER_A,
            organization_id=ORG_B,
            role="viewer",
            status="active",
        )
    )
    allowed = client.patch(
        "/api/v1/me/profile",
        json={"current_organization_id": str(ORG_B)},
    )
    assert allowed.status_code == 200
    assert allowed.json()["current_organization_id"] == str(ORG_B)
    assert profile.current_organization_id == ORG_B


def test_inactive_membership_does_not_resolve_as_the_current_organization():
    session = ResolveSession()
    session.add(
        Profile(
            id=uuid.uuid4(),
            user_id=USER_A,
            display_name="Synthetic",
            current_organization_id=ORG_B,
        )
    )
    session.add(
        UserOrganization(
            id=uuid.uuid4(),
            user_id=USER_A,
            organization_id=ORG_B,
            role="viewer",
            status="inactive",
        )
    )
    org_id, role = resolve_org_for_user(session, USER_A)
    assert org_id is None
    assert role is None


def test_user_type_cannot_become_an_industry_and_can_still_be_self_edited():
    session = ResolveSession()
    profile = Profile(
        id=uuid.uuid4(),
        user_id=USER_A,
        display_name="Synthetic",
        user_type="corporate",
        current_organization_id=ORG_A,
    )
    session.add(profile)
    session.add(
        UserOrganization(
            id=uuid.uuid4(),
            user_id=USER_A,
            organization_id=ORG_A,
            role="viewer",
            status="active",
        )
    )
    client = _api(session, ORG_A, role="viewer", include_profile=True)
    rejected = client.patch(
        "/api/v1/me/profile",
        json={"user_type": "chemical_manufacturing"},
    )
    assert rejected.status_code == 422
    flipped = client.patch(
        "/api/v1/me/profile",
        json={"user_type": "financial_institution"},
    )
    assert flipped.status_code == 200
    assert profile.user_type == "financial_institution"
