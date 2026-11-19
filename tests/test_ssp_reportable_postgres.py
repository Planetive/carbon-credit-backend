"""
Phase 6D isolated PostgreSQL UAT for SSP reportable Save.

Never uses production DATABASE_URL. Applies prepared 0020 + 0017 only to the
disposable database.
"""

from __future__ import annotations

import time

import pytest
from sqlalchemy import text

from fastapi_app.ssp_models import SspCalculation, SspHolding
from tests.pg_isolated import (
    MIGRATION_0017,
    MIGRATION_0020,
    bootstrap_ssp_reportable_schema,
    is_isolated_url,
    is_production_url,
    make_engine,
    make_session,
    start_isolated_postgres,
)
from tests.test_ssp_drafts import COUNTERPARTY_ID, ORG_ID, OTHER_ORG_ID
from tests.test_ssp_reportable import (
    INSTANCE_A,
    _calc,
    _calcable_draft,
    _client,
    _dashboard_total,
    _enable_save,
    _multi_pool_draft,
    _parents,
    _pop_draft,
    _put,
    _save,
)


def _wait_ready(url: str, attempts: int = 10) -> None:
    last_error = None
    for _ in range(attempts):
        try:
            engine = make_engine(url)
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            engine.dispose()
            return
        except Exception as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"Isolated Postgres did not become ready: {last_error}")


@pytest.fixture(scope="session")
def isolated_engine():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL is unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing production or non-isolated DATABASE_URL")
    try:
        _wait_ready(url)
        engine = make_engine(url)
        bootstrap_ssp_reportable_schema(engine)
        yield engine
        engine.dispose()
    finally:
        stop()


@pytest.fixture
def postgres_session(isolated_engine):
    with isolated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.organizations (id, name) VALUES (:id, 'org-a') "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {"id": str(ORG_ID)},
        )
        conn.execute(
            text(
                "INSERT INTO public.organizations (id, name) VALUES (:id, 'org-b') "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {"id": str(OTHER_ORG_ID)},
        )
        conn.execute(
            text(
                "INSERT INTO public.counterparties (id, organization_id, name) "
                "VALUES (:id, :org, 'cp-a') ON CONFLICT (id) DO NOTHING"
            ),
            {"id": str(COUNTERPARTY_ID), "org": str(ORG_ID)},
        )
    session = make_session(isolated_engine)
    try:
        yield session
        session.rollback()
    finally:
        session.close()
        with isolated_engine.begin() as conn:
            conn.execute(text("TRUNCATE TABLE app.ssp_calculations CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_tranche_pools CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_tranches CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_pool_of_pools_members CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_pool_of_pools CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_pool_loans CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_pools CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_loan_collateral CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_loans CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_collateral CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_holdings CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.ssp_deals CASCADE"))
            conn.execute(text("TRUNCATE TABLE app.financed_emissions CASCADE"))


def test_migrations_are_additive_only():
    for path in (MIGRATION_0020, MIGRATION_0017):
        script = path.read_text(encoding="utf-8")
        upper = " ".join(script.upper().split())
        assert "DELETE FROM APP.FINANCED_EMISSIONS" not in upper
        assert "DROP TABLE APP.FINANCED_EMISSIONS" not in upper


def test_postgres_single_pool_save_upsert_and_draft_guards(postgres_session, monkeypatch):
    _enable_save(monkeypatch)
    client = _client(postgres_session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft)
    assert preview.status_code == 200, preview.text
    fp = preview.json()["calculation_fingerprint"]
    saved = _save(client, INSTANCE_A, draft, fp)
    assert saved.status_code == 200, saved.text
    assert saved.json()["financed_emissions"] == pytest.approx(1.0)
    first_id = saved.json()["reportable_record_id"]

    again = _save(client, INSTANCE_A, draft, fp)
    assert again.status_code == 200
    assert again.json()["reportable_record_id"] == first_id
    assert len(_parents(postgres_session)) == 1

    for holding in postgres_session.query(SspHolding).all():
        assert holding.is_reportable is False
        assert holding.include_in_portfolio is False
    for calc in postgres_session.query(SspCalculation).all():
        assert calc.is_reportable is False

    selected, total = _dashboard_total(postgres_session)
    assert len(selected) == 1
    assert total == pytest.approx(1.0)


def test_postgres_multi_pool_save(postgres_session, monkeypatch):
    _enable_save(monkeypatch)
    client = _client(postgres_session)
    draft = _multi_pool_draft()
    _put(client, INSTANCE_A, draft)
    fp = _calc(client, INSTANCE_A, draft).json()["calculation_fingerprint"]
    saved = _save(client, INSTANCE_A, draft, fp)
    assert saved.status_code == 200, saved.text
    assert saved.json()["financed_emissions"] == pytest.approx(1.5)


def test_postgres_pop_rejected(postgres_session, monkeypatch):
    _enable_save(monkeypatch)
    client = _client(postgres_session)
    draft = _pop_draft()
    _put(client, INSTANCE_A, draft)
    body = _calc(client, INSTANCE_A, draft).json()
    blocked = _save(client, INSTANCE_A, draft, body["calculation_fingerprint"])
    assert blocked.status_code == 422
    assert blocked.json()["detail"]["code"] == "SSP_POP_NOT_REPORTABLE"
    assert _parents(postgres_session) == []


def test_postgres_failed_save_rolls_back(postgres_session, monkeypatch):
    monkeypatch.delenv("SSP_REPORTABLE_SAVE_ENABLED", raising=False)
    monkeypatch.setattr("fastapi_app.ssp_reportable.SSP_REPORTABLE_SAVE_ENABLED", False)
    client = _client(postgres_session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    fp = _calc(client, INSTANCE_A, draft).json()["calculation_fingerprint"]
    blocked = _save(client, INSTANCE_A, draft, fp)
    assert blocked.status_code == 403
    assert _parents(postgres_session) == []
