"""F.2D import tables on disposable PostgreSQL. Never production."""

from __future__ import annotations

import io
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse, urlunparse

import pytest
from openpyxl import Workbook
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.orm import sessionmaker

import fastapi_app.auth_models  # noqa: F401
import fastapi_app.ghg_models  # noqa: F401
import fastapi_app.platform.energy_models  # noqa: F401
import fastapi_app.platform.import_models  # noqa: F401
import fastapi_app.platform.industrial_models  # noqa: F401
import fastapi_app.platform.production_models  # noqa: F401
import fastapi_app.platform.tenancy.models  # noqa: F401
import fastapi_app.portfolio_models  # noqa: F401
from fastapi_app.db import Base, bind_request_context, install_tenant_guards
from fastapi_app.platform.imports import MappingIn, _advisory, persist_import
from tests.pg_isolated import (
    apply_sql_file,
    is_isolated_url,
    is_production_url,
    make_engine,
    start_isolated_postgres,
)

BACKEND = Path(__file__).resolve().parents[1]
MIGRATIONS = BACKEND / "db" / "migrations"
APP_PASSWORD = "phase_f2d_only"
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


def _workbook() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Operations"
    sheet.append(["Code", "Name", "Period", "Quantity", "Unit"])
    sheet.append(["P-1", "Synthetic product", "2026-01-01", 50, "t"])
    sheet.append(["P-2", "Synthetic product two", "2026-01-01", 30, "t"])
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


@pytest.fixture(scope="module")
def phase_f2d():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated database URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    phase_url = _database_url(url, "rethink_phase_f2d")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = 'rethink_phase_f2d' AND pid <> pg_backend_pid()
                    """
                )
            )
            conn.execute(text("DROP DATABASE IF EXISTS rethink_phase_f2d"))
            conn.execute(text("CREATE DATABASE rethink_phase_f2d"))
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
            "0032_industrial_import.sql",
            "0033_industrial_import_identity.sql",
        ):
            apply_sql_file(owner, MIGRATIONS / name)
        with owner.begin() as conn:
            conn.execute(text(f"ALTER ROLE rethink_app PASSWORD '{APP_PASSWORD}'"))
            conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, password_hash, email_confirmed)
                    VALUES
                      (:editor, 'editor.f2d@example.com', 'x', true),
                      (:viewer, 'viewer.f2d@example.com', 'x', true)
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
            _database_url(phase_url, "rethink_phase_f2d", "rethink_app", APP_PASSWORD),
            pool_size=2,
            max_overflow=0,
        )
        factory = sessionmaker(bind=app_engine, autoflush=False, expire_on_commit=False)
        install_tenant_guards(app_engine, factory)
        yield {"owner": owner, "factory": factory}
    finally:
        admin.dispose()
        stop()


def test_import_rows_stay_isolated_and_duplicate_identity_rolls_back(phase_f2d):
    owner = phase_f2d["owner"]
    with owner.connect() as conn:
        forced = conn.execute(
            text(
                """
                SELECT relname, relforcerowsecurity
                FROM pg_class
                WHERE relname IN (
                  'industrial_import_files',
                  'industrial_import_mappings',
                  'industrial_import_batches',
                  'industrial_source_values',
                  'industrial_import_revisions'
                )
                ORDER BY relname
                """
            )
        ).all()
        activities = conn.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
    assert [row[1] for row in forced] == [True, True, True, True, True]
    assert activities == 0

    db = phase_f2d["factory"]()
    try:
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        content = _workbook()
        stored = fastapi_app.platform.import_models.IndustrialImportFile(
            organization_id=ORG_A,
            content_sha256="a" * 64,
            original_filename="synthetic.xlsx",
            byte_size=len(content),
            content=content,
            created_by=USER_EDITOR,
        )
        db.add(stored)
        db.flush()
        mapping = MappingIn(
            name="synthetic-production",
            record_type="production",
            sheet_name="Operations",
            header_row=1,
            columns={
                "product_code": "A",
                "product_name": "B",
                "period": "C",
                "quantity": "D",
                "unit": "E",
            },
        )
        ctx = SimpleNamespace(user=SimpleNamespace(id=USER_EDITOR), organization_id=ORG_A, role="admin")
        _advisory(db, f"{ORG_A}:{SITE_A}:synthetic-production:production")
        result = persist_import(db, ctx, stored, SITE_A, mapping)
        db.commit()
        assert result["created_count"] == 2
        quantities = db.execute(
            text("SELECT quantity::text FROM public.industrial_production_records ORDER BY quantity")
        ).scalars().all()
        assert quantities == ["30", "50"]
        emissions = db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar()
        assert emissions == 0

        with pytest.raises((DBAPIError, IntegrityError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_production_records (
                      organization_id, facility_id, product_id, period_start, period_end,
                      quantity_state, quantity, unit, quality_status, selected
                    )
                    SELECT :org, :site, product_id, '2026-06-01', '2026-06-30',
                           'reported', 1, 't', 'as_reported', false
                    FROM public.industrial_products
                    WHERE organization_id = :org
                    LIMIT 1
                    """
                ),
                {"org": ORG_A, "site": SITE_A},
            )
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_source_values (
                      organization_id, facility_id, mapping_name, mapping_version, record_type,
                      sheet_name, cell_ref, row_key, row_number, field_key, parsed_state, file_id
                    )
                    SELECT organization_id, facility_id, mapping_name, mapping_version, record_type,
                           sheet_name, cell_ref, row_key, row_number, field_key, 'missing', file_id
                    FROM public.industrial_source_values
                    WHERE field_key = 'quantity'
                    LIMIT 1
                    """
                )
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        assert db.execute(text("SELECT count(*) FROM public.industrial_production_records")).scalar() == 2

        with pytest.raises((DBAPIError, IntegrityError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_source_values (
                      organization_id, facility_id, mapping_name, mapping_version, record_type,
                      sheet_name, cell_ref, row_key, row_number, field_key, parsed_state, parsed_quantity, file_id
                    )
                    SELECT :org, :site, 'synthetic-production', 1, 'production',
                           'Operations', 'Z9', 'probe', 9, 'quantity', 'reported', 1, id
                    FROM public.industrial_import_files
                    WHERE organization_id = :org
                    LIMIT 1
                    """
                ),
                {"org": ORG_A, "site": SITE_B},
            )
            db.commit()
        db.rollback()

        bind_request_context(db, user_id=USER_VIEWER, organization_id=ORG_A)
        visible = db.execute(text("SELECT count(*) FROM public.industrial_source_values")).scalar()
        assert visible == 10
        with pytest.raises((DBAPIError, ProgrammingError)):
            db.execute(
                text(
                    """
                    INSERT INTO public.industrial_import_files (
                      organization_id, content_sha256, original_filename, byte_size, content
                    ) VALUES (:org, :digest, 'viewer.xlsx', 4, '\\x504b0304'::bytea)
                    """
                ),
                {"org": ORG_A, "digest": "b" * 64},
            )
            db.commit()
        db.rollback()
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_B)
        assert db.execute(text("SELECT count(*) FROM public.industrial_source_values")).scalar() == 0
        assert db.execute(text("SELECT count(*) FROM public.industrial_production_records")).scalar() == 0
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        with pytest.raises((DBAPIError, ProgrammingError), match="industrial register rows are retained"):
            db.execute(text("DELETE FROM public.industrial_source_values"))
            db.commit()
        db.rollback()
        assert db.execute(text("SELECT count(*) FROM public.industrial_source_values")).scalar() == 10
        assert db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar() == 0
    finally:
        db.close()

    with pytest.raises(Exception, match="industrial import rows exist; refusing to drop them"):
        apply_sql_file(owner, MIGRATIONS / "0032_industrial_import_rollback.sql")
    with owner.connect() as conn:
        still = conn.execute(text("SELECT to_regclass('public.industrial_source_values')")).scalar()
        production = conn.execute(text("SELECT count(*) FROM public.industrial_production_records")).scalar()
    assert still == "industrial_source_values"
    assert production == 2


