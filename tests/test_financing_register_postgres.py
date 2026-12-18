"""Disposable PostgreSQL checks for financing register API + migrations 0035/0036.

Does not use DATABASE_URL. Skips when portable Postgres cannot start.
"""

from __future__ import annotations

import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from fastapi_app.financing_register import service as financing_service
from fastapi_app.financing_register.models import FinancingFacility, FinancingPositionSnapshot
from fastapi_app.portfolio_models import Counterparty
from tests.pg_isolated import apply_sql_file, is_isolated_url, is_production_url, start_isolated_postgres

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0035 = ROOT / "db" / "migrations" / "0035_financing_register.sql"
MIGRATION_0036 = ROOT / "db" / "migrations" / "0036_financing_register_idempotency.sql"
ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
USER_A = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")
CP_A = uuid.UUID("11111111-1111-1111-1111-111111111111")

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
  inputs jsonb NOT NULL DEFAULT '{{}}'::jsonb,
  status text NOT NULL DEFAULT 'completed'
);
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rethink_app') THEN
    CREATE ROLE rethink_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  ELSE
    ALTER ROLE rethink_app NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;
CREATE OR REPLACE FUNCTION app.current_organization_id()
RETURNS uuid LANGUAGE sql STABLE AS $$
  SELECT CASE
    WHEN current_setting('app.current_organization_id', true)
         ~* '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$'
    THEN current_setting('app.current_organization_id', true)::uuid
    ELSE NULL
  END
$$;
CREATE OR REPLACE FUNCTION app.current_user_id()
RETURNS uuid LANGUAGE sql STABLE AS $$
  SELECT CASE
    WHEN current_setting('app.current_user_id', true)
         ~* '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$'
    THEN current_setting('app.current_user_id', true)::uuid
    ELSE NULL
  END
$$;
CREATE OR REPLACE FUNCTION app.active_membership_role(p_org uuid)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT uo.role
  FROM public.user_organizations uo
  WHERE uo.organization_id = p_org
    AND uo.user_id = app.current_user_id()
    AND (uo.status IS NULL OR btrim(uo.status) = '' OR lower(uo.status) = 'active')
  LIMIT 1
