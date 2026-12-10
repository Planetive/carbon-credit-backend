"""F.2C fuel and electricity on disposable PostgreSQL. Never production."""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.orm import sessionmaker

import fastapi_app.auth_models  # noqa: F401
import fastapi_app.factor_library_models  # noqa: F401
import fastapi_app.factor_models  # noqa: F401
import fastapi_app.ghg_models  # noqa: F401
import fastapi_app.platform.energy_models  # noqa: F401
import fastapi_app.platform.industrial_models  # noqa: F401
import fastapi_app.platform.production_models  # noqa: F401
import fastapi_app.platform.tenancy.models  # noqa: F401
import fastapi_app.portfolio_models  # noqa: F401
from fastapi_app.db import Base, bind_request_context, install_tenant_guards
from tests.pg_isolated import (
    apply_sql_file,
    is_isolated_url,
    is_production_url,
    make_engine,
    start_isolated_postgres,
)

BACKEND = Path(__file__).resolve().parents[1]
MIGRATIONS = BACKEND / "db" / "migrations"
APP_PASSWORD = "phase_f2c_only"
ORG_A = uuid.UUID("12121212-1212-1212-1212-121212121212")
ORG_B = uuid.UUID("34343434-3434-3434-3434-343434343434")
USER_EDITOR = uuid.UUID("56565656-5656-5656-5656-565656565656")
USER_VIEWER = uuid.UUID("78787878-7878-7878-7878-787878787878")
SITE_A = uuid.UUID("abababab-abab-abab-abab-abababababab")
SITE_B = uuid.UUID("cdcdcdcd-cdcd-cdcd-cdcd-cdcdcdcdcdcd")


def _database_url(url: str, database: str, user: str | None = None, password: str | None = None) -> str:
    parsed = urlparse(url)
    hostname = parsed.hostname or "127.0.0.1"
    port = f":{parsed.port}" if parsed.port else ""
    auth = parsed.netloc.rsplit("@", 1)[0]
    if user is not None:
        auth = f"{user}:{password or ''}"
    return urlunparse(parsed._replace(netloc=f"{auth}@{hostname}{port}", path=f"/{database}"))


@pytest.fixture(scope="module")
def phase_f2c():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    phase_url = _database_url(url, "rethink_phase_f2c")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = 'rethink_phase_f2c' AND pid <> pg_backend_pid()
                    """
                )
            )
            conn.execute(text("DROP DATABASE IF EXISTS rethink_phase_f2c"))
            conn.execute(text("CREATE DATABASE rethink_phase_f2c"))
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
            "0028_calculator_preferences.sql",
            "0029_industrial_register.sql",
            "0030_industrial_production_materials.sql",
            "0031_industrial_fuel_electricity.sql",
        ):
            apply_sql_file(owner, MIGRATIONS / name)
        with owner.begin() as conn:
            conn.execute(text(f"ALTER ROLE rethink_app PASSWORD '{APP_PASSWORD}'"))
            conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, password_hash, email_confirmed)
                    VALUES
                      (:editor, 'editor.f2c@example.com', 'x', true),
                      (:viewer, 'viewer.f2c@example.com', 'x', true)
                    """
                ),
                {"editor": USER_EDITOR, "viewer": USER_VIEWER},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.organizations (id, name, created_by)
                    VALUES (:org_a, 'Synthetic Plant A', :editor), (:org_b, 'Synthetic Plant B', :editor)
                    """
                ),
                {"org_a": ORG_A, "org_b": ORG_B, "editor": USER_EDITOR},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.user_organizations (id, user_id, organization_id, role, status)
                    VALUES
                      (:a, :editor, :org_a, 'admin', 'active'),
                      (:b, :viewer, :org_a, 'viewer', 'active'),
                      (:c, :editor, :org_b, 'admin', 'active')
                    """
                ),
                {
                    "a": uuid.uuid4(),
                    "b": uuid.uuid4(),
                    "c": uuid.uuid4(),
                    "editor": USER_EDITOR,
                    "viewer": USER_VIEWER,
                    "org_a": ORG_A,
                    "org_b": ORG_B,
                },
            )
            conn.execute(
                text(
                    """
                    INSERT INTO public.facilities (id, organization_id, name, country_code, status)
                    VALUES
                      (:site_a, :org_a, 'Synthetic site A', 'PK', 'active'),
                      (:site_b, :org_b, 'Synthetic site B', 'PK', 'active')
                    """
                ),
                {"site_a": SITE_A, "site_b": SITE_B, "org_a": ORG_A, "org_b": ORG_B},
            )
        app_engine = make_engine(
            _database_url(phase_url, "rethink_phase_f2c", "rethink_app", APP_PASSWORD),
            pool_size=1,
            max_overflow=0,
        )
        factory = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)
        install_tenant_guards(app_engine, factory)
        yield {"owner": owner, "factory": factory}
    finally:
        admin.dispose()
        stop()