def test_fixed_values_use_constant_provenance_and_block_cell_rollback(phase_f2d):
    book = Workbook()
    sheet = book.active
    sheet.title = "Months"
    sheet.append(["Code", "Name", "January", "February"])
    sheet.append(["W-1", "Synthetic product", 4, 6])
    sheet.append(["W-2", "Synthetic product two", 5, 8])
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    content = buffer.getvalue()
    db = phase_f2d["factory"]()
    try:
        bind_request_context(db, user_id=USER_EDITOR, organization_id=ORG_A)
        stored = fastapi_app.platform.import_models.IndustrialImportFile(
            organization_id=ORG_A,
            content_sha256="c" * 64,
            original_filename="synthetic-wide.xlsx",
            byte_size=len(content),
            content=content,
            created_by=USER_EDITOR,
        )
        db.add(stored)
        db.flush()
        ctx = SimpleNamespace(user=SimpleNamespace(id=USER_EDITOR), organization_id=ORG_A, role="admin")
        for name, column, period in (("wide-january", "C", "2026-01-01"), ("wide-february", "D", "2026-02-01")):
            result = persist_import(db, ctx, stored, SITE_A, MappingIn(
                name=name,
                record_type="production",
                sheet_name="Months",
                header_row=1,
                columns={"product_code": "A", "product_name": "B", "quantity": column},
                constants={"period": period, "unit": "t"},
            ))
            assert result["created_count"] == 2
        db.commit()
        constants = db.execute(
            text(
                """
                SELECT cell_ref, original_text
                FROM public.industrial_source_values
                WHERE mapping_name = 'wide-january' AND field_key = 'unit'
                """
            )
        ).all()
        assert len(constants) == 2
        assert {row[0] for row in constants} == {"constant:unit"}
        assert {row[1] for row in constants} == {"t"}
        quantities = db.execute(
            text(
                """
                SELECT quantity::text FROM public.industrial_production_records
                WHERE source_reference LIKE 'Months!%'
                ORDER BY quantity
                """
            )
        ).scalars().all()
        assert "4" in quantities and "6" in quantities
        assert db.execute(text("SELECT count(*) FROM app.emission_activities")).scalar() == 0
    finally:
        db.close()
    with pytest.raises(Exception, match="import cell identity is ambiguous; refusing to drop row keys"):
        apply_sql_file(phase_f2d["owner"], MIGRATIONS / "0033_industrial_import_identity_rollback.sql")
