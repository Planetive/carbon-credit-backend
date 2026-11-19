"""
SSP Final Release Verification — integrity, reconciliation, non-SSP safety.

Uses in-memory session (always) plus isolated Postgres when available.
Does not touch production.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest
from sqlalchemy import text

from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.ssp_models import SspCalculation, SspHolding
from fastapi_app.ssp_reportable import select_component_rows
from tests.pg_isolated import (
    bootstrap_ssp_reportable_schema,
    is_isolated_url,
    is_production_url,
    make_engine,
    make_session,
    start_isolated_postgres,
)
from tests.test_ssp_drafts import COUNTERPARTY_ID, INSTANCE_A, INSTANCE_B, ORG_ID, OTHER_ORG_ID, SspMemorySession
from tests.test_ssp_reportable import (
    _calc,
    _calcable_draft,
    _client,
    _dashboard_total,
    _enable_save,
    _multi_pool_draft,
    _parents,
    _pop_draft,
    _put,
    _rows,
    _save,
)


def test_flag_defaults_off_in_module():
    from fastapi_app import ssp_reportable

    assert ssp_reportable.SSP_REPORTABLE_SAVE_ENABLED is False


def test_reconciliation_holding_matches_dashboard_and_scopes(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    preview = _calc(client, INSTANCE_A, draft).json()
    assert preview["financed_emissions"] == pytest.approx(1.0)
    saved = _save(client, INSTANCE_A, draft, preview["calculation_fingerprint"]).json()
    assert saved["persisted_reportable"] is True

    parents = _parents(session)
    assert len(parents) == 1
    row = parents[0]
    assert float(row.financed_emissions) == pytest.approx(preview["financed_emissions"])
    assert row.inputs["reporting_year"] == "2024"
    assert row.inputs["financing_instance_id"] == INSTANCE_A
    scopes = row.results.get("scope_breakdown") or {}
    preview_scopes = preview.get("scope_breakdown") or {}
    assert scopes.get("financed_scope1_tco2e") == pytest.approx(preview_scopes.get("scope1"))
    assert scopes.get("financed_scope2_tco2e") == pytest.approx(preview_scopes.get("scope2"))
    selected, total = _dashboard_total(session)
    assert len(selected) == 1
    assert total == pytest.approx(1.0)
    # Category 15 / portfolio boundary: layers not independently included
    assert row.results["include_layers_independently"] is False
    assert row.results["reporting_role"] == "ssp_parent"


def test_non_ssp_financed_row_unchanged_after_ssp_save(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    # Pre-existing mortgage-style component
    legacy = FinancedEmission(
        id=uuid.uuid4(),
        organization_id=ORG_ID,
        user_id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
        counterparty_id=COUNTERPARTY_ID,
        calc_kind="finance",
        company_type="mortgage",
        formula_id="mortgage-option-1a",
        formula_name="Mortgage 1a",
        inputs={
            "financing_instance_id": "mortgage-legacy-1",
            "reporting_year": "2024",
        },
        results={"reporting_role": "component"},
        financed_emissions=12.5,
        status="completed",
    )
    session.add(legacy)
    session.commit()
    legacy_id = legacy.id
    legacy_total = float(legacy.financed_emissions)

    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    fp = _calc(client, INSTANCE_A, draft).json()["calculation_fingerprint"]
    _save(client, INSTANCE_A, draft, fp)

    still = next(r for r in _parents(session) if r.id == legacy_id)
    assert float(still.financed_emissions) == pytest.approx(legacy_total)
    assert still.formula_id == "mortgage-option-1a"
    selected, total = _dashboard_total(session)
    formulas = {r.formula_id for r in selected}
    assert "mortgage-option-1a" in formulas
    assert "ssp-lookthrough" in formulas
    assert total == pytest.approx(13.5)


def test_fingerprint_rejects_edited_draft(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    fp = _calc(client, INSTANCE_A, draft).json()["calculation_fingerprint"]
    edited = _calcable_draft()
    edited["holdings"][0]["bankOutstandingInvestment"] = 30
    _put(client, INSTANCE_A, edited)
    blocked = _save(client, INSTANCE_A, edited, fp)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "SSP_STALE_CALCULATION"
    assert _parents(session) == []


def test_org_b_cannot_read_org_a_financed(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client_a = _client(session, ORG_ID)
    draft = _calcable_draft()
    _put(client_a, INSTANCE_A, draft)
    fp = _calc(client_a, INSTANCE_A, draft).json()["calculation_fingerprint"]
    _save(client_a, INSTANCE_A, draft, fp)
    client_b = _client(session, OTHER_ORG_ID)
    listed = client_b.get("/api/v1/financed-emissions")
    assert listed.status_code == 200
    assert listed.json() == []


def test_draft_tables_remain_non_reportable_after_save(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    # Persist preview too so ssp_calculations exists
    preview = _calc(client, INSTANCE_A, draft, persist_preview=True)
    assert preview.status_code == 200
    fp = preview.json()["calculation_fingerprint"]
    _save(client, INSTANCE_A, draft, fp)
    for h in _rows(session, SspHolding):
        assert h.is_reportable is False
        assert h.include_in_portfolio is False
    for c in _rows(session, SspCalculation):
        assert c.is_reportable is False
        assert c.include_in_portfolio is False


def test_two_holdings_separate_and_replace_one(monkeypatch):
    _enable_save(monkeypatch)
    session = SspMemorySession()
    client = _client(session)
    d1 = _calcable_draft(financingInstanceId=INSTANCE_A)
    d2 = _multi_pool_draft(INSTANCE_B)
    _put(client, INSTANCE_A, d1)
    _put(client, INSTANCE_B, d2)
    p1 = _calc(client, INSTANCE_A, d1).json()
    p2 = _calc(client, INSTANCE_B, d2).json()
    s1 = _save(client, INSTANCE_A, d1, p1["calculation_fingerprint"]).json()
    s2 = _save(client, INSTANCE_B, d2, p2["calculation_fingerprint"]).json()
    assert s1["reportable_record_id"] != s2["reportable_record_id"]
    assert len(_parents(session)) == 2

    d1b = _calcable_draft(financingInstanceId=INSTANCE_A)
    d1b["holdings"][0]["bankOutstandingInvestment"] = 20
    _put(client, INSTANCE_A, d1b)
    p1b = _calc(client, INSTANCE_A, d1b).json()
    replaced = _save(client, INSTANCE_A, d1b, p1b["calculation_fingerprint"]).json()
    assert replaced["reportable_record_id"] == s1["reportable_record_id"]
    assert len(_parents(session)) == 2
    by_instance = {
        r.inputs["financing_instance_id"]: float(r.financed_emissions) for r in _parents(session)
    }
    assert by_instance[INSTANCE_A] == pytest.approx(2.0)
    assert by_instance[INSTANCE_B] == pytest.approx(1.5)


@pytest.fixture(scope="module")
def isolated_engine():
    try:
        url, stop = start_isolated_postgres()
    except Exception as exc:
        pytest.skip(f"Isolated PostgreSQL unavailable ({exc})")
        return
    if is_production_url(url) or not is_isolated_url(url):
        pytest.fail("Refusing non-isolated DATABASE_URL")
    try:
        engine = make_engine(url)
        bootstrap_ssp_reportable_schema(engine)
        with engine.begin() as conn:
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
                    "VALUES (:id, :org, 'cp') ON CONFLICT (id) DO NOTHING"
                ),
                {"id": str(COUNTERPARTY_ID), "org": str(ORG_ID)},
            )
        yield engine
        engine.dispose()
    finally:
        stop()


@pytest.fixture
def pg(isolated_engine):
    session = make_session(isolated_engine)
    try:
        yield session
        session.rollback()
    finally:
        session.close()
        with isolated_engine.begin() as conn:
            for table in (
                "app.ssp_calculations",
                "app.ssp_tranche_pools",
                "app.ssp_tranches",
                "app.ssp_pool_of_pools_members",
                "app.ssp_pool_of_pools",
                "app.ssp_pool_loans",
                "app.ssp_pools",
                "app.ssp_loan_collateral",
                "app.ssp_loans",
                "app.ssp_collateral",
                "app.ssp_holdings",
                "app.ssp_deals",
                "app.financed_emissions",
            ):
                conn.execute(text(f"TRUNCATE TABLE {table} CASCADE"))


def test_pg_0017_index_present(isolated_engine):
    with isolated_engine.connect() as conn:
        names = {
            row[0]
            for row in conn.execute(
                text(
                    """
                    SELECT indexname FROM pg_indexes
                    WHERE schemaname = 'app' AND tablename = 'financed_emissions'
                    """
                )
            )
        }
    assert "uq_financed_emissions_financing_instance_year" in names


def test_pg_ssp_draft_checks_still_force_false(isolated_engine):
    with isolated_engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT conname, pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid IN (
                  'app.ssp_holdings'::regclass,
                  'app.ssp_calculations'::regclass
                )
                AND contype = 'c'
                """
            )
        ).fetchall()
    defs = " ".join(d.lower() for _, d in rows)
    assert "is_reportable is false" in defs
    assert "include_in_portfolio is false" in defs


