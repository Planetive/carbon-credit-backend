"""Disposable PostgreSQL checks for FI.1 PCAF financing binding.

Does not use DATABASE_URL. Skips when portable Postgres cannot start.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.pg_isolated import apply_sql_file, is_isolated_url, is_production_url, start_isolated_postgres

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0035 = ROOT / "db" / "migrations" / "0035_financing_register.sql"
MIGRATION_0043 = ROOT / "db" / "migrations" / "0043_pcaf_financing_snapshot_binding.sql"
ROLLBACK_0043 = ROOT / "db" / "migrations" / "0043_pcaf_financing_snapshot_binding_rollback.sql"
ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
USER_A = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")
CP_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
CP_B = uuid.UUID("22222222-2222-2222-2222-222222222222")

BOOTSTRAP = f"""
CREATE SCHEMA IF NOT EXISTS app;
CREATE TABLE IF NOT EXISTS public.organizations (
  id uuid PRIMARY KEY,
  name text NOT NULL
);
CREATE TABLE IF NOT EXISTS public.users (
  id uuid PRIMARY KEY,
  email text NOT NULL,
  password_hash text NOT NULL
);
CREATE TABLE IF NOT EXISTS public.user_organizations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL,
  organization_id uuid NOT NULL REFERENCES public.organizations (id),
  role text NOT NULL,
  status text,
  permissions jsonb
);
CREATE TABLE IF NOT EXISTS public.counterparties (
  id uuid PRIMARY KEY,
  organization_id uuid NOT NULL REFERENCES public.organizations (id),
  user_id uuid NOT NULL,
  name text NOT NULL,
  sector text NOT NULL,
  geography text NOT NULL,
  counterparty_type text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app.financed_emissions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id uuid NOT NULL,
  user_id uuid NOT NULL,
  counterparty_id uuid,
  formula_id text,
  calc_kind text NOT NULL DEFAULT 'finance',
  inputs jsonb NOT NULL DEFAULT '{{}}'::jsonb,
  results jsonb NOT NULL DEFAULT '{{}}'::jsonb,
  financed_emissions numeric,
  status text NOT NULL DEFAULT 'completed'
);
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_app') THEN
    CREATE ROLE rethink_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;
CREATE OR REPLACE FUNCTION app.current_organization_id()
RETURNS uuid LANGUAGE sql STABLE AS $$
  SELECT '{ORG_A}'::uuid
$$;
CREATE OR REPLACE FUNCTION app.current_user_id()
RETURNS uuid LANGUAGE sql STABLE AS $$
  SELECT '{USER_A}'::uuid
