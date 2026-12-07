"""Disposable Postgres checks for migration 0021. Never uses production."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.pg_isolated import (
    _sql_statements,
    apply_sql_file,
    is_isolated_url,
    is_production_url,
    make_engine,
    start_isolated_postgres,
)

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = BACKEND / "db" / "migrations" / "0021_organization_platform.sql"
TEMPLATE = BACKEND / "db" / "migrations" / "0022_reviewed_entitlements_TEMPLATE.sql"
CATALOG = BACKEND / "db" / "migrations" / "0023_industry_catalog.sql"
CATALOG_ROLLBACK = BACKEND / "db" / "migrations" / "0023_industry_catalog_rollback.sql"
PLATFORM_ROLLBACK = BACKEND / "db" / "migrations" / "0021_organization_platform_rollback.sql"

ORG_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
ORG_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
USER_A = uuid.UUID("33333333-3333-3333-3333-333333333333")


def _wait_ready(url: str) -> None:
    last_error = None
    engine = None
    for _ in range(12):
        try:
            engine = make_engine(url)
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return
        except Exception as exc:
            last_error = exc
        finally:
            if engine is not None:
                engine.dispose()
                engine = None
    raise RuntimeError(f"Isolated Postgres did not become ready: {last_error}")


@pytest.fixture(scope="module")
def phase_b_engine():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    engine = None
    try:
        _wait_ready(url)
        engine = make_engine(url)
        with engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS app"))
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS public"))
            conn.execute(
                text(
                    """
                    CREATE TABLE public.organizations (
                      id uuid PRIMARY KEY,
                      name text NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE app.emission_assessments (
                      id uuid PRIMARY KEY,
                      organization_id uuid NOT NULL,
                      user_id uuid NOT NULL,
                      framework text NOT NULL DEFAULT 'mixed',
                      status text NOT NULL DEFAULT 'draft',
                      totals jsonb NOT NULL DEFAULT '{}'::jsonb,
                      reporting_period text,
                      created_at timestamptz NOT NULL DEFAULT now(),
                      updated_at timestamptz NOT NULL DEFAULT now()
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE app.emission_activities (
                      id uuid PRIMARY KEY,
                      assessment_id uuid NOT NULL,
                      organization_id uuid NOT NULL,
                      user_id uuid NOT NULL,
                      scope smallint NOT NULL,
                      category text NOT NULL,
                      method text NOT NULL DEFAULT 'activity_data',
                      quantity numeric(20, 8),
                      unit text,
                      emissions_tco2e numeric(20, 8),
                      raw jsonb NOT NULL DEFAULT '{}'::jsonb,
                      legacy_source text NOT NULL DEFAULT 'api',
                      created_at timestamptz NOT NULL DEFAULT now(),
                      updated_at timestamptz NOT NULL DEFAULT now()
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "INSERT INTO public.organizations (id, name) VALUES (:id, 'Org A'), (:other, 'Org B')"
                ),
                {"id": str(ORG_A), "other": str(ORG_B)},
            )
        apply_sql_file(engine, MIGRATION)
        apply_sql_file(engine, TEMPLATE)
        apply_sql_file(engine, CATALOG)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        stop()


def _denied(engine, statement: str, params: dict) -> None:
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(text(statement), params)
        except IntegrityError:
            transaction.rollback()
            return
        transaction.rollback()
    raise AssertionError("constraint accepted a row it must reject")


def test_template_has_no_executable_grant():
    statements = _sql_statements(TEMPLATE.read_text(encoding="utf-8"))
    assert statements == []
    for line in TEMPLATE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        raise AssertionError(f"template contains executable SQL: {stripped}")


def test_migration_constraints_and_idempotency(phase_b_engine):
    engine = phase_b_engine
    with engine.begin() as conn:
        modules = conn.execute(text("SELECT count(*) FROM public.organization_modules")).scalar()
        assert modules == 0

    _denied(
        engine,
        """
        INSERT INTO public.organization_industries (organization_id, industry_code, is_primary)
        VALUES (:org, 'chemical_manufacturing', true), (:org, 'oil_and_gas', true)
        """,
        {"org": str(ORG_A)},
    )
    _denied(
        engine,
        """
        INSERT INTO public.organization_industries (organization_id, industry_code, is_primary)
        VALUES (:org, 'utilities', true)
        """,
        {"org": str(ORG_A)},
    )
    _denied(
        engine,
        """
        INSERT INTO public.organization_profiles (organization_id, customer_type)
        VALUES (:org, 'bank')
        """,
        {"org": str(ORG_A)},
    )

    assessment_a = uuid.uuid4()
    facility_b = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO app.emission_assessments (id, organization_id, user_id)
                VALUES (:id, :org, :user_id)
                """
            ),
            {"id": str(assessment_a), "org": str(ORG_A), "user_id": str(USER_A)},
        )
        conn.execute(
            text(
                """
                INSERT INTO public.facilities (id, organization_id, name)
                VALUES (:id, :org, 'Plant B')
                """
            ),
            {"id": str(facility_b), "org": str(ORG_B)},
        )
        conn.execute(
            text(
                """
                INSERT INTO public.organization_industries (organization_id, industry_code, is_primary)
                VALUES (:org, 'chemical_manufacturing', true), (:org, 'oil_and_gas', false)
                """
            ),
            {"org": str(ORG_A)},
        )

    _denied(
        engine,
        """
        INSERT INTO app.emission_activities (
          id, assessment_id, organization_id, user_id, scope, category, method, facility_id, quantity
        ) VALUES (
          :id, :assessment_id, :org, :user_id, 1, 'fuel', 'activity_data', :facility_id, 10
        )
        """,
        {
            "id": str(uuid.uuid4()),
            "assessment_id": str(assessment_a),
            "org": str(ORG_A),
            "user_id": str(USER_A),
            "facility_id": str(facility_b),
        },
    )
    _denied(
        engine,
        """
        INSERT INTO app.emission_activities (
          id, assessment_id, organization_id, user_id, scope, category, method, quantity
        ) VALUES (
          :id, :assessment_id, :org, :user_id, 1, 'fuel', 'activity_data', 10
        )
        """,
        {
            "id": str(uuid.uuid4()),
            "assessment_id": str(assessment_a),
            "org": str(ORG_B),
            "user_id": str(USER_A),
        },
    )

    facility_a = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO public.facilities (id, organization_id, name)
                VALUES (:id, :org, 'Plant A')
                """
            ),
            {"id": str(facility_a), "org": str(ORG_A)},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.emission_activities (
                  id, assessment_id, organization_id, user_id, scope, category,
                  method, facility_id, quantity, unit
                ) VALUES
                  (:first, :assessment_id, :org, :user_id, 1, 'fuel', 'activity_data', :facility_id, 10, 'kg'),
                  (:second, :assessment_id, :org, :user_id, 1, 'fuel', 'activity_data', :facility_id, 10, 'kg')
                """
            ),
            {
                "first": str(uuid.uuid4()),
                "second": str(uuid.uuid4()),
                "assessment_id": str(assessment_a),
                "org": str(ORG_A),
                "user_id": str(USER_A),
                "facility_id": str(facility_a),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.emission_activities (
                  id, assessment_id, organization_id, user_id, scope, category,
                  method, quantity, idempotency_key
                ) VALUES (
                  :id, :assessment_id, :org, :user_id, 1, 'fuel', 'activity_data', 10, 'retry-1'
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
    _denied(
        engine,
        """
        INSERT INTO app.emission_activities (
          id, assessment_id, organization_id, user_id, scope, category,
          method, quantity, idempotency_key
        ) VALUES (
          :id, :assessment_id, :org, :user_id, 1, 'fuel', 'activity_data', 99, 'retry-1'
        )
        """,
        {
            "id": str(uuid.uuid4()),
            "assessment_id": str(assessment_a),
            "org": str(ORG_A),
            "user_id": str(USER_A),
        },
    )
    with engine.begin() as conn:
        count = conn.execute(
            text(
                """
                SELECT count(*) FROM app.emission_activities
                WHERE organization_id = :org AND quantity = 10 AND idempotency_key IS NULL
                """
            ),
            {"org": str(ORG_A)},
        ).scalar()
        keyed = conn.execute(
            text(
                """
                SELECT count(*) FROM app.emission_activities
                WHERE organization_id = :org AND idempotency_key = 'retry-1'
                """
            ),
            {"org": str(ORG_A)},
        ).scalar()
    assert count == 2
    assert keyed == 1

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO public.industry_catalog (code, label, parent_code, active)
                VALUES ('specialty_chemicals', 'Specialty chemicals', 'chemical_manufacturing', true)
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO public.organization_industries (organization_id, industry_code, is_primary)
                VALUES (:org, 'specialty_chemicals', false)
                """
            ),
            {"org": str(ORG_B)},
        )
        period = conn.execute(
            text(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'app' AND table_name = 'emission_assessments'
                  AND column_name = 'reporting_period'
                """
            )
        ).scalar()
    assert period == "reporting_period"

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                DELETE FROM public.organization_industries
                WHERE industry_code = 'specialty_chemicals'
                """
            )
        )
    apply_sql_file(engine, CATALOG_ROLLBACK)
    apply_sql_file(engine, PLATFORM_ROLLBACK)
    with engine.begin() as conn:
        profiles = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.tables
                WHERE table_schema = 'public' AND table_name = 'organization_profiles'
                """
            )
        ).scalar()
        facility_column = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.columns
                WHERE table_schema = 'app' AND table_name = 'emission_activities'
                  AND column_name = 'facility_id'
                """
            )
        ).scalar()
        quantity_column = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.columns
                WHERE table_schema = 'app' AND table_name = 'emission_activities'
                  AND column_name = 'quantity'
                """
            )
        ).scalar()
        period = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.columns
                WHERE table_schema = 'app' AND table_name = 'emission_assessments'
                  AND column_name = 'reporting_period'
                """
            )
        ).scalar()
    assert profiles == 0
    assert facility_column == 0
    assert quantity_column == 1
    assert period == 1
