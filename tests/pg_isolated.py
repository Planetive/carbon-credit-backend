"""Start a disposable PostgreSQL and apply 0014/0017 without touching production."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Tuple
from urllib.parse import urlparse

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from fastapi_app.db import Base
from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.uop_models import (
    UopAssetCalculation,
    UopInvestment,
    UopStructure,
    UopUnderlyingAsset,
)

PRODUCTION_HOST_MARKERS = ("18.211.235.71",)
ISOLATED_HOSTS = {"127.0.0.1", "localhost", "::1"}
PORTABLE_PG_VERSION = "18.6.1"
PORTABLE_PG_URL = (
    "https://github.com/theseus-rs/postgresql-binaries/releases/download/"
    f"{PORTABLE_PG_VERSION}/postgresql-{PORTABLE_PG_VERSION}-x86_64-pc-windows-msvc.tar.gz"
)
BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0017 = BACKEND_ROOT / "db" / "migrations" / "0017_financed_emissions_reporting_year.sql"
MIGRATION_0043 = BACKEND_ROOT / "db" / "migrations" / "0043_pcaf_financing_snapshot_binding.sql"
MIGRATION_0044 = BACKEND_ROOT / "db" / "migrations" / "0044_exposure_facility_reconciliation.sql"
MIGRATION_0018 = BACKEND_ROOT / "db" / "migrations" / "0018_emission_factor_library.sql"
MIGRATION_0019 = BACKEND_ROOT / "db" / "migrations" / "0019_uop_overlap_reviews.sql"
MIGRATION_0020 = BACKEND_ROOT / "db" / "migrations" / "0020_ssp_structures.sql"
IMPORT_005_DESNZ = BACKEND_ROOT / "fastapi_app" / "sql" / "005_scope2_desnz_2026_factor_import.sql"

# Must be set before libpq connects; Windows otherwise hangs in GSS/SSPI.
os.environ.setdefault("PGGSSENCMODE", "disable")
os.environ.setdefault("PGSSLMODE", "disable")


def is_production_url(url: str) -> bool:
    lowered = url.lower()
    return any(marker in lowered for marker in PRODUCTION_HOST_MARKERS)


def is_isolated_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ISOLATED_HOSTS


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((host, port)) == 0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _cache_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
    path = root / "rethink-uop-isolated-pg"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _find_initdb(root: Path) -> Optional[Path]:
    # Do not rglob: the portable archive bundles a Python stdlib under bin/Lib.
    candidates = [
        *root.glob("*/bin/initdb.exe"),
        *root.glob("*/bin/initdb"),
        root / "bin" / "initdb.exe",
        root / "bin" / "initdb",
    ]
    for candidate in candidates:
        if candidate.is_file():
            share = candidate.parent.parent / "share" / "postgres.bki"
            if share.exists():
                return candidate
    return None


def _download_portable_postgres() -> Path:
    dest_dir = _cache_dir() / "pg-18.6.1"
    found = _find_initdb(dest_dir)
    if found:
        return found
    archive = _cache_dir() / "postgresql-18.6.1-windows.tar.gz"
    if not archive.exists():
        request = urllib.request.Request(
            PORTABLE_PG_URL,
            headers={"User-Agent": "rethink-carbon-isolated-pg/5d.1"},
        )
        with urllib.request.urlopen(request, timeout=300) as response, archive.open("wb") as out:
            shutil.copyfileobj(response, out)
    dest_dir.mkdir(parents=True, exist_ok=True)
    header = archive.read_bytes()[:2]
    if header != b"\x1f\x8b":
        archive.unlink(missing_ok=True)
        raise RuntimeError("Portable PostgreSQL download is not a gzip archive")
    with tarfile.open(archive, "r:gz") as tar:
        extract_kwargs = {}
        if getattr(tarfile, "data_filter", None) is not None:
            extract_kwargs["filter"] = "data"
        tar.extractall(dest_dir, **extract_kwargs)
    found = _find_initdb(dest_dir)
    if not found:
        raise RuntimeError("Portable PostgreSQL archive did not contain initdb/share")
    return found


def start_isolated_postgres() -> Tuple[str, Callable[[], None]]:
    env_url = (os.environ.get("TEST_DATABASE_URL") or "").strip()
    if env_url:
        if is_production_url(env_url) or not is_isolated_url(env_url):
            raise RuntimeError(
                "Refusing non-isolated TEST_DATABASE_URL (localhost/127.0.0.1 only; never production)"
            )
        return env_url, lambda: None

    initdb = _download_portable_postgres()
    bindir = initdb.parent
    data_dir = Path(tempfile.mkdtemp(prefix="uop5d1-pg-"))
    log_file = data_dir / "pg.log"
    port = _free_port()
    subprocess.run(
        [
            str(initdb),
            "-D",
            str(data_dir / "data"),
            "-U",
            "uop",
            "--auth=trust",
            "--encoding=UTF8",
            "--locale=C",
            "--no-sync",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=180,
    )
    # Windows libpq otherwise tries GSS/SSPI and can hang past connect_timeout.
    os.environ["PGGSSENCMODE"] = "disable"
    os.environ["PGSSLMODE"] = "disable"
    pg_ctl = bindir / ("pg_ctl.exe" if initdb.suffix == ".exe" else "pg_ctl")
    pg_env = os.environ.copy()
    pg_env["PATH"] = str(bindir) + os.pathsep + pg_env.get("PATH", "")
    pg_env["PGUSER"] = "uop"
    pg_env["PGHOST"] = "127.0.0.1"
    pg_env["PGCONNECT_TIMEOUT"] = "5"
    pg_env["PGSSLMODE"] = "disable"
    pg_env["PGGSSENCMODE"] = "disable"
    subprocess.run(
        [
            str(pg_ctl),
            "-D",
            str(data_dir / "data"),
            "-l",
            str(log_file),
            "-o",
            f"-p {port} -h 127.0.0.1",
            "start",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
        env=pg_env,
    )
    import psycopg2

    dsn = (
        f"host=127.0.0.1 port={port} user=uop password=uop dbname=postgres "
        "sslmode=disable gssencmode=disable connect_timeout=5"
    )
    last_error: Optional[Exception] = None
    for _ in range(10):
        try:
            admin = psycopg2.connect(dsn)
            admin.autocommit = True
            with admin.cursor() as cur:
                cur.execute("CREATE DATABASE uop5d1")
            admin.close()
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            time.sleep(0.5)
    if last_error is not None:
        subprocess.run(
            [str(pg_ctl), "-D", str(data_dir / "data"), "-m", "immediate", "stop"],
            capture_output=True,
            check=False,
            timeout=15,
            env=pg_env,
        )
        raise RuntimeError(f"CREATE DATABASE failed: {last_error}")
    url = (
        f"postgresql://uop:uop@127.0.0.1:{port}/uop5d1"
        "?sslmode=disable&gssencmode=disable"
    )

    def stop() -> None:
        subprocess.run(
            [str(pg_ctl), "-D", str(data_dir / "data"), "-m", "immediate", "stop"],
            capture_output=True,
            check=False,
            timeout=15,
        )
        shutil.rmtree(data_dir, ignore_errors=True)

    return url, stop


def _sql_statements(script: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    dollar: Optional[str] = None
    in_single = False
    while i < len(script):
        if dollar:
            end = script.find(dollar, i)
            if end < 0:
                buf.append(script[i:])
                break
            buf.append(script[i : end + len(dollar)])
            i = end + len(dollar)
            dollar = None
            continue
        if not in_single and script.startswith("--", i):
            newline = script.find("\n", i)
            i = len(script) if newline < 0 else newline + 1
            continue
        if not in_single and script.startswith("$$", i):
            dollar = "$$"
            buf.append("$$")
            i += 2
            continue
        char = script[i]
        if char == "'" and not in_single:
            in_single = True
            buf.append(char)
            i += 1
            continue
        if char == "'" and in_single:
            # SQL escaped quote ''
            if i + 1 < len(script) and script[i + 1] == "'":
                buf.append("''")
                i += 2
                continue
            in_single = False
            buf.append(char)
            i += 1
            continue
        if char == ";" and not in_single:
            stmt = "".join(buf).strip()
            if stmt and stmt.upper() not in {"BEGIN", "COMMIT"}:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(char)
        i += 1
    tail = "".join(buf).strip()
    if tail and tail.upper() not in {"BEGIN", "COMMIT"}:
        statements.append(tail)
    return statements


def apply_sql_file(engine: Engine, path: Path) -> None:
    script = path.read_text(encoding="utf-8")
    with engine.begin() as conn:
        dbapi = conn.connection.dbapi_connection
        for statement in _sql_statements(script):
            cursor = dbapi.cursor()
            try:
                cursor.execute(statement)
            finally:
                cursor.close()


def bootstrap_uop_schema(engine: Engine, *, apply_0017: bool) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS app"))
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS public"))
    tables = [
        FinancedEmission.__table__,
        UopStructure.__table__,
        UopInvestment.__table__,
        UopUnderlyingAsset.__table__,
        UopAssetCalculation.__table__,
    ]
    Base.metadata.create_all(engine, tables=tables)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_financed_emissions_financing_instance
                ON app.financed_emissions (
                  organization_id,
                  COALESCE(counterparty_id, CAST('00000000-0000-0000-0000-000000000000' AS uuid)),
                  calc_kind,
                  (btrim(inputs->>'financing_instance_id'))
                )
                WHERE
                  NULLIF(btrim(inputs->>'financing_instance_id'), '') IS NOT NULL
                  AND lower(COALESCE(formula_id, '')) <> 'aggregate'
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE app.uop_asset_calculations
                  DROP CONSTRAINT IF EXISTS uop_asset_calculations_not_reportable_chk
                """
            )
        )
        conn.execute(
            text(
                """
                ALTER TABLE app.uop_asset_calculations
                  ADD CONSTRAINT uop_asset_calculations_not_reportable_chk
                  CHECK (is_reportable IS FALSE AND include_in_portfolio IS FALSE)
                """
            )
        )
    if apply_0017:
        apply_sql_file(engine, MIGRATION_0017)
    ensure_pcaf_financing_binding_columns(engine)


