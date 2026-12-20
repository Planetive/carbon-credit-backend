"""Phase C.1 checks on disposable PostgreSQL as rethink_app. Never production."""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import sessionmaker

import fastapi_app.auth_models  # noqa: F401
import fastapi_app.factor_library_models  # noqa: F401
import fastapi_app.factor_models  # noqa: F401
import fastapi_app.ghg_models  # noqa: F401
import fastapi_app.platform.tenancy.models  # noqa: F401
import fastapi_app.portfolio_models  # noqa: F401
import fastapi_app.ssp_models  # noqa: F401
import fastapi_app.uop_models  # noqa: F401
from fastapi_app.auth_routes import router as auth_router
from fastapi_app.db import Base, bind_request_context, get_db, install_tenant_guards
from fastapi_app.platform.routers import router as platform_router
from fastapi_app.routers import calc as calc_routes
from fastapi_app.routers import emission_activities as activity_routes
from fastapi_app.routers import emission_assessments as assessment_routes
from fastapi_app.routers import invitations as invitation_routes
from fastapi_app.routers import org_invitations as org_invitation_routes
from fastapi_app.routers import organizations as organization_routes
from fastapi_app.routers import profiles as profile_routes
from tests.pg_isolated import (
    apply_sql_file,
    is_isolated_url,
    is_production_url,
    make_engine,
    start_isolated_postgres,
)

BACKEND = Path(__file__).resolve().parents[1]
MIGRATIONS = BACKEND / "db" / "migrations"
ORG_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
ORG_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
USER_SOLE = uuid.UUID("33333333-3333-3333-3333-333333333333")
USER_SPLIT = uuid.UUID("44444444-4444-4444-4444-444444444444")
USER_VIEWER = uuid.UUID("55555555-5555-5555-5555-555555555555")
APP_PASSWORD = "phase_c1_only"
ADMIN_SECRET = "phase-c1-admin-key"


def _database_url(url: str, database: str, user: str | None = None, password: str | None = None) -> str:
    parsed = urlparse(url)
    hostname = parsed.hostname or "127.0.0.1"
    port = f":{parsed.port}" if parsed.port else ""
    auth = parsed.netloc.rsplit("@", 1)[0]
    if user is not None:
        auth = f"{user}:{password or ''}"
    return urlunparse(parsed._replace(netloc=f"{auth}@{hostname}{port}", path=f"/{database}"))


def _app(session_factory):
    application = FastAPI()
    application.include_router(auth_router, prefix="/auth")
    application.include_router(profile_routes.router, prefix="/api/v1")
    application.include_router(organization_routes.router, prefix="/api/v1")
    application.include_router(org_invitation_routes.router, prefix="/api/v1")
    application.include_router(invitation_routes.router, prefix="/api/v1")
    application.include_router(assessment_routes.router, prefix="/api/v1")
    application.include_router(activity_routes.router, prefix="/api/v1")
    application.include_router(calc_routes.router, prefix="/api/v1")
    application.include_router(platform_router, prefix="/api/v1")

    def _db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    application.dependency_overrides[get_db] = _db
    return application