def test_fuel_and_electricity_are_isolated_and_keep_reported_values(phase_f2c):
    owner = phase_f2c["owner"]
    with owner.connect() as conn:
        forced = conn.execute(
            text(
                """
                SELECT relname, relforcerowsecurity
                FROM pg_class
                WHERE relname IN (
                  'industrial_fuel_records',
                  'industrial_electricity_records',
                  'industrial_meter_readings',
                  'industrial_operating_records'
                )
                ORDER BY relname
                """
            )
        ).all()
        activities = conn.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
    assert [row[1] for row in forced] == [True, True, True, True]
    assert activities == 0

    db = phase_f2c["factory"]()
    try:
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        equipment_id = uuid.uuid4()
        meter_id = uuid.uuid4()
        db.execute(
            text(
                """
                INSERT INTO public.industrial_equipment (
                  id, organization_id, facility_id, code, name, category, equipment_type, operating_status
                ) VALUES (
                  :id, :org, :site, 'EQ-1', 'Synthetic boiler', 'boiler', 'package', 'operating'
                )
                """
            ),
            {"id": equipment_id, "org": ORG_A, "site": SITE_A},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_meters (
                  id, organization_id, facility_id, equipment_id, source_key, name, medium,
                  measurement_type, unit, transmitter_state
                ) VALUES (
                  :id, :org, :site, :equipment, 'MTR-A', 'Synthetic meter', 'gas',
                  'cumulative_register', 'reported', 'installed'
                )
                """
            ),
            {"id": meter_id, "org": ORG_A, "site": SITE_A, "equipment": equipment_id},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_fuel_records (
                  organization_id, facility_id, equipment_id, meter_id, period_start, period_end,
                  source_series, fuel_code, fuel_name, fuel_family, record_class, energy_basis,
                  volume_state, volume_quantity, volume_unit,
                  mass_state, mass_quantity, mass_unit,
                  calorific_state, calorific_quantity, calorific_unit,
                  energy_state, energy_quantity, energy_unit,
                  quality_status
                ) VALUES
                  (
                    :org, :site, :equipment, :meter, '2026-02-01', '2026-02-28',
                    'SERIES-A', 'NG', 'Synthetic gas', 'natural_gas', 'consumption', 'hhv_gcv',
                    'reported', 10, 'm3',
                    'missing', NULL, NULL,
                    'reported', 2, 'MJ/m3',
                    'reported', 7, 'MJ',
                    'as_reported'
                  ),
                  (
                    :org, :site, :equipment, :meter, '2026-02-01', '2026-02-28',
                    'SERIES-B', 'NG-B', 'Synthetic gas', 'natural_gas', 'consumption', 'ncv',
                    'reported', 10, 'm3',
                    'missing', NULL, NULL,
                    'unknown', NULL, NULL,
                    'missing', NULL, NULL,
                    'suspected_duplicate'
                  ),
                  (
                    :org, :site, NULL, NULL, '2026-02-01', '2026-02-28',
                    'SERIES-D', 'DSL', 'Synthetic diesel', 'diesel', 'purchase', 'unknown',
                    'reported', 6, 'L',
                    'reported', 5, 'kg',
                    'missing', NULL, NULL,
                    'missing', NULL, NULL,
                    'as_reported'
                  ),
                  (
                    :org, :site, NULL, NULL, '2026-02-01', '2026-02-28',
                    'SERIES-Z', 'NG-Z', 'Synthetic gas', 'natural_gas', 'consumption', 'unknown',
                    'explicit_zero', 0, 'm3',
                    'missing', NULL, NULL,
                    'missing', NULL, NULL,
                    'missing', NULL, NULL,
                    'as_reported'
                  )
                """
            ),
            {"org": ORG_A, "site": SITE_A, "equipment": equipment_id, "meter": meter_id},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_electricity_records (
                  organization_id, facility_id, meter_id, period_start, period_end, source_series,
                  electricity_role, reading_band, quantity_state, quantity, unit, quality_status
                ) VALUES
                  (:org, :site, :meter, '2026-02-01', '2026-02-28', 'REG-1', 'purchased', 'total', 'reported', 55, 'reported-unit', 'as_reported'),
                  (:org, :site, :meter, '2026-02-01', '2026-02-28', 'REG-1', 'onsite_generated', 'total', 'reported', 40, 'reported-unit', 'as_reported'),
                  (:org, :site, NULL, '2026-02-01', '2026-02-28', 'REG-BLANK', 'purchased', 'total', 'unknown', NULL, NULL, 'pending_review')
                """
            ),
            {"org": ORG_A, "site": SITE_A, "meter": meter_id},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_meter_readings (
                  organization_id, facility_id, meter_id, period_start, period_end, read_on,
                  source_series, reading_band, quantity_state, quantity, unit, quality_status
                ) VALUES
                  (:org, :site, :meter, '2026-01-01', '2026-01-31', '2026-01-31', 'REG-1', 'total', 'reported', 100, 'reported-unit', 'as_reported'),
                  (:org, :site, :meter, '2026-02-01', '2026-02-28', '2026-02-28', 'REG-1', 'total', 'reported', 140, 'reported-unit', 'as_reported')
                """
            ),
            {"org": ORG_A, "site": SITE_A, "meter": meter_id},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_operating_records (
                  organization_id, facility_id, equipment_id, period_start, period_end, source_series,
                  record_kind, quantity_state, quantity, unit, quality_status
                ) VALUES (
                  :org, :site, :equipment, '2026-02-01', '2026-02-28', 'STEAM-1',
                  'steam_generation', 'reported', 3, 't', 'as_reported'
                )
                """
            ),
            {"org": ORG_A, "site": SITE_A, "equipment": equipment_id},
        )
        db.commit()
        stored = db.execute(
            text(
                """
                SELECT source_series, volume_quantity::text, calorific_quantity::text, energy_quantity::text,
                       mass_quantity::text, mass_unit
                FROM public.industrial_fuel_records
                WHERE source_series IN ('SERIES-A', 'SERIES-D', 'SERIES-Z')
                ORDER BY source_series
                """
            )
        ).all()
        assert stored[0] == ("SERIES-A", "10", "2", "7", None, None)
        assert stored[1] == ("SERIES-D", "6", None, None, "5", "kg")
        assert stored[2][1] == "0"
        blank = db.execute(
            text("SELECT unit FROM public.industrial_electricity_records WHERE source_series = 'REG-BLANK'")
        ).scalar()
        assert blank is None
        roles = db.execute(
            text("SELECT electricity_role FROM public.industrial_electricity_records ORDER BY electricity_role")
        ).scalars().all()
        assert roles == ["onsite_generated", "purchased", "purchased"]
        with pytest.raises((DBAPIError, IntegrityError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_fuel_records (
                      organization_id, facility_id, period_start, period_end, source_series,
                      fuel_code, fuel_name, fuel_family, record_class, energy_basis,
                      volume_state, volume_quantity, volume_unit,
                      mass_state, calorific_state, energy_state, quality_status
                    ) VALUES (
                      :org, :site, '2026-02-01', '2026-02-28', 'SERIES-X',
                      'NG', 'Synthetic gas', 'natural_gas', 'consumption', 'hhv_gcv',
                      'reported', 1, 'm3', 'missing', 'missing', 'missing', 'as_reported'
                    )
                    """
                ),
                {"org": ORG_A, "site": SITE_B},
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_VIEWER, organization_id=ORG_A)
        visible = db.execute(text("SELECT count(*) FROM public.industrial_fuel_records")).scalar()
        assert visible == 4
        with pytest.raises((DBAPIError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_operating_records (
                      organization_id, facility_id, period_start, period_end, source_series,
                      record_kind, quantity_state, quantity, unit, quality_status
                    ) VALUES (
                      :org, :site, '2026-02-01', '2026-02-28', 'HOURS',
                      'operating_hours', 'reported', 1, 'h', 'as_reported'
                    )
                    """
                ),
                {"org": ORG_A, "site": SITE_A},
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_B)
        hidden = db.execute(text("SELECT count(*) FROM public.industrial_fuel_records")).scalar()
        assert hidden == 0
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        with pytest.raises((DBAPIError, ProgrammingError), match="industrial register rows are retained"):
            db.execute(text("DELETE FROM public.industrial_fuel_records"))
            db.commit()
        db.rollback()
        still = db.execute(text("SELECT count(*) FROM public.industrial_fuel_records")).scalar()
        power = db.execute(text("SELECT count(*) FROM public.industrial_electricity_records")).scalar()
        emissions = db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert still == 4
        assert power == 3
        assert emissions == 0
    finally:
        db.close()

    with pytest.raises(Exception, match="refusing to drop them"):
        apply_sql_file(owner, MIGRATIONS / "0031_industrial_fuel_electricity_rollback.sql")