def bootstrap_factor_library(engine: Engine) -> None:
    apply_sql_file(engine, MIGRATION_0018)


def _bootstrap_ssp_prerequisites(engine: Engine) -> None:
    """Shared stubs required before applying 0020. Never touches production."""
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS app"))
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS public"))
        conn.execute(text('CREATE EXTENSION IF NOT EXISTS "pgcrypto"'))
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.organizations (
                  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                  name text NOT NULL DEFAULT 'test-org',
                  parent_organization_id uuid,
                  description text,
                  created_at timestamptz NOT NULL DEFAULT now(),
                  updated_at timestamptz NOT NULL DEFAULT now(),
                  created_by uuid,
                  is_active boolean NOT NULL DEFAULT true,
                  is_original boolean NOT NULL DEFAULT false
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.counterparties (
                  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                  user_id uuid,
                  organization_id uuid REFERENCES public.organizations (id),
                  name text NOT NULL DEFAULT '',
                  sector text,
                  geography text,
                  counterparty_type text,
                  created_at timestamptz NOT NULL DEFAULT now(),
                  updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.exposures (
                  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                  user_id uuid,
                  organization_id uuid REFERENCES public.organizations (id),
                  counterparty_id uuid REFERENCES public.counterparties (id),
                  exposure_id text,
                  name text NOT NULL DEFAULT '',
                  amount_pkr numeric(20, 8),
                  probability_of_default numeric(20, 8),
                  loss_given_default numeric(20, 8),
                  tenor_months integer,
                  created_at timestamptz NOT NULL DEFAULT now(),
                  updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.schema_migrations (
                  version text PRIMARY KEY,
                  description text,
                  applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        # 0020 only requires financed_emissions to exist; create a minimal stub.
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS app.financed_emissions (
                  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                  organization_id uuid NOT NULL,
                  user_id uuid,
                  counterparty_id uuid,
                  exposure_id uuid,
                  questionnaire_id uuid,
                  calc_kind text NOT NULL DEFAULT 'finance',
                  company_type text,
                  formula_id text,
                  formula_name text,
                  inputs jsonb NOT NULL DEFAULT '{}'::jsonb,
                  results jsonb NOT NULL DEFAULT '{}'::jsonb,
                  financed_emissions numeric(20, 6),
                  attribution_factor numeric(20, 8),
                  data_quality_score numeric(10, 4),
                  status text NOT NULL DEFAULT 'draft',
                  created_at timestamptz NOT NULL DEFAULT now(),
                  updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )


def _table_exists(engine: Engine, schema: str, table: str) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.execute(
                text("SELECT to_regclass(:name) IS NOT NULL"),
                {"name": f"{schema}.{table}"},
            ).scalar()
        )


def ensure_pcaf_financing_binding_columns(engine: Engine) -> None:
    """Keep disposable financed_emissions aligned with the FI.1 ORM columns.

    Full 0043 also installs financing-register foreign keys and the binding
    trigger. Those objects require financing_facility and
    financing_position_snapshot. SSP and UoP fixtures create neither table, so
    they receive the nullable columns only. Unbound SSP rows stay unbound.
    """
    if not _table_exists(engine, "app", "financed_emissions"):
        return
    if _table_exists(engine, "public", "financing_facility") and _table_exists(
        engine, "public", "financing_position_snapshot"
    ):
        apply_sql_file(engine, MIGRATION_0043)
        return
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                ALTER TABLE app.financed_emissions
                  ADD COLUMN IF NOT EXISTS financing_facility_id uuid,
                  ADD COLUMN IF NOT EXISTS financing_snapshot_id uuid,
                  ADD COLUMN IF NOT EXISTS financing_amount_basis text,
                  ADD COLUMN IF NOT EXISTS financing_currency text,
                  ADD COLUMN IF NOT EXISTS financing_period_start date,
                  ADD COLUMN IF NOT EXISTS financing_period_end date,
                  ADD COLUMN IF NOT EXISTS financing_outstanding_amount numeric(20, 2)
                """
            )
        )


def ensure_exposure_reconciliation_schema(engine: Engine) -> None:
    """Apply 0044 only when the financing register and exposure tables exist."""
    if (
        _table_exists(engine, "public", "financing_facility")
        and _table_exists(engine, "public", "exposures")
        and _table_exists(engine, "public", "organizations")
    ):
        apply_sql_file(engine, MIGRATION_0044)


def bootstrap_ssp_schema(engine: Engine) -> None:
    """
    Isolated prerequisites + apply prepared 0020_ssp_structures.sql.
    Never touches production. Does not apply 0019 (independent of SSP).
    """
    _bootstrap_ssp_prerequisites(engine)
    apply_sql_file(engine, MIGRATION_0020)
    ensure_pcaf_financing_binding_columns(engine)


def bootstrap_ssp_reportable_schema(engine: Engine) -> None:
    """
    Isolated SSP schema + full app.financed_emissions identity (0014/0017).
    Used by Phase 6D reportable Save UAT. Never production.
    """
    bootstrap_ssp_schema(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                ALTER TABLE app.financed_emissions
                  ADD COLUMN IF NOT EXISTS legacy_source text,
                  ADD COLUMN IF NOT EXISTS legacy_id uuid,
                  ADD COLUMN IF NOT EXISTS reporting_year text
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_financed_emissions_financing_instance
                ON app.financed_emissions (
                  organization_id,
                  COALESCE(counterparty_id, CAST('00000000-0000-0000-0000-000000000000' AS uuid)),
                  calc_kind,
                  (btrim(inputs->>'financing_instance_id'))
                )
                WHERE
                  NULLIF(btrim(inputs->>'financing_instance_id'), '') IS NOT NULL
                  AND lower(COALESCE(formula_id, '')) <> 'aggregate'
                """
            )
        )
    apply_sql_file(engine, MIGRATION_0017)
    ensure_pcaf_financing_binding_columns(engine)


def bootstrap_ssp_fullstack_schema(engine: Engine) -> None:
    """
    Phase 6B.4: SSP schema + JWT auth/membership tables for real browser login.
    Still disposable / loopback-only. Never apply to staging or production.
    """
    bootstrap_ssp_schema(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.users (
                  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                  email text NOT NULL UNIQUE,
                  password_hash text NOT NULL,
                  email_confirmed boolean NOT NULL DEFAULT true,
                  created_at timestamptz NOT NULL DEFAULT now(),
                  updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.profiles (
                  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                  user_id uuid NOT NULL UNIQUE REFERENCES public.users (id) ON DELETE CASCADE,
                  organization_name text,
                  display_name text NOT NULL,
                  phone text,
                  user_type text DEFAULT 'financial_institution',
                  current_organization_id uuid REFERENCES public.organizations (id) ON DELETE SET NULL,
                  created_at timestamptz NOT NULL DEFAULT now(),
                  updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.user_organizations (
                  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                  user_id uuid NOT NULL,
                  organization_id uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
                  role text NOT NULL DEFAULT 'viewer',
                  status text DEFAULT 'active',
                  created_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_user_organizations_user_id "
                "ON public.user_organizations (user_id)"
            )
        )


def bootstrap_desnz_verified_rows(engine: Engine) -> None:
    """Load the committed DESNZ 2026 SQL into isolated Postgres. Not production."""
    apply_sql_file(engine, IMPORT_005_DESNZ)


def connect_args() -> dict:
    return {
        "connect_timeout": 5,
        "sslmode": "disable",
        "gssencmode": "disable",
    }


def make_engine(url: str, **kwargs) -> Engine:
    os.environ.setdefault("PGGSSENCMODE", "disable")
    os.environ.setdefault("PGSSLMODE", "disable")
    return create_engine(url, pool_pre_ping=True, connect_args=connect_args(), **kwargs)


def make_session(engine: Engine) -> Session:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)()