@pytest.fixture(scope="module")
def phase_c1():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    phase_url = _database_url(url, "rethink_phase_c1")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = 'rethink_phase_c1' AND pid <> pg_backend_pid()
                    """
                )
            )
            conn.execute(text("DROP DATABASE IF EXISTS rethink_phase_c1"))
            conn.execute(text("CREATE DATABASE rethink_phase_c1"))
        owner = make_engine(phase_url)
        with owner.begin() as conn:
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS app"))
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS ref"))
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS public"))
        Base.metadata.create_all(
            owner,
            tables=[table for table in Base.metadata.sorted_tables if not table.name.startswith("industrial_")],
        )
        for name in (
            "0021_organization_platform.sql",
            "0022_reviewed_entitlements_TEMPLATE.sql",
            "0023_industry_catalog.sql",
            "0024_enterprise_rls.sql",
        ):
            apply_sql_file(owner, MIGRATIONS / name)
        with owner.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, password_hash, email_confirmed)
                    VALUES
                      (:sole, 'sole.c1@example.com', 'x', true),
                      (:split, 'split.c1@example.com', 'x', true),
                      (:viewer, 'viewer.c1@example.com', 'x', true)
                    """
                ),
                {"sole": USER_SOLE, "split": USER_SPLIT, "viewer": USER_VIEWER},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.organizations (id, name, created_by, is_active)
                    VALUES (:org, :name, :owner, true)
                    """
                ),
                [
                    {"org": ORG_A, "name": "Synthetic A", "owner": USER_SOLE},
                    {"org": ORG_B, "name": "Synthetic B", "owner": USER_SPLIT},
                ],
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.user_organizations
                      (id, user_id, organization_id, role, status)
                    VALUES
                      (:id1, :sole, :org_a, 'admin', 'active'),
                      (:id2, :split, :org_a, 'viewer', 'active'),
                      (:id3, :split, :org_b, 'admin', 'active'),
                      (:id4, :viewer, :org_a, 'viewer', 'active')
                    """
                ),
                {
                    "id1": uuid.uuid4(),
                    "id2": uuid.uuid4(),
                    "id3": uuid.uuid4(),
                    "id4": uuid.uuid4(),
                    "sole": USER_SOLE,
                    "split": USER_SPLIT,
                    "viewer": USER_VIEWER,
                    "org_a": ORG_A,
                    "org_b": ORG_B,
                },
            )
            counterparty = uuid.uuid4()
            conn.execute(
                text(
                    """
                    INSERT INTO public.counterparties
                      (id, user_id, organization_id, name, sector, geography)
                    VALUES (:id, :user_id, :organization_id, 'Synthetic plant', 'chemicals', 'PK')
                    """
                ),
                {"id": counterparty, "user_id": USER_SOLE, "organization_id": ORG_A},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.company_emissions
                      (id, user_id, counterparty_id, is_bank_emissions, total_emissions)
                    VALUES
                      (:counterparty_row, :sole, :counterparty, false, 1),
                      (:sole_bank, :sole, NULL, true, 2),
                      (:split_bank, :split, NULL, true, 3)
                    """
                ),
                {
                    "counterparty_row": uuid.uuid4(),
                    "sole_bank": uuid.uuid4(),
                    "split_bank": uuid.uuid4(),
                    "sole": USER_SOLE,
                    "split": USER_SPLIT,
                    "counterparty": counterparty,
                },
            )
            for org, quantity in ((ORG_A, 10), (ORG_B, 99)):
                assessment = uuid.uuid4()
                conn.execute(
                    text(
                        """
                        INSERT INTO app.emission_assessments
                          (id, organization_id, user_id, framework, reporting_period, status, totals)
                        VALUES (:id, :organization_id, :user_id, 'mixed', '2026', 'draft', '{}'::jsonb)
                        """
                    ),
                    {
                        "id": assessment,
                        "organization_id": org,
                        "user_id": USER_SOLE if org == ORG_A else USER_SPLIT,
                    },
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO app.emission_activities
                          (id, assessment_id, organization_id, user_id, scope, category,
                           method, quantity, unit, emissions_tco2e, raw, legacy_source)
                        VALUES
                          (:id, :assessment_id, :organization_id, :user_id, 1, 'imported',
                           'activity_data', :quantity, 'kg', :quantity, '{}'::jsonb, 'api')
                        """
                    ),
                    {
                        "id": uuid.uuid4(),
                        "assessment_id": assessment,
                        "organization_id": org,
                        "user_id": USER_SOLE if org == ORG_A else USER_SPLIT,
                        "quantity": quantity,
                    },
                )
        apply_sql_file(owner, MIGRATIONS / "0025_company_emissions_ownership.sql")
        apply_sql_file(owner, MIGRATIONS / "0026_membership_admin_controls.sql")
        with owner.begin() as conn:
            conn.execute(text(f"ALTER ROLE rethink_app PASSWORD '{APP_PASSWORD}'"))
            conn.execute(
                text(
                    """
                    INSERT INTO app.platform_admin_secrets (name, secret)
                    VALUES ('admin_api_key', :secret)
                    ON CONFLICT (name) DO UPDATE SET secret = EXCLUDED.secret
                    """
                ),
                {"secret": ADMIN_SECRET},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO app.platform_administrators (user_id)
                    VALUES (:user_id)
                    ON CONFLICT (user_id) DO NOTHING
                    """
                ),
                {"user_id": USER_SOLE},
            )
        app_url = _database_url(phase_url, "rethink_phase_c1", "rethink_app", APP_PASSWORD)
        app_engine = make_engine(app_url, pool_size=1, max_overflow=0)
        factory = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)
        install_tenant_guards(app_engine, factory)
        yield {"owner": owner, "factory": factory}
    finally:
        admin.dispose()
        stop()


def _session(phase_c1):
    return phase_c1["factory"]()


def test_roles_membership_and_coverage(phase_c1):
    owner = phase_c1["owner"]
    with owner.connect() as conn:
        app_role = conn.execute(
            text(
                """
                SELECT rolsuper, rolbypassrls, rolcanlogin
                FROM pg_roles WHERE rolname = 'rethink_app'
                """
            )
        ).one()
        definer = conn.execute(
            text(
                """
                SELECT rolsuper, rolbypassrls, rolcanlogin
                FROM pg_roles WHERE rolname = 'rethink_rls_definer'
                """
            )
        ).one()
        member = conn.execute(
            text("SELECT pg_has_role('rethink_app', 'rethink_rls_definer', 'member')")
        ).scalar()
        uncovered = conn.execute(
            text(
                """
                SELECT n.nspname, c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN information_schema.columns col
                  ON col.table_schema = n.nspname
                 AND col.table_name = c.relname
                 AND col.column_name = 'organization_id'
                 AND col.udt_name = 'uuid'
                WHERE c.relkind = 'r'
                  AND n.nspname IN ('app', 'public', 'ref')
                  AND NOT c.relrowsecurity
                  AND NOT (n.nspname = 'public' AND c.relname IN ('emission_activities', 'emission_assessments'))
                """
            )
        ).all()
        assigned = conn.execute(
            text(
                """
                SELECT count(*) FROM public.company_emissions
                WHERE organization_id = :org AND ownership_status = 'assigned'
                """
            ),
            {"org": ORG_A},
        ).scalar()
        review = conn.execute(
            text(
                """
                SELECT count(*) FROM public.company_emissions
                WHERE organization_id IS NULL AND ownership_status = 'review'
                """
            )
        ).scalar()
    assert app_role == (False, False, True)
    assert definer == (False, True, False)
    assert member is False
    assert uncovered == []
    assert assigned == 2
    assert review == 1

    db = _session(phase_c1)
    try:
        with pytest.raises((DBAPIError, ProgrammingError)):
            db.execute(text("SELECT * FROM app.platform_administrators"))
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_VIEWER, organization_id=ORG_A)
        updated = db.execute(
            text(
                """
                UPDATE public.user_organizations
                SET role = 'admin'
                WHERE user_id = :user_id AND organization_id = :organization_id
                """
            ),
            {"user_id": USER_VIEWER, "organization_id": ORG_A},
        )
        assert updated.rowcount == 0
        with pytest.raises((DBAPIError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.user_organizations
                      (id, user_id, organization_id, role, status)
                    VALUES (:id, :user_id, :organization_id, 'admin', 'active')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "user_id": USER_VIEWER,
                    "organization_id": ORG_B,
                },
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_VIEWER, organization_id=ORG_B)
        hidden = db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        members = db.execute(
            text(
                """
                SELECT count(*) FROM public.user_organizations
                WHERE organization_id = :organization_id AND user_id <> :user_id
                """
            ),
            {"organization_id": ORG_B, "user_id": USER_VIEWER},
        ).scalar()
        assert hidden == 0
        assert members == 0
        bind_request_context(db, user_id=USER_VIEWER, organization_id=ORG_A)
        visible = db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert visible == 1
        with pytest.raises((DBAPIError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.organization_modules
                      (organization_id, module_code, enabled, review_note)
                    VALUES (:organization_id, 'corporate_stationary', true, 'viewer must not grant')
                    """
                ),
                {"organization_id": ORG_A},
            )
            db.commit()
        db.rollback()
        bind_request_context(
            db,
            user_id=USER_SOLE,
            organization_id=ORG_A,
            admin_proof=ADMIN_SECRET,
        )
        db.execute(
            text(
                """
                INSERT INTO public.platform_admin_events
                  (organization_id, actor, action, review_note, detail)
                VALUES (:organization_id, :actor, 'module_grant', 'synthetic review', '{}'::jsonb)
                """
            ),
            {"organization_id": ORG_A, "actor": str(USER_SOLE)},
        )
        db.commit()
    finally:
        db.close()

    reused = _session(phase_c1)
    try:
        leaked = reused.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert leaked == 0
        bind_request_context(reused, user_id=USER_SOLE, organization_id=ORG_A)
        restored = reused.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert restored == 1
        reused.execute(
            text(
                """
                INSERT INTO app.emission_activities
                  (id, assessment_id, organization_id, user_id, scope, category,
                   method, quantity, unit, emissions_tco2e, raw, legacy_source)
                SELECT :id, id, organization_id, user_id, 1, 'rollback',
                       'activity_data', 1, 'kg', 1, '{}'::jsonb, 'api'
                FROM app.emission_assessments
                WHERE organization_id = :organization_id
                LIMIT 1
                """
            ),
            {"id": uuid.uuid4(), "organization_id": ORG_A},
        )
        reused.rollback()
        after = reused.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert after == 1
    finally:
        reused.close()