$$;
CREATE OR REPLACE FUNCTION app.is_active_member(p_org uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT app.active_membership_role(p_org) IS NOT NULL
$$;
CREATE OR REPLACE FUNCTION app.membership_can_edit(p_org uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE
    WHEN lower(coalesce(app.active_membership_role(p_org), '')) IN ('admin', 'owner') THEN true
    WHEN EXISTS (
      SELECT 1 FROM public.user_organizations uo
      WHERE uo.organization_id = p_org AND uo.user_id = app.current_user_id()
        AND (uo.permissions ? 'can_edit_activities')
    ) THEN coalesce((
      SELECT (uo.permissions->>'can_edit_activities')::boolean
      FROM public.user_organizations uo
      WHERE uo.organization_id = p_org AND uo.user_id = app.current_user_id()
      LIMIT 1
    ), false)
    ELSE lower(coalesce(app.active_membership_role(p_org), '')) IN ('editor', 'user')
  END
$$;
INSERT INTO public.organizations (id, name) VALUES ('{ORG_A}', 'Org A');
INSERT INTO public.users (id, email, password_hash) VALUES ('{USER_A}', 'editor@example.com', 'x');
INSERT INTO public.user_organizations (user_id, organization_id, role, status, permissions)
VALUES ('{USER_A}', '{ORG_A}', 'editor', 'active', '{{"can_edit_activities": true}}');
INSERT INTO public.counterparties (id, organization_id, user_id, name, sector, geography, counterparty_type)
VALUES ('{CP_A}', '{ORG_A}', '{USER_A}', 'Borrower A', 'Manufacturing', 'PK', 'corporate');
"""


@pytest.fixture(scope="module")
def pg_engine(tmp_path_factory):
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
    if is_production_url(url) or not is_isolated_url(url):
        stop()
        pytest.fail("Refusing production or non-isolated database URL")
    engine = create_engine(url)
    bootstrap_path = tmp_path_factory.mktemp("financing") / "bootstrap.sql"
    bootstrap_path.write_text(BOOTSTRAP, encoding="utf-8")
    try:
        apply_sql_file(engine, bootstrap_path)
        apply_sql_file(engine, MIGRATION_0035)
        apply_sql_file(engine, MIGRATION_0036)
        yield engine
    finally:
        engine.dispose()
        stop()


def test_migrations_and_concurrent_allocations(pg_engine):
    Session = sessionmaker(bind=pg_engine)
    db = Session()
    try:
        db.execute(
            text("SELECT set_config('app.current_organization_id', :org, false)"),
            {"org": str(ORG_A)},
        )
        db.execute(
            text("SELECT set_config('app.current_user_id', :user, false)"),
            {"user": str(USER_A)},
        )
        payload = {
            "counterparty_id": CP_A,
            "facility_reference": "FAC-PG-1",
            "instrument_type": "term_loan",
            "currency": "PKR",
            "status": "active",
            "initial_snapshot": {
                "reporting_year": 2026,
                "period_start": "2026-01-01",
                "period_end": "2026-12-31",
                "as_of_date": "2026-12-31",
                "committed_amount": Decimal("1000.00"),
                "outstanding_amount": Decimal("1000.00"),
            },
        }
        facility = financing_service.create_facility(db, ORG_A, USER_A, payload, "pg-idem-1")
        facility_id = uuid.UUID(str(facility["id"]))
        snapshot_id = uuid.UUID(str(facility["latest_effective_snapshot"]["id"]))

        replay = financing_service.create_facility(db, ORG_A, USER_A, payload, "pg-idem-1")
        assert str(replay["id"]) == str(facility_id)
        with pytest.raises(HTTPException) as conflicting:
            financing_service.create_facility(
                db, ORG_A, USER_A, {**payload, "facility_reference": "FAC-PG-OTHER"}, "pg-idem-1"
            )
        assert conflicting.value.status_code == 409

        errors: list[str] = []

        def _hold():
            s = Session()
            try:
                s.execute(text("SELECT set_config('app.current_organization_id', :org, true)"), {"org": str(ORG_A)})
                s.execute(text("SELECT set_config('app.current_user_id', :user, true)"), {"user": str(USER_A)})
                s.execute(text("BEGIN"))
                s.execute(
                    text(
                        """
                        INSERT INTO public.financing_activity_allocation (
                          organization_id, facility_id, snapshot_id, label, share, amount_kind
                        ) VALUES (:org, :fac, :snap, 'hold', 0.60, 'committed')
                        """
                    ),
                    {"org": str(ORG_A), "fac": str(facility_id), "snap": str(snapshot_id)},
                )
                s.execute(text("SELECT pg_sleep(2)"))
                s.execute(text("COMMIT"))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
                s.rollback()
            finally:
                s.close()

        worker = threading.Thread(target=_hold)
        worker.start()
        deadline = time.time() + 10
        while time.time() < deadline:
            waiting = db.execute(
                text("SELECT count(*) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(2)%' AND state = 'active'")
            ).scalar()
            if int(waiting or 0) > 0:
                break
            time.sleep(0.1)
        race_rejected = False
        try:
            db.execute(text("SELECT set_config('app.current_organization_id', :org, true)"), {"org": str(ORG_A)})
            db.execute(text("SELECT set_config('app.current_user_id', :user, true)"), {"user": str(USER_A)})
            db.execute(
                text(
                    """
                    INSERT INTO public.financing_activity_allocation (
                      organization_id, facility_id, snapshot_id, label, share, amount_kind
                    ) VALUES (:org, :fac, :snap, 'race', 0.60, 'committed')
                    """
                ),
                {"org": str(ORG_A), "fac": str(facility_id), "snap": str(snapshot_id)},
            )
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            assert "allocation shares exceed one" in str(exc)
            race_rejected = True
        worker.join(timeout=15)
        hold_rejected = any("allocation shares exceed one" in item for item in errors)
        assert race_rejected or hold_rejected, f"Concurrent over-allocation was accepted: {errors}"
        share_total = db.execute(
            text(
                """
                SELECT coalesce(sum(share), 0)
                FROM public.financing_activity_allocation
                WHERE snapshot_id = :snap AND amount_kind = 'committed'
                """
            ),
            {"snap": str(snapshot_id)},
        ).scalar()
        assert Decimal(str(share_total)) <= Decimal("1")

        count = db.execute(
            text(
                "SELECT count(*) FROM public.financing_facility WHERE organization_id = :org"
            ),
            {"org": str(ORG_A)},
        ).scalar()
        assert int(count) == 1
        assert db.query(FinancingPositionSnapshot).filter_by(facility_id=facility_id).count() >= 1
        assert db.query(Counterparty).filter_by(id=CP_A).one().organization_id == ORG_A
        assert db.query(FinancingFacility).filter_by(id=facility_id).one().idempotency_key == "pg-idem-1"
    finally:
        db.close()
