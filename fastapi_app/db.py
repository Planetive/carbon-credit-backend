"""
PostgreSQL connection via SQLAlchemy (self-hosted, not Supabase client).
"""

import os
from collections.abc import Generator
from typing import Optional

from dotenv import load_dotenv
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

engine = (
    create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
    )
    if DATABASE_URL
    else None
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine) if engine else None


class Base(DeclarativeBase):
    pass


def _setting(info: dict, key: str) -> str:
    value = info.get(key)
    return "" if value is None else str(value)


def apply_tenant_settings(connection, info: dict) -> None:
    """Transaction-local tenant settings. Empty values fail closed in policies."""
    if connection.dialect.name != "postgresql":
        return
    connection.execute(
        text("SELECT set_config('app.current_organization_id', :value, true)"),
        {"value": _setting(info, "tenant_organization_id")},
    )
    connection.execute(
        text("SELECT set_config('app.current_user_id', :value, true)"),
        {"value": _setting(info, "tenant_user_id")},
    )
    connection.execute(
        text("SELECT set_config('app.auth_bootstrap', :value, true)"),
        {"value": "on" if info.get("tenant_auth_bootstrap") else ""},
    )
    connection.execute(
        text("SELECT set_config('app.admin_proof', :value, true)"),
        {"value": _setting(info, "tenant_admin_proof")},
    )


def bind_request_context(
    db: Session,
    *,
    organization_id: Optional[object] = None,
    user_id: Optional[object] = None,
    auth_bootstrap: Optional[bool] = None,
    admin_proof: Optional[str] = None,
) -> None:
    """Record the tenant for this session and apply it if a transaction is open.

    Authentication sets the user id before membership resolution. Organization
    context is set only after that resolution. Missing keys stay empty.
    """
    info = getattr(db, "info", None)
    if not isinstance(info, dict):
        return
    if organization_id is not None:
        info["tenant_organization_id"] = str(organization_id)
    if user_id is not None:
        info["tenant_user_id"] = str(user_id)
    if auth_bootstrap is not None:
        info["tenant_auth_bootstrap"] = bool(auth_bootstrap)
    if admin_proof is not None:
        info["tenant_admin_proof"] = admin_proof
    in_transaction = getattr(db, "in_transaction", None)
    if not callable(in_transaction) or not in_transaction():
        return
    bind = getattr(db, "bind", None)
    if bind is None or bind.dialect.name != "postgresql":
        return
    apply_tenant_settings(db.connection(), info)


def install_tenant_guards(bound_engine, session_factory=None) -> None:
    """Apply tenant settings at transaction start and clear them on check-in."""

    @event.listens_for(bound_engine, "begin")
    def _begin(connection):
        # Session.after_begin is the place that can see session.info. This
        # engine hook only clears a connection that starts a transaction
        # without a session, so a raw checkout cannot keep a previous tenant.
        if connection.dialect.name != "postgresql":
            return
        connection.execute(
            text("SELECT set_config('app.current_organization_id', '', true)")
        )
        connection.execute(text("SELECT set_config('app.current_user_id', '', true)"))
        connection.execute(text("SELECT set_config('app.auth_bootstrap', '', true)"))
        connection.execute(text("SELECT set_config('app.admin_proof', '', true)"))

    @event.listens_for(bound_engine, "checkin")
    def _checkin(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("RESET app.current_organization_id")
            cursor.execute("RESET app.current_user_id")
            cursor.execute("RESET app.auth_bootstrap")
            cursor.execute("RESET app.admin_proof")
            dbapi_connection.commit()
        except Exception:
            dbapi_connection.rollback()
        finally:
            cursor.close()

    target = session_factory if session_factory is not None else Session

    @event.listens_for(target, "after_begin")
    def _after_begin(session, _transaction, connection):
        info = getattr(session, "info", None)
        if isinstance(info, dict):
            apply_tenant_settings(connection, info)


if engine is not None and SessionLocal is not None:
    install_tenant_guards(engine, SessionLocal)


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        raise RuntimeError(
            "DATABASE_URL is not set. Example: postgresql://postgres:PASSWORD@HOST:5432/rethinkcarbon"
        )
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def test_postgres_connection() -> bool:
    if engine is None:
        return False
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