def test_registration_grant_calculation_and_invitation(phase_c1, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_SECRET)
    monkeypatch.setenv("JWT_SECRET", "phase-c1-jwt-secret-value")
    monkeypatch.setattr("fastapi_app.auth_security.JWT_SECRET", "phase-c1-jwt-secret-value")
    client = TestClient(_app(phase_c1["factory"]))

    def signup(email: str, name: str) -> str:
        response = client.post(
            "/auth/signup",
            json={"email": email, "password": "synthetic-pass", "display_name": name},
        )
        assert response.status_code == 201, response.text
        return response.json()["access_token"]

    def auth(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    admin_token = signup("operator.c1@example.com", "Synthetic Operator")
    created = client.post(
        "/api/v1/organizations",
        headers=auth(admin_token),
        json={"name": "Synthetic Operator Org"},
    )
    assert created.status_code == 201, created.text
    org_id = created.json()["id"]
    blocked = client.post(
        "/api/v1/calc/uk/refrigerant",
        headers=auth(admin_token),
        json={"quantity": 2, "factor": 3},
    )
    assert blocked.status_code == 403
    owner = phase_c1["owner"]
    with owner.begin() as conn:
        admin_id = conn.execute(
            text("SELECT id FROM public.users WHERE email = 'operator.c1@example.com'")
        ).scalar()
        conn.execute(
            text(
                """
                INSERT INTO app.platform_administrators (user_id)
                VALUES (:user_id) ON CONFLICT (user_id) DO NOTHING
                """
            ),
            {"user_id": admin_id},
        )
    unnamed = client.put(
        f"/api/v1/platform/organizations/{org_id}/modules/corporate_refrigerants",
        headers={"X-Admin-Key": ADMIN_SECRET, **auth(admin_token)},
        json={"enabled": True, "actor": "not-the-admin", "review_note": "Synthetic refrigerant grant"},
    )
    assert unnamed.status_code == 200, unnamed.text
    with owner.connect() as conn:
        actor = conn.execute(
            text(
                """
                SELECT actor FROM public.platform_admin_events
                WHERE organization_id = :organization_id AND action = 'module_grant'
                ORDER BY created_at DESC LIMIT 1
                """
            ),
            {"organization_id": org_id},
        ).scalar()
    assert actor == str(admin_id)
    assert actor != "not-the-admin"
    calculated = client.post(
        "/api/v1/calc/uk/refrigerant",
        headers=auth(admin_token),
        json={"quantity": 2, "factor": 3},
    )
    assert calculated.status_code == 200, calculated.text
    assert calculated.json()["emissions_kg"] == 6.0
    client.put(
        f"/api/v1/platform/organizations/{org_id}/modules/corporate_legacy_import",
        headers=auth(admin_token) | {"X-Admin-Key": ADMIN_SECRET},
        json={"enabled": True, "review_note": "Synthetic import grant"},
    )
    assessment = client.post(
        "/api/v1/emission-assessments",
        headers=auth(admin_token),
        json={"framework": "mixed", "reporting_period": "2026", "status": "draft"},
    )
    assert assessment.status_code == 201, assessment.text
    saved = client.post(
        "/api/v1/emission-activities",
        headers=auth(admin_token),
        json={
            "assessment_id": assessment.json()["id"],
            "scope": 1,
            "category": "imported",
            "method": "activity_data",
            "quantity": "4",
            "unit": "kg",
            "emissions_tco2e": "4",
        },
    )
    assert saved.status_code == 201, saved.text
    invited = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth(admin_token),
        json={"email": "employee.c1@example.com", "role": "viewer"},
    )
    assert invited.status_code == 201, invited.text
    employee_token = signup("employee.c1@example.com", "Synthetic Employee")
    accepted = client.post(
        "/api/v1/invitations/accept",
        headers=auth(employee_token),
        json={"token": invited.json()["token"]},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["success"] is True
    employee_rows = client.get("/api/v1/emission-activities", headers=auth(employee_token))
    assert employee_rows.status_code == 200, employee_rows.text
    assert any(row["method"] == "activity_data" for row in employee_rows.json())
    denied = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth(employee_token),
        json={"email": "other.c1@example.com", "role": "admin"},
    )
    assert denied.status_code == 403
    rival_token = signup("rival.c1@example.com", "Synthetic Rival")
    rival_org = client.post(
        "/api/v1/organizations",
        headers=auth(rival_token),
        json={"name": "Synthetic Rival Org"},
    )
    assert rival_org.status_code == 201, rival_org.text
    rival_rows = client.get("/api/v1/emission-activities", headers=auth(rival_token))
    assert rival_rows.status_code == 200
    assert rival_rows.json() == []
    switched = client.patch(
        "/api/v1/me/profile",
        headers=auth(rival_token),
        json={"current_organization_id": org_id},
    )
    assert switched.status_code == 403


def test_phase_c1_rollback_restores_phase_c_policies(phase_c1):
    apply_sql_file(phase_c1["owner"], MIGRATIONS / "0026_membership_admin_controls_rollback.sql")
    with phase_c1["owner"].connect() as conn:
        missing = conn.execute(
            text("SELECT to_regprocedure('app.is_active_member(uuid)')")
        ).scalar()
        column = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'company_emissions'
                  AND column_name = 'organization_id'
                """
            )
        ).scalar()
        activities = conn.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        policy = conn.execute(
            text(
                """
                SELECT count(*) FROM pg_policy p
                JOIN pg_class c ON c.oid = p.polrelid
                WHERE p.polname = 'tenant_isolation' AND c.relname = 'emission_activities'
                """
            )
        ).scalar()
    assert missing is None
    assert column == 1
    assert activities >= 1
    assert policy == 1
