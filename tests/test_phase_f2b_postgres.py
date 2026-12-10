"""F.2B production and materials on disposable PostgreSQL. Never production."""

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
import fastapi_app.platform.production_models  # noqa: F401
import fastapi_app.platform.tenancy.models  # noqa: F401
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
APP_PASSWORD = "phase_f2b_only"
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
def phase_f2b():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    phase_url = _database_url(url, "rethink_phase_f2b")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = 'rethink_phase_f2b' AND pid <> pg_backend_pid()
                    """
                )
            )
            conn.execute(text("DROP DATABASE IF EXISTS rethink_phase_f2b"))
            conn.execute(text("CREATE DATABASE rethink_phase_f2b"))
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
        ):
            apply_sql_file(owner, MIGRATIONS / name)
        with owner.begin() as conn:
            conn.execute(text(f"ALTER ROLE rethink_app PASSWORD '{APP_PASSWORD}'"))
            conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, password_hash, email_confirmed)
                    VALUES
                      (:editor, 'editor.f2b@example.com', 'x', true),
                      (:viewer, 'viewer.f2b@example.com', 'x', true)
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
            _database_url(phase_url, "rethink_phase_f2b", "rethink_app", APP_PASSWORD),
            pool_size=1,
            max_overflow=0,
        )
        factory = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)
        install_tenant_guards(app_engine, factory)
        yield {"owner": owner, "factory": factory}
    finally:
        admin.dispose()
        stop()


def test_production_register_is_isolated_and_keeps_reported_quantities(phase_f2b):
    owner = phase_f2b["owner"]
    with owner.connect() as conn:
        forced = conn.execute(
            text(
                """
                SELECT relname, relforcerowsecurity
                FROM pg_class
                WHERE relname IN (
                  'industrial_products',
                  'industrial_materials',
                  'industrial_production_records',
                  'industrial_material_movements',
                  'industrial_operational_notes'
                )
                ORDER BY relname
                """
            )
        ).all()
        activities = conn.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
    assert [row[1] for row in forced] == [True, True, True, True, True]
    assert activities == 0

    db = phase_f2b["factory"]()
    try:
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        product_a = uuid.uuid4()
        product_b = uuid.uuid4()
        material_id = uuid.uuid4()
        db.execute(
            text(
                """
                INSERT INTO public.industrial_products (id, organization_id, code, name, production_unit)
                VALUES
                  (:a, :org, 'SYN-P1', 'Synthetic product one', 't'),
                  (:b, :org, 'SYN-P2', 'Synthetic product two', 't')
                """
            ),
            {"a": product_a, "b": product_b, "org": ORG_A},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_production_records (
                  organization_id, facility_id, product_id, period_start, period_end,
                  quantity_state, quantity, unit, quality_status, selected
                ) VALUES
                  (:org, :site, :product_a, '2026-02-01', '2026-02-28', 'reported', 12.50, 't', 'as_reported', true),
                  (:org, :site, :product_a, '2026-02-01', '2026-02-28', 'reported', 13.00, 't', 'as_reported', false),
                  (:org, :site, :product_b, '2026-02-01', '2026-02-28', 'missing', NULL, NULL, 'missing', false),
                  (:org, :site, :product_b, '2026-02-01', '2026-02-28', 'explicit_zero', 0, 't', 'explicit_zero', false)
                """
            ),
            {"org": ORG_A, "site": SITE_A, "product_a": product_a, "product_b": product_b},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_materials (
                  id, organization_id, code, name, category, measurement_unit
                ) VALUES (:id, :org, 'SYN-M1', 'Synthetic material', 'feedstock', 'kg')
                """
            ),
            {"id": material_id, "org": ORG_A},
        )
        db.execute(
            text(
                """
                INSERT INTO public.industrial_material_movements (
                  organization_id, facility_id, material_id, period_start, period_end,
                  movement_type, feed_class, quantity_state, quantity, unit, quantity_origin,
                  inventory_boundary, quality_status
                ) VALUES
                  (:org, :site, :material, '2026-02-01', '2026-02-28', 'opening_stock', 'not_applicable', 'reported', 10, 'kg', 'reported', 'site-store', 'as_reported'),
                  (:org, :site, :material, '2026-02-01', '2026-02-28', 'receipt', 'fresh', 'reported', 5, 'kg', 'reported', 'site-store', 'as_reported'),
                  (:org, :site, :material, '2026-02-01', '2026-02-28', 'receipt', 'recycled', 'reported', 1, 'kg', 'reported', 'site-store', 'as_reported'),
                  (:org, :site, :material, '2026-02-01', '2026-02-28', 'consumption', 'unknown', 'unknown', NULL, NULL, 'reported', 'site-store', 'unknown'),
                  (:org, :site, :material, '2026-02-01', '2026-02-28', 'transfer_in', 'not_applicable', 'explicit_zero', 0, 'kg', 'reported', 'site-store', 'explicit_zero'),
                  (:org, :site, :material, '2026-02-01', '2026-02-28', 'adjustment_increase', 'not_applicable', 'reported', 1, 'kg', 'reported', 'site-store', 'as_reported'),
                  (:org, :site, :material, '2026-02-01', '2026-02-28', 'closing_stock', 'not_applicable', 'reported', 16, 'kg', 'reported', 'site-store', 'as_reported')
                """
            ),
            {"org": ORG_A, "site": SITE_A, "material": material_id},
        )
        db.commit()
        stored = db.execute(
            text(
                """
                SELECT quantity_state, quantity::text
                FROM public.industrial_production_records
                WHERE quantity_state IN ('missing', 'explicit_zero')
                ORDER BY quantity_state
                """
            )
        ).all()
        assert stored == [("explicit_zero", "0"), ("missing", None)]
        with pytest.raises((DBAPIError, IntegrityError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_production_records (
                      organization_id, facility_id, product_id, period_start, period_end,
                      quantity_state, quantity, unit, quality_status
                    ) VALUES (
                      :org, :site, :product, '2026-02-01', '2026-02-28', 'reported', NULL, 't', 'as_reported'
                    )
                    """
                ),
                {"org": ORG_A, "site": SITE_A, "product": product_a},
            )
            db.commit()
        db.rollback()
        with pytest.raises((DBAPIError, IntegrityError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_material_movements (
                      organization_id, facility_id, material_id, period_start, period_end,
                      movement_type, feed_class, quantity_state, quantity, unit, quantity_origin,
                      inventory_boundary, quality_status
                    ) VALUES (
                      :org, :site, :material, '2026-02-01', '2026-02-28',
                      'receipt', 'fresh', 'reported', 1, 'kg', 'inferred', 'site-store', 'as_reported'
                    )
                    """
                ),
                {"org": ORG_A, "site": SITE_A, "material": material_id},
            )
            db.commit()
        db.rollback()
        with pytest.raises((DBAPIError, IntegrityError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_production_records (
                      organization_id, facility_id, product_id, period_start, period_end,
                      quantity_state, quantity, unit, quality_status
                    ) VALUES (
                      :org, :site, :product, '2026-02-01', '2026-02-28', 'reported', 1, 't', 'as_reported'
                    )
                    """
                ),
                {"org": ORG_A, "site": SITE_B, "product": product_a},
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_VIEWER, organization_id=ORG_A)
        visible = db.execute(text("SELECT count(*) FROM public.industrial_products")).scalar()
        assert visible == 2
        with pytest.raises((DBAPIError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_products (organization_id, code, name, production_unit)
                    VALUES (:org, 'NO', 'Denied', 't')
                    """
                ),
                {"org": ORG_A},
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_B)
        hidden = db.execute(text("SELECT count(*) FROM public.industrial_production_records")).scalar()
        assert hidden == 0
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        with pytest.raises((DBAPIError, ProgrammingError), match="industrial register rows are retained"):
            db.execute(text("DELETE FROM public.industrial_production_records"))
            db.commit()
        db.rollback()
        still = db.execute(text("SELECT count(*) FROM public.industrial_production_records")).scalar()
        movements = db.execute(text("SELECT count(*) FROM public.industrial_material_movements")).scalar()
        emissions = db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert still == 4
        assert movements == 7
        assert emissions == 0
    finally:
        db.close()

    with pytest.raises(Exception, match="refusing to drop them"):
        apply_sql_file(owner, MIGRATIONS / "0030_industrial_production_materials_rollback.sql")
