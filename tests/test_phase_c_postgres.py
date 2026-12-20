"""Phase C isolation on disposable PostgreSQL. Uses rethink_app, never production."""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest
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
from fastapi_app.db import Base, bind_request_context, install_tenant_guards
from fastapi_app.uop_reportable import reportable_save_enabled as uop_enabled
from fastapi_app.ssp_reportable import reportable_save_enabled as ssp_enabled
from tests.pg_isolated import (
    apply_sql_file,
    is_isolated_url,
    is_production_url,
    make_engine,
    start_isolated_postgres,
)

BACKEND = Path(__file__).resolve().parents[1]
MIGRATIONS = BACKEND / "db" / "migrations"
ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
USER_A = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
USER_B = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")
APP_PASSWORD = "phase_c_only"


def _database_url(url: str, database: str, user: str | None = None, password: str | None = None) -> str:
    parsed = urlparse(url)
    hostname = parsed.hostname or "127.0.0.1"
    port = f":{parsed.port}" if parsed.port else ""
    auth = parsed.netloc.rsplit("@", 1)[0]
    if user is not None:
        auth = f"{user}:{password or ''}"
    return urlunparse(parsed._replace(netloc=f"{auth}@{hostname}{port}", path=f"/{database}"))


@pytest.fixture(scope="module")
def phase_c():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    phase_url = _database_url(url, "rethink_phase_c")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = 'rethink_phase_c' AND pid <> pg_backend_pid()
                    """
                )
            )
            conn.execute(text("DROP DATABASE IF EXISTS rethink_phase_c"))
            conn.execute(text("CREATE DATABASE rethink_phase_c"))
        owner = make_engine(phase_url)
        with owner.begin() as conn:
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS app"))
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS ref"))
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS public"))
        Base.metadata.create_all(
            owner,
            tables=[table for table in Base.metadata.sorted_tables if not table.name.startswith("industrial_")],
        )
        with owner.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS public.emission_activities (
                      id uuid PRIMARY KEY,
                      organization_id uuid,
                      quantity numeric
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS public.emission_assessments (
                      id uuid PRIMARY KEY,
                      organization_id uuid
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS public.emission_calculator_preferences (
                      user_id uuid PRIMARY KEY,
                      has_lca_data boolean,
                      calculation_mode text,
                      initial_questionnaire_completed boolean NOT NULL DEFAULT false,
                      scope1_screening jsonb NOT NULL DEFAULT '{}'::jsonb,
                      created_at timestamptz NOT NULL DEFAULT now(),
                      updated_at timestamptz NOT NULL DEFAULT now()
                    )
                    """
                )
            )
        for name in (
            "0021_organization_platform.sql",
            "0022_reviewed_entitlements_TEMPLATE.sql",
            "0023_industry_catalog.sql",
            "0024_enterprise_rls.sql",
        ):
            apply_sql_file(owner, MIGRATIONS / name)
        with owner.begin() as conn:
            conn.execute(text("ALTER ROLE rethink_app PASSWORD :password"), {"password": APP_PASSWORD})
            conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, password_hash, email_confirmed)
                    VALUES (:id, :email, 'not-a-real-hash', true)
                    """
                ),
                {"id": str(USER_A), "email": "a@example.test"},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, password_hash, email_confirmed)
                    VALUES (:id, :email, 'not-a-real-hash', true)
                    """
                ),
                {"id": str(USER_B), "email": "b@example.test"},
            )
            conn.execute(
                text("INSERT INTO public.organizations (id, name, created_by) VALUES (:id, 'Org A', :user)"),
                {"id": str(ORG_A), "user": str(USER_A)},
            )
            conn.execute(
                text("INSERT INTO public.organizations (id, name, created_by) VALUES (:id, 'Org B', :user)"),
                {"id": str(ORG_B), "user": str(USER_B)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.user_organizations (id, user_id, organization_id, role, status)
                    VALUES (:id, :user_id, :org, 'admin', 'active')
                    """
                ),
                {"id": str(uuid.uuid4()), "user_id": str(USER_A), "org": str(ORG_A)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.user_organizations (id, user_id, organization_id, role, status)
                    VALUES (:id, :user_id, :org, 'admin', 'inactive')
                    """
                ),
                {"id": str(uuid.uuid4()), "user_id": str(USER_A), "org": str(ORG_B)},
            )
            assessment_a = uuid.uuid4()
            assessment_b = uuid.uuid4()
            conn.execute(
                text(
                    """
                    INSERT INTO app.emission_assessments (id, organization_id, user_id, framework)
                    VALUES (:id, :org, :user_id, 'mixed')
                    """
                ),
                {"id": str(assessment_a), "org": str(ORG_A), "user_id": str(USER_A)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO app.emission_assessments (id, organization_id, user_id, framework)
                    VALUES (:id, :org, :user_id, 'mixed')
                    """
                ),
                {"id": str(assessment_b), "org": str(ORG_B), "user_id": str(USER_B)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO app.emission_activities (
                      id, assessment_id, organization_id, user_id, scope, category, method, quantity
                    ) VALUES (
                      :id, :assessment_id, :org, :user_id, 1, 'fuel', 'epa_stationary', 10
                    )
                    """
                ),
                {
                    "id": str(uuid.uuid4()),
                    "assessment_id": str(assessment_a),
                    "org": str(ORG_A),
                    "user_id": str(USER_A),
                },
            )
            conn.execute(
                text(
                    """
                    INSERT INTO app.emission_activities (
                      id, assessment_id, organization_id, user_id, scope, category, method, quantity
                    ) VALUES (
                      :id, :assessment_id, :org, :user_id, 1, 'fuel', 'epa_stationary', 99
                    )
                    """
                ),
                {
                    "id": str(uuid.uuid4()),
                    "assessment_id": str(assessment_b),
                    "org": str(ORG_B),
                    "user_id": str(USER_B),
                },
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.facilities (id, organization_id, name)
                    VALUES (:id, :org, 'Plant A')
                    """
                ),
                {"id": str(uuid.uuid4()), "org": str(ORG_A)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.emission_activities (id, organization_id, quantity)
                    VALUES (:id, :org, 1)
                    """
                ),
                {"id": str(uuid.uuid4()), "org": str(ORG_A)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO ref.factor_datasets (id, code, publisher, title)
                    VALUES (:id, 'shared-set', 'test', 'Shared')
                    """
                ),
                {"id": str(uuid.uuid4())},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO ref.factor_library_entries (
                      id, publication_id, category, library_class, geography, sector_or_activity,
                      activity_key, factor_value, numerator_unit, denominator_unit, unit,
                      applicable_year, publication_year, source_organization, status, organization_id
                    ) VALUES (
                      :id, :publication_id, 'energy', 'location', 'global', 'power', 'grid',
                      1, 'kg', 'kWh', 'kg/kWh', 2026, 2026, 'test', 'approved', NULL
                    )
                    """
                ),
                {"id": str(uuid.uuid4()), "publication_id": str(uuid.uuid4())},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO ref.factor_library_entries (
                      id, publication_id, category, library_class, geography, sector_or_activity,
                      activity_key, factor_value, numerator_unit, denominator_unit, unit,
                      applicable_year, publication_year, source_organization, status, organization_id
                    ) VALUES (
                      :id, :publication_id, 'energy', 'location', 'site', 'power', 'private',
                      2, 'kg', 'kWh', 'kg/kWh', 2026, 2026, 'test', 'approved', :org
                    )
                    """
                ),
                {
                    "id": str(uuid.uuid4()),
                    "publication_id": str(uuid.uuid4()),
                    "org": str(ORG_A),
                },
            )
        app_url = _database_url(phase_url, "rethink_phase_c", "rethink_app", APP_PASSWORD)
        app = create_engine(app_url, pool_size=1, max_overflow=0, pool_pre_ping=True)
        install_tenant_guards(app)
        yield {"owner": owner, "app": app, "assessment_a": assessment_a}
        app.dispose()
        owner.dispose()
    finally:
        admin.dispose()
        stop()


def _count(engine, statement: str, params: dict | None = None, user_id=None, organization_id=None) -> int:
    factory = sessionmaker(bind=engine)
    session = factory()
    bind_request_context(
        session,
        user_id=user_id,
        organization_id=organization_id,
    )
    try:
        value = session.execute(text(statement), params or {}).scalar()
        session.commit()
        return int(value or 0)
    finally:
        session.close()


def test_runtime_role_is_least_privilege_and_isolated(phase_c, monkeypatch):
    owner = phase_c["owner"]
    app = phase_c["app"]
    with owner.connect() as conn:
        role = conn.execute(
            text(
                """
                SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolcanlogin
                FROM pg_roles WHERE rolname = 'rethink_app'
                """
            )
        ).one()
        migrate = conn.execute(
            text("SELECT rolcanlogin, rolsuper FROM pg_roles WHERE rolname = 'rethink_migrate'")
        ).one()
    assert role == (False, False, False, False, True)
    assert migrate == (False, False)

    visible = _count(
        app,
        "SELECT count(*) FROM app.emission_activities",
        user_id=USER_A,
        organization_id=ORG_A,
    )
    hidden = _count(
        app,
        "SELECT count(*) FROM app.emission_activities",
        user_id=USER_B,
        organization_id=ORG_B,
    )
    missing = _count(app, "SELECT count(*) FROM app.emission_activities")
    invalid = _count(
        app,
        "SELECT count(*) FROM app.emission_activities",
        user_id=USER_A,
        organization_id="not-a-uuid",
    )
    assert visible == 1
    assert hidden == 1
    assert missing == 0
    assert invalid == 0

    factory = sessionmaker(bind=app)
    first = factory()
    bind_request_context(first, user_id=USER_A, organization_id=ORG_A)
    assert first.execute(text("SELECT count(*) FROM app.emission_activities")).scalar() == 1
    first.commit()
    first.close()
    second = factory()
    assert second.execute(text("SELECT count(*) FROM app.emission_activities")).scalar() == 0
    second.close()

    denied = factory()
    bind_request_context(denied, user_id=USER_A, organization_id=ORG_A)
    with pytest.raises(DBAPIError):
        denied.execute(
            text(
                """
                INSERT INTO app.emission_activities (
                  id, assessment_id, organization_id, user_id, scope, category, method
                ) VALUES (
                  :id, :assessment_id, :org, :user_id, 1, 'fuel', 'epa_stationary'
                )
                """
            ),
            {
                "id": str(uuid.uuid4()),
                "assessment_id": str(phase_c["assessment_a"]),
                "org": str(ORG_B),
                "user_id": str(USER_A),
            },
        )
        denied.commit()
    denied.rollback()
    denied.close()

    assert _count(app, "SELECT count(*) FROM public.facilities", user_id=USER_A, organization_id=ORG_A) == 1
    assert _count(app, "SELECT count(*) FROM public.facilities", user_id=USER_B, organization_id=ORG_B) == 0
    assert _count(app, "SELECT count(*) FROM ref.factor_datasets", user_id=USER_A, organization_id=ORG_A) == 1
    assert _count(
        app,
        "SELECT count(*) FROM ref.factor_library_entries",
        user_id=USER_A,
        organization_id=ORG_A,
    ) == 2
    assert _count(
        app,
        "SELECT count(*) FROM ref.factor_library_entries",
        user_id=USER_B,
        organization_id=ORG_B,
    ) == 1
    with pytest.raises((DBAPIError, ProgrammingError)):
        _count(app, "SELECT count(*) FROM public.emission_activities", user_id=USER_A, organization_id=ORG_A)

    profiles = _count(
        app,
        "SELECT count(*) FROM public.organization_profiles WHERE access_mode = 'enforced'",
        user_id=USER_A,
        organization_id=ORG_A,
    )
    grants = _count(
        app,
        "SELECT count(*) FROM public.organization_modules",
        user_id=USER_A,
        organization_id=ORG_A,
    )
    assert profiles == 1
    assert grants == 0

    monkeypatch.delenv("UOP_REPORTABLE_SAVE_ENABLED", raising=False)
    monkeypatch.delenv("SSP_REPORTABLE_SAVE_ENABLED", raising=False)
    assert uop_enabled() is False
    assert ssp_enabled() is False


def test_company_emission_ownership_flags_ambiguous_rows(phase_c):
    owner = phase_c["owner"]
    counterparty = uuid.uuid4()
    sole_user = uuid.uuid4()
    split_user = uuid.uuid4()
    with owner.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO public.users (id, email, password_hash, email_confirmed)
                VALUES (:sole, 'sole@example.test', 'x', true),
                       (:split, 'split@example.test', 'x', true)
                """
            ),
            {"sole": str(sole_user), "split": str(split_user)},
        )
        conn.execute(
            text(
                """
                INSERT INTO public.user_organizations (id, user_id, organization_id, role, status)
                VALUES (:id, :user_id, :org, 'viewer', 'active')
                """
            ),
            {"id": str(uuid.uuid4()), "user_id": str(sole_user), "org": str(ORG_A)},
        )
        conn.execute(
            text(
                """
                INSERT INTO public.user_organizations (id, user_id, organization_id, role, status)
                VALUES
                  (:first, :user_id, :org_a, 'viewer', 'active'),
                  (:second, :user_id, :org_b, 'viewer', 'active')
                """
            ),
            {
                "first": str(uuid.uuid4()),
                "second": str(uuid.uuid4()),
                "user_id": str(split_user),
                "org_a": str(ORG_A),
                "org_b": str(ORG_B),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO public.counterparties (
                  id, user_id, organization_id, name, sector, geography
                ) VALUES (:id, :user_id, :org, 'Plant', 'chemicals', 'PK')
                """
            ),
            {"id": str(counterparty), "user_id": str(USER_A), "org": str(ORG_A)},
        )
        conn.execute(
            text(
                """
                INSERT INTO public.company_emissions (
                  id, user_id, counterparty_id, is_bank_emissions, organization_id, ownership_status
                ) VALUES
                  (:company, :user_a, :counterparty, false, NULL, 'review'),
                  (:sole, :sole_user, NULL, true, NULL, 'review'),
                  (:split, :split_user, NULL, true, NULL, 'review')
                """
            ),
            {
                "company": str(uuid.uuid4()),
                "sole": str(uuid.uuid4()),
                "split": str(uuid.uuid4()),
                "user_a": str(USER_A),
                "sole_user": str(sole_user),
                "split_user": str(split_user),
                "counterparty": str(counterparty),
            },
        )
    apply_sql_file(owner, MIGRATIONS / "0025_company_emissions_ownership.sql")
    with owner.connect() as conn:
        assigned = conn.execute(
            text(
                """
                SELECT count(*) FROM public.company_emissions
                WHERE ownership_status = 'assigned' AND organization_id = :org
                """
            ),
            {"org": str(ORG_A)},
        ).scalar()
        review = conn.execute(
            text(
                """
                SELECT count(*) FROM public.company_emissions
                WHERE ownership_status = 'review' AND organization_id IS NULL
                  AND user_id = :user_id
                """
            ),
            {"user_id": str(split_user)},
        ).scalar()
    assert assigned == 2
    assert review == 1
    visible = _count(
        phase_c["app"],
        "SELECT count(*) FROM public.company_emissions",
        user_id=USER_A,
        organization_id=ORG_A,
    )
    other = _count(
        phase_c["app"],
        "SELECT count(*) FROM public.company_emissions",
        user_id=USER_B,
        organization_id=ORG_B,
    )
    assert visible == 2
    assert other == 0


def test_rls_rollback_disables_policies_and_keeps_ownership_columns(phase_c):
    owner = phase_c["owner"]
    apply_sql_file(owner, MIGRATIONS / "0024_enterprise_rls_rollback.sql")
    with owner.connect() as conn:
        secured = conn.execute(
            text(
                """
                SELECT c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'app' AND c.relname = 'emission_activities'
                """
            )
        ).scalar()
        column = conn.execute(
            text(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'company_emissions'
                  AND column_name = 'organization_id'
                """
            )
        ).scalar()
        events = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.tables
                WHERE table_schema = 'public' AND table_name = 'platform_admin_events'
                """
            )
        ).scalar()
    assert secured is False
    assert column == "organization_id"
    assert events == 1
