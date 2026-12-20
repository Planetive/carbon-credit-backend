"""Phase D onboarding on disposable PostgreSQL as rethink_app. Never production."""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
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
from fastapi_app.db import Base, get_db, install_tenant_guards
from fastapi_app.platform.routers import router as platform_router
from fastapi_app.routers import calc as calc_routes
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
APP_PASSWORD = "phase_d_only"
ADMIN_SECRET = "phase-d-admin-key"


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
def phase_d():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    phase_url = _database_url(url, "rethink_phase_d")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = 'rethink_phase_d' AND pid <> pg_backend_pid()
                    """
                )
            )
            conn.execute(text("DROP DATABASE IF EXISTS rethink_phase_d"))
            conn.execute(text("CREATE DATABASE rethink_phase_d"))
        owner = make_engine(phase_url)
        with owner.begin() as conn:
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS app"))
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS ref"))
        Base.metadata.create_all(
            owner,
            tables=[table for table in Base.metadata.sorted_tables if not table.name.startswith("industrial_")],
        )
        for name in (
            "0021_organization_platform.sql",
            "0022_reviewed_entitlements_TEMPLATE.sql",
            "0023_industry_catalog.sql",
            "0024_enterprise_rls.sql",
            "0025_company_emissions_ownership.sql",
            "0026_membership_admin_controls.sql",
            "0027_onboarding_responses.sql",
        ):
            apply_sql_file(owner, MIGRATIONS / name)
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
        app_engine = make_engine(
            _database_url(phase_url, "rethink_phase_d", "rethink_app", APP_PASSWORD),
            pool_size=1,
            max_overflow=0,
        )
        factory = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)
        install_tenant_guards(app_engine, factory)
        yield {"owner": owner, "factory": factory}
    finally:
        admin.dispose()
        stop()


def test_onboarding_is_isolated_and_does_not_grant_modules(phase_d, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_SECRET)
    monkeypatch.setenv("JWT_SECRET", "phase-d-jwt-secret-value")
    monkeypatch.setattr("fastapi_app.auth_security.JWT_SECRET", "phase-d-jwt-secret-value")
    client = TestClient(_app(phase_d["factory"]))

    def signup(email: str) -> str:
        response = client.post(
            "/auth/signup",
            json={"email": email, "password": "synthetic-pass", "display_name": "Synthetic"},
        )
        assert response.status_code == 201, response.text
        return response.json()["access_token"]

    def auth(token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    admin_token = signup("chemical.phase-d@example.com")
    created = client.post(
        "/api/v1/organizations",
        headers=auth(admin_token),
        json={"name": "Synthetic Chemical"},
    )
    assert created.status_code == 201, created.text
    org_id = created.json()["id"]
    catalog = client.get("/api/v1/industries", headers=auth(admin_token))
    assert catalog.status_code == 200
    assert "chemical_manufacturing" in {row["code"] for row in catalog.json()}
    saved = client.put(
        "/api/v1/organization/onboarding",
        headers=auth(admin_token),
        json={
            "answers": {
                "customer_type": "corporate_operator",
                "legal_name": "Synthetic Chemical Ltd",
                "countries": ["PK"],
                "primary_industry": "chemical_manufacturing",
                "secondary_industries": [],
                "burn_fuel": "yes",
                "pta": "yes",
            }
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    recommended = {item["module_code"] for item in body["recommendations"]["recommended"]}
    assert "corporate_stationary" in recommended
    assert "chem_pta_process" in recommended
    pta = next(item for item in body["recommendations"]["recommended"] if item["module_code"] == "chem_pta_process")
    assert pta["availability_label"] == "Not available yet"
    assert pta["authorized"] is False
    blocked = client.post(
        "/api/v1/calc/uk/refrigerant",
        headers=auth(admin_token),
        json={"quantity": 2, "factor": 3},
    )
    assert blocked.status_code == 403
    owner = phase_d["owner"]
    with owner.connect() as conn:
        grants = conn.execute(
            text("SELECT count(*) FROM public.organization_modules WHERE organization_id = :org"),
            {"org": org_id},
        ).scalar()
        admin_id = conn.execute(
            text("SELECT id FROM public.users WHERE email = 'chemical.phase-d@example.com'")
        ).scalar()
    assert grants == 0
    with owner.begin() as conn:
        conn.execute(
            text("INSERT INTO app.platform_administrators (user_id) VALUES (:user_id)"),
            {"user_id": admin_id},
        )
    invited = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth(admin_token),
        json={"email": "employee.phase-d@example.com", "role": "viewer"},
    )
    assert invited.status_code == 201, invited.text
    employee_token = signup("employee.phase-d@example.com")
    accepted = client.post(
        "/api/v1/invitations/accept",
        headers=auth(employee_token),
        json={"token": invited.json()["token"]},
    )
    assert accepted.status_code == 200, accepted.text
    inherited = client.get("/api/v1/organization/onboarding", headers=auth(employee_token))
    assert inherited.status_code == 200, inherited.text
    assert inherited.json()["answers"]["pta"] == "yes"
    denied = client.put(
        "/api/v1/organization/onboarding",
        headers=auth(employee_token),
        json={"answers": {"burn_fuel": "no"}},
    )
    assert denied.status_code == 403
    direct = client.post(
        "/api/v1/calc/uk/refrigerant",
        headers=auth(employee_token),
        json={"quantity": 2, "factor": 3},
    )
    assert direct.status_code == 403
    granted = client.put(
        f"/api/v1/platform/organizations/{org_id}/modules/corporate_refrigerants",
        headers={"X-Admin-Key": ADMIN_SECRET, **auth(admin_token)},
        json={"enabled": True, "actor": "not-the-admin", "review_note": "Synthetic refrigerant grant"},
    )
    assert granted.status_code == 200, granted.text
    with owner.connect() as conn:
        actor = conn.execute(
            text(
                """
                SELECT actor FROM public.platform_admin_events
                WHERE organization_id = :org AND action = 'module_grant'
                """
            ),
            {"org": org_id},
        ).scalar()
    assert actor == str(admin_id)
    opened = client.post(
        "/api/v1/calc/uk/refrigerant",
        headers=auth(admin_token),
        json={"quantity": 2, "factor": 3},
    )
    assert opened.status_code == 200, opened.text
    assert opened.json()["emissions_kg"] == 6.0
    rival = signup("rival.phase-d@example.com")
    rival_org = client.post(
        "/api/v1/organizations",
        headers=auth(rival),
        json={"name": "Synthetic Rival"},
    )
    assert rival_org.status_code == 201
    hidden = client.get("/api/v1/organization/onboarding", headers=auth(rival))
    assert hidden.status_code == 200
    assert hidden.json()["answers"] == {}


def test_phase_d_rollback_removes_onboarding_only(phase_d):
    with phase_d["owner"].connect() as conn:
        saved = conn.execute(text("SELECT count(*) FROM public.onboarding_responses")).scalar()
    if saved:
        with pytest.raises(Exception, match="refusing to drop customer answers"):
            apply_sql_file(phase_d["owner"], MIGRATIONS / "0027_onboarding_responses_rollback.sql")
        with phase_d["owner"].begin() as conn:
            still = conn.execute(text("SELECT count(*) FROM public.onboarding_responses")).scalar()
            conn.execute(text("DELETE FROM public.onboarding_responses"))
        assert still == saved
    apply_sql_file(phase_d["owner"], MIGRATIONS / "0027_onboarding_responses_rollback.sql")
    with phase_d["owner"].connect() as conn:
        missing = conn.execute(text("SELECT to_regclass('public.onboarding_responses')")).scalar()
        profile = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.columns
                WHERE table_name = 'organization_profiles' AND column_name = 'access_mode'
                """
            )
        ).scalar()
    assert missing is None
    assert profile == 1