def test_pg_concurrent_save_single_parent(isolated_engine, pg, monkeypatch):
    _enable_save(monkeypatch)
    client = _client(pg)
    draft = _calcable_draft()
    _put(client, INSTANCE_A, draft)
    fp = _calc(client, INSTANCE_A, draft).json()["calculation_fingerprint"]
    # Close request session before threaded clients open their own connections.
    pg.commit()

    results: list[tuple[int, dict]] = []
    lock = threading.Lock()

    def _once() -> None:
        local = make_session(isolated_engine)
        try:
            c = _client(local)
            res = _save(c, INSTANCE_A, draft, fp)
            payload = res.json() if res.headers.get("content-type", "").startswith("application/json") else {}
            with lock:
                results.append((res.status_code, payload if isinstance(payload, dict) else {}))
        finally:
            local.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(_once) for _ in range(4)]
        for f in as_completed(futs):
            f.result()

    ok = [r for r in results if r[0] == 200]
    assert len(ok) >= 1, results
    ids = {r[1].get("reportable_record_id") for r in ok}
    assert len(ids) == 1
    check = make_session(isolated_engine)
    try:
        parents = check.query(FinancedEmission).filter(FinancedEmission.organization_id == ORG_ID).all()
        ssp = [p for p in parents if (p.formula_id or "").startswith("ssp")]
        assert len(ssp) == 1
    finally:
        check.close()


def test_pg_pop_blocked_and_atomicity(pg, monkeypatch):
    _enable_save(monkeypatch)
    client = _client(pg)
    draft = _pop_draft()
    _put(client, INSTANCE_A, draft)
    body = _calc(client, INSTANCE_A, draft).json()
    blocked = _save(client, INSTANCE_A, draft, body["calculation_fingerprint"])
    assert blocked.status_code == 422
    assert blocked.json()["detail"]["code"] == "SSP_POP_NOT_REPORTABLE"
    assert pg.query(FinancedEmission).count() == 0
