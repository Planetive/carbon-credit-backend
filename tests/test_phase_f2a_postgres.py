"""F.2A register on disposable PostgreSQL. Never production."""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import sessionmaker

import fastapi_app.auth_models  # noqa: F401
import fastapi_app.factor_library_models  # noqa: F401
import fastapi_app.factor_models  # noqa: F401
import fastapi_app.ghg_models  # noqa: F401
import fastapi_app.platform.tenancy.models  # noqa: F401
from fastapi_app.db import bind_request_context, install_tenant_guards
from tests.pg_isolated import (
    apply_sql_file,
    is_isolated_url,
    is_production_url,
    make_engine,
    start_isolated_postgres,
)
from sqlalchemy import create_engine
from fastapi_app.db import Base

BACKEND = Path(__file__).resolve().parents[1]
MIGRATIONS = BACKEND / "db" / "migrations"
APP_PASSWORD = "phase_f2a_only"
ORG_A = uuid.UUID("12121212-1212-1212-1212-121212121212")
ORG_B = uuid.UUID("34343434-3434-3434-3434-343434343434")
USER_EDITOR = uuid.UUID("56565656-5656-5656-5656-565656565656")
USER_VIEWER = uuid.UUID("78787878-7878-7878-7878-787878787878")


def _database_url(url: str, database: str, user: str | None = None, password: str | None = None) -> str:
    parsed = urlparse(url)
    hostname = parsed.hostname or "127.0.0.1"
    port = f":{parsed.port}" if parsed.port else ""
    auth = parsed.netloc.rsplit("@", 1)[0]
    if user is not None:
        auth = f"{user}:{password or ''}"
    return urlunparse(parsed._replace(netloc=f"{auth}@{hostname}{port}", path=f"/{database}"))


@pytest.fixture(scope="module")
def phase_f2a():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    phase_url = _database_url(url, "rethink_phase_f2a")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = 'rethink_phase_f2a' AND pid <> pg_backend_pid()
                    """
                )
            )
            conn.execute(text("DROP DATABASE IF EXISTS rethink_phase_f2a"))
            conn.execute(text("CREATE DATABASE rethink_phase_f2a"))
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
        ):
            apply_sql_file(owner, MIGRATIONS / name)
        with owner.begin() as conn:
            conn.execute(text(f"ALTER ROLE rethink_app PASSWORD '{APP_PASSWORD}'"))
            conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, password_hash, email_confirmed)
                    VALUES
                      (:editor, 'editor.f2a@example.com', 'x', true),
                      (:viewer, 'viewer.f2a@example.com', 'x', true)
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
                {
                    "site_a": uuid.UUID("abababab-abab-abab-abab-abababababab"),
                    "site_b": uuid.UUID("cdcdcdcd-cdcd-cdcd-cdcd-cdcdcdcdcdcd"),
                    "org_a": ORG_A,
                    "org_b": ORG_B,
                },
            )
        app_engine = make_engine(
            _database_url(phase_url, "rethink_phase_f2a", "rethink_app", APP_PASSWORD),
            pool_size=1,
            max_overflow=0,
        )
        factory = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)
        install_tenant_guards(app_engine, factory)
        yield {"owner": owner, "factory": factory}
    finally:
        admin.dispose()
        stop()


def test_register_is_isolated_and_retains_rows(phase_f2a):
    owner = phase_f2a["owner"]
    with owner.connect() as conn:
        forced = conn.execute(
            text(
                """
                SELECT relname, relforcerowsecurity
                FROM pg_class
                WHERE relname IN (
                  'industrial_equipment',
                  'industrial_equipment_status',
                  'industrial_meters',
                  'industrial_process_streams'
                )
                ORDER BY relname
                """
            )
        ).all()
        activities = conn.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
    assert [row[1] for row in forced] == [True, True, True, True]
    assert activities == 0

    db = phase_f2a["factory"]()
    try:
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        equipment_id = uuid.uuid4()
        db.execute(
            text(
                """
                INSERT INTO public.industrial_equipment (
                  id, organization_id, facility_id, code, name, category, equipment_type, operating_status
                ) VALUES (
                  :id, :org, 'abababab-abab-abab-abab-abababababab', 'BLR-A', 'Synthetic boiler',
                  'boiler', 'package', 'operating'
                )
                """
            ),
            {"id": equipment_id, "org": ORG_A},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_equipment_status (
                  organization_id, equipment_id, operating_status, effective_on
                ) VALUES (:org, :equipment, 'operating', '2025-01-01')
                """
            ),
            {"org": ORG_A, "equipment": equipment_id},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_meters (
                  organization_id, facility_id, equipment_id, source_key, name, medium,
                  measurement_type, unit, transmitter_state
                ) VALUES
                  (:org, 'abababab-abab-abab-abab-abababababab', :equipment, 'SYN-STEAM', 'Steam', 'steam', 'flow', 't/h', 'installed'),
                  (:org, 'abababab-abab-abab-abab-abababababab', :equipment, 'SYN-GAS', 'Gas', 'gas', 'interval_quantity', 'unknown', 'unknown')
                """
            ),
            {"org": ORG_A, "equipment": equipment_id},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_process_streams (
                  organization_id, facility_id, equipment_id, meter_id, stream_role, transmitter_state
                ) VALUES (
                  :org, 'abababab-abab-abab-abab-abababababab', :equipment, NULL, 'outlet_offgas', 'absent'
                )
                """
            ),
            {"org": ORG_A, "equipment": equipment_id},
        )
        db.commit()
        bind_request_context(db, user_id=USER_VIEWER, organization_id=ORG_A)
        visible = db.execute(text("SELECT count(*) FROM public.industrial_equipment")).scalar()
        assert visible == 1
        with pytest.raises((DBAPIError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_equipment (
                      organization_id, facility_id, code, name, category, equipment_type, operating_status
                    ) VALUES (
                      :org, 'abababab-abab-abab-abab-abababababab', 'NO', 'Denied', 'boiler', 'package', 'operating'
                    )
                    """
                ),
                {"org": ORG_A},
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_B)
        hidden = db.execute(text("SELECT count(*) FROM public.industrial_equipment")).scalar()
        assert hidden == 0
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        with pytest.raises((DBAPIError, ProgrammingError), match="industrial register rows are retained"):
            db.execute(text("DELETE FROM public.industrial_equipment"))
            db.commit()
        db.rollback()
        still = db.execute(text("SELECT count(*) FROM public.industrial_meters")).scalar()
        absent = db.execute(
            text(
                """
                SELECT meter_id IS NULL
                FROM public.industrial_process_streams
                WHERE transmitter_state = 'absent'
                """
            )
        ).scalar()
        unknown = db.execute(
            text("SELECT unit FROM public.industrial_meters WHERE source_key = 'SYN-GAS'")
        ).scalar()
        emissions = db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert still == 2
        assert absent is True
        assert unknown == "unknown"
        assert emissions == 0
    finally:
        db.close()

    with pytest.raises(Exception, match="refusing to drop equipment or meters"):
        apply_sql_file(owner, MIGRATIONS / "0029_industrial_register_rollback.sql")