$$;
CREATE OR REPLACE FUNCTION app.is_active_member(p_org uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$ SELECT true $$;
CREATE OR REPLACE FUNCTION app.membership_can_edit(p_org uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$ SELECT true $$;
INSERT INTO public.organizations (id, name) VALUES ('{ORG_A}', 'Org A'), ('{ORG_B}', 'Org B');
INSERT INTO public.users (id, email, password_hash) VALUES ('{USER_A}', 'editor@example.com', 'x');
INSERT INTO public.counterparties (id, organization_id, user_id, name, sector, geography, counterparty_type)
VALUES
  ('{CP_A}', '{ORG_A}', '{USER_A}', 'Borrower A', 'Manufacturing', 'PK', 'corporate'),
  ('{CP_B}', '{ORG_B}', '{USER_A}', 'Borrower B', 'Manufacturing', 'PK', 'corporate');
"""


@pytest.fixture(scope="module")
def pg_engine(tmp_path_factory):
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
    if is_production_url(url) or not is_isolated_url(url):
        stop()
        pytest.fail("Refusing production or non-isolated database URL")
    engine = create_engine(url)
    bootstrap_path = tmp_path_factory.mktemp("pcaf_binding") / "bootstrap.sql"
    bootstrap_path.write_text(BOOTSTRAP, encoding="utf-8")
    try:
        apply_sql_file(engine, bootstrap_path)
        apply_sql_file(engine, MIGRATION_0035)
        apply_sql_file(engine, MIGRATION_0043)
        yield engine
    finally:
        engine.dispose()
        stop()


def _seed_facility(conn, *, org, counterparty, instance, currency="PKR"):
    facility_id = uuid.uuid4()
    snapshot_id = uuid.uuid4()
    conn.execute(
        text(
            """
            INSERT INTO public.financing_facility (
              id, organization_id, counterparty_id, instance_key, facility_reference,
              instrument_type, currency, status
            ) VALUES (
              :id, :org, :cp, :instance, :reference, 'term_loan', :currency, 'active'
            )
            """
        ),
        {
            "id": facility_id,
            "org": org,
            "cp": counterparty,
            "instance": instance,
            "reference": f"FAC-{instance}",
            "currency": currency,
        },
    )
    conn.execute(
        text(
            """
            INSERT INTO public.financing_position_snapshot (
              id, organization_id, facility_id, reporting_year, period_start, period_end,
              as_of_date, outstanding_amount, currency, source, is_effective
            ) VALUES (
              :id, :org, :facility, 2025, '2025-01-01', '2025-12-31',
              '2025-12-31', 750.00, :currency, 'register_entry', true
            )
            """
        ),
        {"id": snapshot_id, "org": org, "facility": facility_id, "currency": currency},
    )
    return facility_id, snapshot_id


def _insert_calculation(conn, *, org, counterparty, facility_id, snapshot_id, instance, currency="PKR", outstanding="750.00", period_start="2025-01-01"):
    conn.execute(
        text(
            """
            INSERT INTO app.financed_emissions (
              organization_id, user_id, counterparty_id, formula_id, calc_kind, inputs,
              financed_emissions, financing_facility_id, financing_snapshot_id,
              financing_amount_basis, financing_currency, financing_period_start,
              financing_period_end, financing_outstanding_amount
            ) VALUES (
              :org, :user, :cp, 'business-loan', 'finance', CAST(:inputs AS jsonb),
              12.5, :facility, :snapshot, 'outstanding_financing', :currency,
              :period_start, '2025-12-31', :outstanding
            )
            """
        ),
        {
            "org": org,
            "user": USER_A,
            "cp": counterparty,
            "inputs": (
                '{"financing_instance_id":"%s","reporting_year":"2025","outstanding_amount":"%s"}'
                % (instance, outstanding)
            ),
            "facility": facility_id,
            "snapshot": snapshot_id,
            "currency": currency,
            "period_start": period_start,
            "outstanding": outstanding,
        },
    )


def test_binding_trigger_enforces_tenant_period_currency_and_preserves_history(pg_engine):
    with pg_engine.begin() as conn:
        facility_id, snapshot_id = _seed_facility(conn, org=ORG_A, counterparty=CP_A, instance="loan-a")
        _insert_calculation(
            conn,
            org=ORG_A,
            counterparty=CP_A,
            facility_id=facility_id,
            snapshot_id=snapshot_id,
            instance="loan-a",
        )
        saved = conn.execute(
            text("SELECT inputs->>'outstanding_amount', financed_emissions FROM app.financed_emissions")
        ).one()
        assert saved[0] == "750.00"

    with pg_engine.begin() as conn:
        facility_id, snapshot_id = conn.execute(
            text("SELECT facility_id, id FROM public.financing_position_snapshot LIMIT 1")
        ).one()
        with pytest.raises(DBAPIError):
            _insert_calculation(
                conn,
                org=ORG_B,
                counterparty=CP_B,
                facility_id=facility_id,
                snapshot_id=snapshot_id,
                instance="loan-a",
            )

    with pg_engine.begin() as conn:
        facility_id, snapshot_id = conn.execute(
            text(
                "SELECT facility_id, id FROM public.financing_position_snapshot WHERE organization_id = :org"
            ),
            {"org": ORG_A},
        ).one()
        with pytest.raises(DBAPIError):
            _insert_calculation(
                conn,
                org=ORG_A,
                counterparty=CP_A,
                facility_id=facility_id,
                snapshot_id=snapshot_id,
                instance="loan-a",
                currency="USD",
            )
        with pytest.raises(DBAPIError):
            _insert_calculation(
                conn,
                org=ORG_A,
                counterparty=CP_A,
                facility_id=facility_id,
                snapshot_id=snapshot_id,
                instance="loan-a",
                period_start="2025-02-01",
            )

    with pg_engine.begin() as conn:
        snapshot_id = conn.execute(
            text("SELECT id FROM public.financing_position_snapshot WHERE organization_id = :org"),
            {"org": ORG_A},
        ).scalar_one()
        replacement = uuid.uuid4()
        facility_id = conn.execute(
            text("SELECT facility_id FROM public.financing_position_snapshot WHERE id = :id"),
            {"id": snapshot_id},
        ).scalar_one()
        conn.execute(
            text(
                """
                INSERT INTO public.financing_position_snapshot (
                  id, organization_id, facility_id, reporting_year, period_start, period_end,
                  as_of_date, outstanding_amount, currency, source, is_effective,
                  supersedes_snapshot_id, correction_reason, corrected_by
                ) VALUES (
                  :id, :org, :facility, 2025, '2025-01-01', '2025-12-31',
                  '2025-12-30', 700.00, 'PKR', 'register_entry', true,
                  :previous, 'Corrected outstanding', :user
                )
                """
            ),
            {
                "id": replacement,
                "org": ORG_A,
                "facility": facility_id,
                "previous": snapshot_id,
                "user": USER_A,
            },
        )
        frozen = conn.execute(
            text(
                """
                SELECT inputs->>'outstanding_amount', financed_emissions, financing_outstanding_amount
                FROM app.financed_emissions
                WHERE financing_snapshot_id = :id
                """
            ),
            {"id": snapshot_id},
        ).one()
        assert frozen[0] == "750.00"
        assert str(frozen[2]) == "750.00"

    with pg_engine.begin() as conn:
        facility_id, snapshot_id = conn.execute(
            text(
                """
                SELECT facility_id, id FROM public.financing_position_snapshot
                WHERE organization_id = :org AND is_effective = false
                """
            ),
            {"org": ORG_A},
        ).one()
        with pytest.raises(DBAPIError):
            _insert_calculation(
                conn,
                org=ORG_A,
                counterparty=CP_A,
                facility_id=facility_id,
                snapshot_id=snapshot_id,
                instance="loan-a",
            )

    with pg_engine.begin() as conn:
        with pytest.raises(DBAPIError):
            conn.execute(
                text(
                    """
                    INSERT INTO public.financing_facility (
                      organization_id, counterparty_id, instance_key, facility_reference,
                      instrument_type, currency, status
                    ) VALUES (
                      :org, :cp, 'loan-a', 'FAC-OTHER', 'term_loan', 'PKR', 'active'
                    )
                    """
                ),
                {"org": ORG_A, "cp": CP_A},
            )

    apply_sql_file(pg_engine, ROLLBACK_0043)
    with pg_engine.begin() as conn:
        columns = conn.execute(
            text(
                """
                SELECT count(*) FROM information_schema.columns
                WHERE table_schema = 'app' AND table_name = 'financed_emissions'
                  AND column_name = 'financing_snapshot_id'
                """
            )
        ).scalar_one()
        assert columns == 0
        remaining = conn.execute(
            text("SELECT inputs->>'outstanding_amount', financed_emissions FROM app.financed_emissions")
        ).one()
        assert remaining[0] == "750.00"
        assert float(remaining[1]) == 12.5
