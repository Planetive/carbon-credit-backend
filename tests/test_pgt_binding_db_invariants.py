"""Verify mixed allocation caps and rollback on a fresh PostgreSQL cluster."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from scripts.verify_pgt_0034 import BOOTSTRAP, CP_A, CP_B, ORG_A, ORG_B, ROOT, SEED, USER_APPROVER, USER_PREPARER
from tests.pg_isolated import apply_sql_file, is_isolated_url, start_isolated_postgres

MIGRATIONS = ROOT / "db" / "migrations"
BINDING = "0037_pgt_financing_snapshot_binding"


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
        try:
            url, stop = start_isolated_postgres()
        except (OSError, RuntimeError) as exc:
            pytest.skip(f"Cannot start disposable PostgreSQL: {exc}")
    assert is_isolated_url(url)
    engine = create_engine(url)
    try:
        bootstrap = tmp_path_factory.mktemp("pgt_binding") / "pgt.sql"
        bootstrap.write_text(BOOTSTRAP + SEED, encoding="utf-8")
        apply_sql_file(engine, bootstrap)
        for migration in ("0034_pgt_taxonomy", "0035_financing_register",
                          "0036_financing_register_idempotency", BINDING):
            apply_sql_file(engine, MIGRATIONS / f"{migration}.sql")
        yield engine
    finally:
        engine.dispose()
        stop()


def _session(conn, org=ORG_A, actor=USER_PREPARER):
    conn.execute(text("SET LOCAL ROLE rethink_app"))
    conn.execute(text("SELECT set_config('app.current_organization_id', :org, true)"), {"org": org})
    conn.execute(text("SELECT set_config('app.current_user_id', :actor, true)"), {"actor": actor})


def _allocate(conn, assessment, *, share=None, amount=None):
    conn.execute(text("""
        INSERT INTO public.pgt_assessment_activity
          (organization_id, assessment_id, entry_route, activity_code, line_role, allocation_share, allocation_amount)
        VALUES (:org, :assessment, 'listed_card', 'M1', 'component', :share, :amount)
    """), {"org": ORG_A, "assessment": assessment, "share": share, "amount": amount})


def test_mixed_allocation_race_and_rollback_preserve_revision(cluster):
    ids = {key: str(uuid4()) for key in ("facility", "snapshot", "assessment")}
    values = {**ids, "org": ORG_A, "cp": CP_A, "actor": USER_PREPARER}
    with cluster.begin() as conn:
        _session(conn)
        conn.execute(text("""
            INSERT INTO public.financing_facility
              (id, organization_id, counterparty_id, instance_key, facility_reference,
               instrument_type, currency, created_by)
            VALUES (:facility, :org, :cp, '0037-db-test', 'DB-0037', 'term_loan', 'PKR', :actor)
        """), values)
        conn.execute(text("""
            INSERT INTO public.financing_position_snapshot
              (id, organization_id, facility_id, reporting_year, period_start, period_end,
               as_of_date, outstanding_amount, currency)
            VALUES (:snapshot, :org, :facility, 2026, '2026-01-01', '2026-12-31',
                    '2026-12-31', 100, 'PKR')
        """), values)
        conn.execute(text("""
            INSERT INTO public.pgt_assessment
              (id, organization_id, counterparty_id, financing_instance_id, reporting_year,
               period_start, period_end, methodology_version, currency, amount_basis,
               financing_facility_id, financing_snapshot_id)
            VALUES (:assessment, :org, :cp, '0037-db-test', 2026, '2026-01-01', '2026-12-31',
                    'pgt-methodology-2025.2a', 'PKR', 'outstanding_financing', :facility, :snapshot)
        """), values)
        conn.execute(text("""
            INSERT INTO public.pgt_revision (organization_id, assessment_id, revision_no, snapshot, created_by)
            VALUES (:org, :assessment, 1, jsonb_build_object('amount', '100.00'), :actor)
        """), values)
    with cluster.begin() as conn:
        _session(conn, ORG_B, USER_APPROVER)
        assert conn.scalar(text("SELECT count(*) FROM public.pgt_assessment WHERE id = :assessment"), ids) == 0
        assert conn.scalar(text("SELECT count(*) FROM public.financing_position_snapshot WHERE id = :snapshot"), ids) == 0
    with pytest.raises(DBAPIError, match="must match the assessment"):
        with cluster.begin() as conn:
            _session(conn)
            conn.execute(text("UPDATE public.pgt_assessment SET currency = 'USD' WHERE id = :assessment"), ids)
    with pytest.raises(DBAPIError, match="cannot be updated or deleted"):
        with cluster.begin() as conn:
            conn.execute(text("""
                UPDATE public.pgt_revision
                SET snapshot = jsonb_build_object('amount', '0')
                WHERE assessment_id = :assessment
            """), ids)
    barrier = Barrier(2)

    def write(is_share):
        try:
            with cluster.begin() as conn:
                _session(conn)
                barrier.wait(timeout=10)
                _allocate(conn, ids["assessment"], share="0.60" if is_share else None,
                          amount=None if is_share else "60.00")
            return "committed"
        except DBAPIError as exc:
            assert exc.orig.pgcode == "23514"
            assert "allocated amounts exceed" in str(exc.orig)
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, (True, False))) == ["committed", "rejected"]

    apply_sql_file(cluster, MIGRATIONS / f"{BINDING}_rollback.sql")
    try:
        with cluster.begin() as conn:
            assert conn.scalar(text("""
                SELECT count(*) FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'pgt_assessment'
                  AND column_name IN ('financing_snapshot_id', 'financing_facility_id')
            """)) == 0
            assert conn.scalar(text("""
                SELECT snapshot ->> 'amount' FROM public.pgt_revision WHERE assessment_id = :assessment
            """), ids) == "100.00"
            assert conn.scalar(text("""
                SELECT count(*) FROM public.pgt_assessment_activity WHERE assessment_id = :assessment
            """), ids) == 1
            assert conn.scalar(text("""
                SELECT count(*) FROM public.financing_position_snapshot WHERE id = :snapshot
            """), ids) == 1
            _session(conn)
            _allocate(conn, ids["assessment"], amount=200)
            before = conn.scalar(text("""
                SELECT to_jsonb(a) FROM public.pgt_assessment a WHERE id = :assessment
            """), ids)
    finally:
        apply_sql_file(cluster, MIGRATIONS / f"{BINDING}.sql")
    with cluster.begin() as conn:
        after = conn.scalar(text("SELECT to_jsonb(a) FROM public.pgt_assessment a WHERE id = :assessment"), ids)
        assert after == {**before, "financing_snapshot_id": None, "financing_facility_id": None}


def _facility(conn, *, org=ORG_A, cp=CP_A):
    facility = str(uuid4())
    conn.execute(text("""
        INSERT INTO public.financing_facility
          (id, organization_id, counterparty_id, instance_key, facility_reference,
           instrument_type, currency)
        VALUES (:id, :org, :cp, :id, :id, 'term_loan', 'PKR')
    """), {"id": facility, "org": org, "cp": cp})
    return facility


def _snapshot(conn, facility, *, amount=100, committed=120, prior=None, org=ORG_A,
              actor=USER_PREPARER, as_of="2026-12-31"):
    snapshot = str(uuid4())
    conn.execute(text("""
        INSERT INTO public.financing_position_snapshot
          (id, organization_id, facility_id, reporting_year, period_start, period_end,
           as_of_date, outstanding_amount, committed_amount, taxonomy_assessment_amount,
           currency, supersedes_snapshot_id, correction_reason, corrected_by)
        VALUES (:id, :org, :facility, 2026, '2026-01-01', '2026-12-31',
                :as_of, :amount, :committed, 999, 'PKR', :prior, :reason, :actor)
    """), {"id": snapshot, "org": org, "facility": facility, "amount": amount,
           "committed": committed, "as_of": as_of, "prior": prior, "reason": "Correction" if prior else None,
           "actor": actor if prior else None})
    return snapshot


def _assessment(conn, instance, *, snapshot=None, facility=None, **changes):
    assessment = str(uuid4())
    fields = {
        "id": assessment, "org": ORG_A, "cp": CP_A, "instance": instance, "year": 2026,
        "start": "2026-01-01", "end": "2026-12-31", "currency": "PKR",
        "basis": "outstanding_financing", "facility": facility, "snapshot": snapshot,
        **changes,
    }
    conn.execute(text("""
        INSERT INTO public.pgt_assessment
          (id, organization_id, counterparty_id, financing_instance_id, reporting_year,
           period_start, period_end, methodology_version, currency, amount_basis,
           financing_facility_id, financing_snapshot_id)
        VALUES (:id, :org, :cp, :instance, :year, :start, :end,
                'pgt-methodology-2025.2a', :currency, :basis, :facility, :snapshot)
    """), fields)
    return assessment


def _bind(conn, assessment, facility, snapshot):
    conn.execute(text("""
        UPDATE public.pgt_assessment
        SET financing_facility_id = :facility, financing_snapshot_id = :snapshot
        WHERE id = :assessment
    """), {"assessment": assessment, "facility": facility, "snapshot": snapshot})


def test_binding_identity_scope_and_amount_bases(cluster):
    with cluster.begin() as conn:
        _session(conn)
        facility = _facility(conn)
        other = _facility(conn)
        snapshot = _snapshot(conn, facility, amount=None, committed=0)
    with cluster.begin() as conn:
        _session(conn, ORG_B, USER_APPROVER)
        foreign = _facility(conn, org=ORG_B, cp=CP_B)
        foreign_snapshot = _snapshot(conn, foreign, org=ORG_B)
    same_org_other_cp = str(uuid4())
    with cluster.begin() as conn:
        conn.execute(text("""
            INSERT INTO public.counterparties
              (id, organization_id, user_id, name, sector, geography, counterparty_type)
            VALUES (:cp, :org, :actor, 'Other borrower', 'Manufacturing', 'PK', 'corporate')
        """), {"cp": same_org_other_cp, "org": ORG_A, "actor": USER_PREPARER})

    messages = [
        ("binding_pair_check", {"facility": None}),
        ("binding_pair_check", {"snapshot": None}),
        ("binding_basis_check", {"basis": "facilitated_amount"}),
        ("binding_basis_check", {"basis": "other"}),
        ("must match the assessment", {"snapshot": str(uuid4())}),
        ("must match the assessment", {"facility": other}),
        ("must match the assessment", {"snapshot": foreign_snapshot, "facility": foreign}),
        ("must match the assessment", {"cp": same_org_other_cp}),
        ("must match the assessment", {"instance": other}),
        ("must match the assessment", {"year": 2025}),
        ("must match the assessment", {"start": "2026-01-02"}),
        ("must match the assessment", {"end": "2026-12-30"}),
        ("must match the assessment", {"currency": "USD"}),
    ]
    for message, changes in messages:
        with pytest.raises(DBAPIError, match=message):
            with cluster.begin() as conn:
                _session(conn)
                _assessment(conn, **{"instance": facility, "snapshot": snapshot, "facility": facility, **changes})

    with cluster.begin() as conn:
        _session(conn)
        assessment = _assessment(conn, facility, snapshot=snapshot, facility=facility)
        _allocate(conn, assessment, amount=1)
        # A missing outstanding amount is not treated as either zero or the
        # committed/taxonomy amount. It can remain bound as incomplete.
        amount = conn.scalar(text("""
            SELECT s.outstanding_amount FROM public.pgt_assessment a
            JOIN public.financing_position_snapshot s ON s.id = a.financing_snapshot_id
            WHERE a.id = :id
        """), {"id": assessment})
        assert amount is None

    with pytest.raises(DBAPIError, match="allocated amounts exceed"):
        with cluster.begin() as conn:
            _session(conn)
            conn.execute(text("""
                UPDATE public.pgt_assessment SET amount_basis = 'committed_financing' WHERE id = :id
            """), {"id": assessment})
    with cluster.begin() as conn:
        _session(conn)
        conn.execute(text("UPDATE public.pgt_assessment_activity SET allocation_amount = 0 WHERE assessment_id = :id"),
                     {"id": assessment})
        conn.execute(text("UPDATE public.pgt_assessment SET amount_basis = 'committed_financing' WHERE id = :id"),
                     {"id": assessment})
        _allocate(conn, assessment, amount=0)
    with pytest.raises(DBAPIError, match="allocated amounts exceed"):
        with cluster.begin() as conn:
            _session(conn)
            _allocate(conn, assessment, amount="0.01")


def _worker(engine, pids, work, isolation="READ COMMITTED"):
    with engine.connect().execution_options(isolation_level=isolation) as conn, conn.begin():
        _session(conn)
        conn.execute(text("SET LOCAL lock_timeout = '10s'"))
        pids.put(conn.scalar(text("SELECT pg_backend_pid()")))
        return work(conn)


def _assert_blocked(engine, pids, blocker):
    waiter = pids.get(timeout=5)
    deadline = monotonic() + 5
    query = text("SELECT pg_blocking_pids(:waiter)")
    with engine.connect() as observer:
        while monotonic() < deadline:
            if blocker in observer.scalar(query, {"waiter": waiter}):
                return
            sleep(0.02)
    pytest.fail(f"PID {waiter} never waited for PID {blocker}")


@pytest.mark.parametrize("isolation, expected_code", [("READ COMMITTED", "23514"), ("REPEATABLE READ", "40001")])
def test_concurrent_activity_update_blocks_first_binding(cluster, isolation, expected_code):
    with cluster.begin() as conn:
        _session(conn)
        facility = _facility(conn)
        snapshot = _snapshot(conn, facility, amount=50)
        assessment = _assessment(conn, facility)
        _allocate(conn, assessment, amount=10)

    pids = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with cluster.begin() as conn:
            _session(conn)
            holder = conn.scalar(text("SELECT pg_backend_pid()"))
            conn.execute(text("""
                UPDATE public.pgt_assessment_activity SET allocation_amount = 60 WHERE assessment_id = :id
            """), {"id": assessment})
            retry = pool.submit(_worker, cluster, pids, lambda c: _bind(c, assessment, facility, snapshot), isolation)
            _assert_blocked(cluster, pids, holder)
        with pytest.raises(DBAPIError) as rejected:
            retry.result(timeout=10)
        assert rejected.value.orig.pgcode == expected_code

    with cluster.begin() as conn:
        _session(conn)
        assert conn.execute(text("""
            SELECT a.financing_snapshot_id, a.lock_version, i.allocation_amount
            FROM public.pgt_assessment a JOIN public.pgt_assessment_activity i ON i.assessment_id = a.id
            WHERE a.id = :id
        """), {"id": assessment}).one() == (None, 1, 60)


def test_concurrent_activity_cannot_exceed_new_binding(cluster):
    with cluster.begin() as conn:
        _session(conn)
        facility = _facility(conn)
        original = _snapshot(conn, facility, amount=100)
        lower = _snapshot(conn, facility, amount=50, as_of="2026-12-30")
        assessment = _assessment(conn, facility, facility=facility, snapshot=original)
        _allocate(conn, assessment, amount=40)

    pids = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with cluster.begin() as conn:
            _session(conn)
            holder = conn.scalar(text("SELECT pg_backend_pid()"))
            _bind(conn, assessment, facility, lower)
            retry = pool.submit(_worker, cluster, pids, lambda c: _allocate(c, assessment, amount=20))
            _assert_blocked(cluster, pids, holder)
        with pytest.raises(DBAPIError, match="allocated amounts exceed"):
            retry.result(timeout=10)


def test_correction_serializes_new_selection_without_replacing_retained_binding(cluster):
    with cluster.begin() as conn:
        _session(conn)
        facility = _facility(conn)
        original = _snapshot(conn, facility)
        assessment = _assessment(conn, facility)

    # Selection first: the correction waits at the snapshot with the facility
    # locked, while activity validation in the selecting transaction can finish.
    pids = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with cluster.begin() as conn:
            _session(conn)
            holder = conn.scalar(text("SELECT pg_backend_pid()"))
            _bind(conn, assessment, facility, original)
            correction = pool.submit(_worker, cluster, pids,
                                     lambda c: _snapshot(c, facility, amount=30, prior=original))
            _assert_blocked(cluster, pids, holder)
            _allocate(conn, assessment, amount=40)
        corrected = correction.result(timeout=10)

    with cluster.begin() as conn:
        _session(conn)
        assert conn.execute(text("""
            SELECT s.id::text, s.is_effective, s.outstanding_amount
            FROM public.pgt_assessment a JOIN public.financing_position_snapshot s ON s.id = a.financing_snapshot_id
            WHERE a.id = :id
        """), {"id": assessment}).one() == (original, False, 100)
        _bind(conn, assessment, facility, original)
        _allocate(conn, assessment, amount=60)
    with pytest.raises(DBAPIError, match="allocated amounts exceed"):
        with cluster.begin() as conn:
            _session(conn)
            _allocate(conn, assessment, amount=1)
    with pytest.raises(DBAPIError, match="allocated amounts exceed"):
        with cluster.begin() as conn:
            _session(conn)
            _bind(conn, assessment, facility, corrected)

    # Correction first: a selecting insert waits, then rechecks effectiveness.
    # A distinct facility avoids collision with the first assessment's key.
    with cluster.begin() as conn:
        _session(conn)
        other = _facility(conn)
        old = _snapshot(conn, other)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with cluster.begin() as conn:
            _session(conn)
            holder = conn.scalar(text("SELECT pg_backend_pid()"))
            new = _snapshot(conn, other, prior=old)
            selection = pool.submit(_worker, cluster, pids,
                                    lambda c: _assessment(c, other, facility=other, snapshot=old))
            _assert_blocked(cluster, pids, holder)
        with pytest.raises(DBAPIError, match="was superseded"):
            selection.result(timeout=10)
    with cluster.begin() as conn:
        _session(conn)
        _assessment(conn, other, facility=other, snapshot=new)
