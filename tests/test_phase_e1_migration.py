"""Upgrade a synthetic pre-Version-3 schema. Does not use create_all. Never production."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from tests.pg_isolated import apply_sql_file, is_isolated_url, make_engine, start_isolated_postgres

BACKEND = Path(__file__).resolve().parents[1]
MIGRATIONS = BACKEND / "db" / "migrations"
CHAIN = [
    "0021_organization_platform.sql",
    "0022_reviewed_entitlements_TEMPLATE.sql",
    "0023_industry_catalog.sql",
    "0024_enterprise_rls.sql",
    "0025_company_emissions_ownership.sql",
    "0026_membership_admin_controls.sql",
    "0027_onboarding_responses.sql",
    "0028_calculator_preferences.sql",
    "0029_industrial_register.sql",
    "0030_industrial_production_materials.sql",
    "0031_industrial_fuel_electricity.sql",
    "0032_industrial_import.sql",
    "0033_industrial_import_identity.sql",
]

BASELINE = """
CREATE SCHEMA IF NOT EXISTS app;
CREATE SCHEMA IF NOT EXISTS ref;
CREATE TABLE public.profiles (
  user_id uuid PRIMARY KEY,
  organization_name text,
  display_name text
);
CREATE TABLE public.users (
  id uuid PRIMARY KEY,
  email text NOT NULL,
  password_hash text,
  email_confirmed boolean NOT NULL DEFAULT true
);
CREATE TABLE public.organizations (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  created_by uuid
);
CREATE TABLE public.user_organizations (
  user_id uuid NOT NULL,
  organization_id uuid NOT NULL,
  role text NOT NULL,
  status text,
  PRIMARY KEY (user_id, organization_id)
);
CREATE TABLE public.counterparties (
  id uuid PRIMARY KEY,
  organization_id uuid,
  name text NOT NULL
);
CREATE TABLE app.emission_assessments (
  id uuid PRIMARY KEY,
  organization_id uuid
);
CREATE TABLE app.emission_activities (
  id uuid PRIMARY KEY,
  organization_id uuid,
  assessment_id uuid,
  emissions_kg numeric
);
CREATE TABLE public.company_emissions (
  id uuid PRIMARY KEY,
  user_id uuid,
  counterparty_id uuid,
  is_bank_emissions boolean NOT NULL DEFAULT false,
  emissions_kg numeric
);
"""


@pytest.fixture(scope="module")
def upgraded():
    url, stop = start_isolated_postgres()
    if not is_isolated_url(url):
        stop()
        pytest.fail("refusing a non-local database")
    engine = make_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(BASELINE))
            connection.execute(
                text(
                    """
                    INSERT INTO public.users (id, email) VALUES
                      ('11111111-1111-1111-1111-111111111111', 'legacy.user@example.com');
                    INSERT INTO public.organizations (id, name, created_by) VALUES
                      ('22222222-2222-2222-2222-222222222222', 'Legacy Org', '11111111-1111-1111-1111-111111111111'),
                      ('33333333-3333-3333-3333-333333333333', 'Second Org', '11111111-1111-1111-1111-111111111111');
                    INSERT INTO public.user_organizations (user_id, organization_id, role, status) VALUES
                      ('11111111-1111-1111-1111-111111111111', '22222222-2222-2222-2222-222222222222', 'admin', 'active'),
                      ('11111111-1111-1111-1111-111111111111', '33333333-3333-3333-3333-333333333333', 'admin', 'active');
                    INSERT INTO public.company_emissions (id, user_id, is_bank_emissions, emissions_kg) VALUES
                      ('44444444-4444-4444-4444-444444444444', '11111111-1111-1111-1111-111111111111', true, 12.5);
                    INSERT INTO app.emission_activities (id, organization_id, emissions_kg) VALUES
                      ('55555555-5555-5555-5555-555555555555', '22222222-2222-2222-2222-222222222222', 7.25);
                    """
                )
            )
        for name in CHAIN:
            apply_sql_file(engine, MIGRATIONS / name)
        yield engine
    finally:
        engine.dispose()
        stop()


def test_historical_row_survives_the_version_3_chain(upgraded):
    with upgraded.connect() as connection:
        row = connection.execute(
            text(
                """
                SELECT emissions_kg::text, organization_id::text, ownership_status
                FROM public.company_emissions
                WHERE id = '44444444-4444-4444-4444-444444444444'
                """
            )
        ).one()
        onboarding = connection.execute(text("SELECT to_regclass('public.onboarding_responses')")).scalar()
        grants = connection.execute(text("SELECT count(*) FROM public.organization_modules")).scalar()
        activity = connection.execute(
            text(
                """
                SELECT emissions_kg::text, facility_id::text
                FROM app.emission_activities
                WHERE id = '55555555-5555-5555-5555-555555555555'
                """
            )
        ).one()
        preferences = connection.execute(
            text("SELECT to_regclass('public.emission_calculator_preferences')")
        ).scalar()
        indexes = {
            name
            for (name,) in connection.execute(
                text(
                    """
                    SELECT indexname FROM pg_indexes
                    WHERE schemaname = 'public'
                      AND tablename = 'emission_calculator_preferences'
                    """
                )
            )
        }
        forced = connection.execute(
            text(
                """
                SELECT relforcerowsecurity
                FROM pg_class
                WHERE relname = 'emission_calculator_preferences'
                """
            )
        ).scalar()
    assert str(row[0]).startswith("12.5")
    assert row[1] is None
    assert row[2] == "review"
    assert onboarding == "onboarding_responses"
    assert grants == 0
    assert str(activity[0]).startswith("7.25")
    assert activity[1] is None
    assert preferences == "emission_calculator_preferences"
    assert "emission_calculator_preferences_user_org" in indexes
    assert "emission_calculator_preferences_user_unassigned" in indexes
    assert forced is True


def test_onboarding_rollback_keeps_customer_answers(upgraded):
    with upgraded.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO public.onboarding_responses (organization_id, question_code, answer)
                VALUES ('22222222-2222-2222-2222-222222222222', 'primary_industry', '"oil_and_gas"'::jsonb)
                """
            )
        )
    with pytest.raises(Exception, match="refusing to drop customer answers"):
        apply_sql_file(upgraded, MIGRATIONS / "0027_onboarding_responses_rollback.sql")
    with upgraded.begin() as connection:
        still = connection.execute(text("SELECT count(*) FROM public.onboarding_responses")).scalar()
        connection.execute(text("DELETE FROM public.onboarding_responses"))
    assert still == 1


def test_onboarding_rollback_keeps_the_historical_row(upgraded):
    apply_sql_file(upgraded, MIGRATIONS / "0027_onboarding_responses_rollback.sql")
    with upgraded.connect() as connection:
        gone = connection.execute(text("SELECT to_regclass('public.onboarding_responses')")).scalar()
        amount = connection.execute(
            text(
                """
                SELECT emissions_kg::text FROM public.company_emissions
                WHERE id = '44444444-4444-4444-4444-444444444444'
                """
            )
        ).scalar()
        profiles = connection.execute(text("SELECT count(*) FROM public.organization_profiles")).scalar()
        column = connection.execute(
            text(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'organization_profiles'
                  AND column_name = 'access_mode'
                """
            )
        ).scalar()
    assert gone is None
    assert str(amount).startswith("12.5")
    assert profiles == 0
    assert column == "access_mode"
