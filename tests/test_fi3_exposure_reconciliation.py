"""FI.3 exposure reconciliation — facility counted once, legacy kept separate until confirmed."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.exposure_reconciliation.router import router as reconciliation_router
from fastapi_app.exposure_reconciliation.service import confirm_reconciliation, reconcile_records
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user

ORG = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
CP = uuid.UUID("11111111-1111-1111-1111-111111111111")
CP2 = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _party(party_id=CP, name="Borrower", sector="Energy"):
    return SimpleNamespace(id=party_id, name=name, sector=sector)


def _facility(*, facility_id=None, reference="FAC-1", currency="PKR", counterparty_id=CP):
    return SimpleNamespace(
        id=facility_id or uuid.uuid4(),
        facility_reference=reference,
        currency=currency,
        counterparty_id=counterparty_id,
    )


def _snap(
    facility,
    *,
    outstanding,
    year=2025,
    effective=True,
    superseded=None,
    currency=None,
    snap_id=None,
):
    return SimpleNamespace(
        id=snap_id or uuid.uuid4(),
        facility_id=facility.id,
        reporting_year=year,
        period_start=date(year, 1, 1),
        period_end=date(year, 12, 31),
        currency=currency or facility.currency,
        outstanding_amount=None if outstanding is None else Decimal(str(outstanding)),
        committed_amount=Decimal("0"),
        is_effective=effective,
        superseded_by_id=superseded,
    )


def _exposure(*, amount, counterparty_id=CP, exposure_id=None):
    return SimpleNamespace(
        id=exposure_id or uuid.uuid4(),
        counterparty_id=counterparty_id,
        amount_pkr=Decimal(str(amount)),
    )


def _confirm(exposure, facility):
    return SimpleNamespace(exposure_id=exposure.id, financing_facility_id=facility.id)


def _run(**kwargs):
    payload = {
        "organization_id": ORG,
        "reporting_year": 2025,
        "currency": "PKR",
        "amount_basis": "outstanding_financing",
        "facilities": [],
        "snapshots": [],
        "exposures": [],
        "counterparties": [_party()],
        "confirmations": [],
        "pcaf_rows": [],
        "pgt_rows": [],
    }
    payload.update(kwargs)
    return reconcile_records(**payload)


def test_scenario_a_one_facility_pcaf_and_pgt_count_once():
    facility = _facility()
    body = _run(
        facilities=[facility],
        snapshots=[_snap(facility, outstanding="100000000.00")],
        exposures=[_exposure(amount="100000000.00")],
        confirmations=[],
        pcaf_rows=[
            SimpleNamespace(
                id=uuid.uuid4(),
                counterparty_id=CP,
                formula_id="business-loan",
                financing_facility_id=facility.id,
            )
        ],
        pgt_rows=[
            SimpleNamespace(
                id=uuid.uuid4(),
                counterparty_id=CP,
                financing_instance_id="FAC-1",
                financing_facility_id=facility.id,
                financing_snapshot_id=uuid.uuid4(),
                reporting_year=2025,
            )
        ],
    )
    assert body["totals"]["registered_outstanding_financing"] == "100000000.00"
    assert body["totals"]["reconciled_portfolio_exposure"] is None
    assert body["status"] == "unreconciled"
    assert body["totals"]["exposure_pending_reconciliation"] == "100000000.00"


def test_scenario_a_confirmed_relationship_keeps_100m():
    facility = _facility()
    exposure = _exposure(amount="100000000.00")
    body = _run(
        facilities=[facility],
        snapshots=[_snap(facility, outstanding="100000000.00")],
        exposures=[exposure],
        confirmations=[_confirm(exposure, facility)],
    )
    assert body["status"] == "reconciled"
    assert body["totals"]["registered_outstanding_financing"] == "100000000.00"
    assert body["totals"]["reconciled_portfolio_exposure"] == "100000000.00"
    assert body["totals"]["exposure_pending_reconciliation"] == "0.00"


def test_scenario_b_two_facilities_sum_to_150m():
    first = _facility(reference="FAC-100")
    second = _facility(reference="FAC-50")
    body = _run(
        facilities=[first, second],
        snapshots=[
            _snap(first, outstanding="100000000.00"),
            _snap(second, outstanding="50000000.00"),
        ],
    )
    assert body["totals"]["registered_outstanding_financing"] == "150000000.00"
    assert body["totals"]["reconciled_portfolio_exposure"] == "150000000.00"
    assert len(body["registered_facilities"]) == 2


def test_scenario_c_multiple_pgt_assessments_do_not_multiply_financing():
    facility = _facility()
    snap = _snap(facility, outstanding="100000000.00")
    body = _run(
        facilities=[facility],
        snapshots=[snap],
        pgt_rows=[
            SimpleNamespace(
                id=uuid.uuid4(),
                counterparty_id=CP,
                financing_instance_id="FAC-1",
                financing_facility_id=facility.id,
                financing_snapshot_id=snap.id,
                reporting_year=2025,
            ),
            SimpleNamespace(
                id=uuid.uuid4(),
                counterparty_id=CP,
                financing_instance_id="FAC-1",
                financing_facility_id=facility.id,
                financing_snapshot_id=snap.id,
                reporting_year=2025,
            ),
        ],
    )
    assert body["totals"]["registered_outstanding_financing"] == "100000000.00"
    assert body["counts"]["registered_facilities"] == 1


def test_scenario_d_superseded_position_uses_current_80m():
    facility = _facility()
    old = _snap(facility, outstanding="100000000.00", effective=False, superseded=uuid.uuid4())
    current = _snap(facility, outstanding="80000000.00")
    historical = SimpleNamespace(
        id=uuid.uuid4(),
        counterparty_id=CP,
        formula_id="business-loan",
        financing_facility_id=facility.id,
        inputs={"outstanding_amount": "100000000.00"},
        financed_emissions=Decimal("12.5"),
    )
    body = _run(facilities=[facility], snapshots=[old, current], pcaf_rows=[historical])
    assert body["totals"]["registered_outstanding_financing"] == "80000000.00"
    assert historical.inputs["outstanding_amount"] == "100000000.00"
    assert historical.financed_emissions == Decimal("12.5")


def test_scenario_e_confirmed_legacy_is_not_counted_twice():
    facility = _facility()
    exposure = _exposure(amount="100000000.00")
    body = _run(
        facilities=[facility],
        snapshots=[_snap(facility, outstanding="100000000.00")],
        exposures=[exposure],
        confirmations=[_confirm(exposure, facility)],
    )
    assert body["totals"]["reconciled_portfolio_exposure"] == "100000000.00"
    assert body["counts"]["explicitly_reconciled_legacy_exposures"] == 1
    assert body["counts"]["unmatched_legacy_exposures"] == 0


def test_scenario_f_unconfirmed_overlap_stays_unresolved():
    facility = _facility()
    body = _run(
        facilities=[facility],
        snapshots=[_snap(facility, outstanding="100000000.00")],
        exposures=[_exposure(amount="100000000.00")],
    )
    assert body["status"] == "unreconciled"
    assert body["totals"]["reconciled_portfolio_exposure"] is None
    assert body["totals"]["registered_outstanding_financing"] == "100000000.00"
    assert body["totals"]["legacy_financing_exposure"] == "100000000.00"
    assert body["counts"]["unmatched_legacy_exposures"] == 1


def test_scenario_g_other_currency_is_not_added():
    pkr = _facility(reference="PKR-1", currency="PKR")
    usd = _facility(reference="USD-1", currency="USD")
    body = _run(
        facilities=[pkr, usd],
        snapshots=[
            _snap(pkr, outstanding="100000000.00"),
            _snap(usd, outstanding="50000.00"),
        ],
    )
    assert body["totals"]["registered_outstanding_financing"] == "100000000.00"
    assert body["counts"]["excluded_other_currency"] == 1
    assert body["status"] == "unreconciled"
    assert body["totals"]["reconciled_portfolio_exposure"] is None


def test_multiple_effective_snapshots_are_not_counted():
    facility = _facility()
    body = _run(
        facilities=[facility],
        snapshots=[
            _snap(facility, outstanding="100000000.00"),
            _snap(facility, outstanding="80000000.00"),
        ],
    )
    assert body["totals"]["registered_outstanding_financing"] == "0.00"
    assert body["status"] == "unreconciled"
    assert body["conflicts"][0]["kind"] == "multiple_effective_snapshots"


def test_scenario_g_other_reporting_year_is_excluded():
    facility = _facility()
    body = _run(
        facilities=[facility],
        snapshots=[_snap(facility, outstanding="100000000.00", year=2024)],
    )
    assert body["totals"]["registered_outstanding_financing"] == "0.00"
    assert body["counts"]["incomplete_records"] == 1
    assert body["excluded_period"][0]["reason"] == "reporting_year_differs"


def test_scenario_h_legacy_only_organization_keeps_exposure_total():
    body = _run(exposures=[_exposure(amount="42000000.00"), _exposure(amount="8000000.00", counterparty_id=CP2)], counterparties=[_party(), _party(CP2, "Other", "Power")])
    assert body["status"] == "legacy_only"
    assert body["totals"]["reconciled_portfolio_exposure"] == "50000000.00"
    assert body["totals"]["registered_outstanding_financing"] is None
    assert body["totals"]["legacy_financing_exposure"] == "50000000.00"


def test_historical_unbound_assessments_are_listed_not_summed():
    body = _run(
        pcaf_rows=[
            SimpleNamespace(
                id=uuid.uuid4(),
                counterparty_id=CP,
                formula_id="business-loan",
                financing_facility_id=None,
            )
        ],
        pgt_rows=[
            SimpleNamespace(
                id=uuid.uuid4(),
                counterparty_id=CP,
                financing_instance_id="legacy-loan",
                financing_facility_id=None,
                financing_snapshot_id=None,
                reporting_year=2025,
            )
        ],
        exposures=[_exposure(amount="10.00")],
    )
    assert body["counts"]["historical_pcaf_without_binding"] == 1
    assert body["counts"]["historical_pgt_without_binding"] == 1
    assert body["totals"]["reconciled_portfolio_exposure"] == "10.00"


def test_two_legacy_exposures_confirmed_to_one_facility_stay_conflicted():
    facility = _facility()
    first = _exposure(amount="60000000.00")
    second = _exposure(amount="40000000.00")
    body = _run(
        facilities=[facility],
        snapshots=[_snap(facility, outstanding="100000000.00")],
        exposures=[first, second],
        confirmations=[_confirm(first, facility), _confirm(second, facility)],
    )
    assert body["status"] == "unreconciled"
    assert body["totals"]["reconciled_portfolio_exposure"] is None
    assert any(item["kind"] == "multiple_exposures_confirmed_to_one_facility" for item in body["conflicts"])


def test_name_or_amount_equality_does_not_create_a_confirmation():
    facility = _facility()
    body = _run(
        facilities=[facility],
        snapshots=[_snap(facility, outstanding="100.00")],
        exposures=[_exposure(amount="100.00")],
        counterparties=[_party(name="Same Name")],
    )
    assert body["explicitly_reconciled_legacy_exposures"] == []
    assert body["status"] == "unreconciled"


class _Missing:
    def query(self, *_args, **_kwargs):
        raise AssertionError("cross-organization confirmation must not query after a missing tenant row")


def test_scenario_i_confirm_rejects_foreign_records(monkeypatch):
    # Foreign organization rows are invisible to the tenant-scoped lookup.
    class Session:
        def get_bind(self):
            return object()

        def query(self, model):
            return self

        def filter(self, *args, **kwargs):
            return self

        def first(self):
            return None

    monkeypatch.setattr(
        "fastapi_app.exposure_reconciliation.service._table_exists",
        lambda *_args, **_kwargs: True,
    )
    with pytest.raises(Exception) as raised:
        confirm_reconciliation(
            Session(),
            ORG_B,
            USER_A,
            exposure_id=uuid.uuid4(),
            financing_facility_id=uuid.uuid4(),
        )
    assert getattr(raised.value, "status_code", None) == 404


def test_reconciliation_api_is_organization_scoped():
    app = FastAPI()
    app.include_router(reconciliation_router, prefix="/api/v1")

    def _ctx():
        return OrgContext(user=_user(USER_A), organization_id=ORG, role="admin")

    class Session:
        def get_bind(self):
            return None

        def query(self, model):
            return self

        def filter(self, *args, **kwargs):
            return self

        def all(self):
            return []

    app.dependency_overrides[require_org_context] = _ctx
    app.dependency_overrides[get_db] = lambda: Session()
    client = TestClient(app)
    response = client.get(
        "/api/v1/exposure-reconciliation",
        params={"reporting_year": 2025, "currency": "PKR"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["organization_id"] == str(ORG)
    assert body["status"] == "empty"
