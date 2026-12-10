"""F.2C fuel and electricity records. In-memory only. Does not calculate emissions."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.ghg_models import EmissionActivity
from fastapi_app.platform.energy import router as energy_router
from fastapi_app.platform.energy_reconcile import electricity_reconciliation, fuel_series_checks
from fastapi_app.platform.industrial_models import IndustrialEquipment, IndustrialMeter
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_phase_f2a_register import FACILITY_A, FACILITY_B, ORG_A, ORG_B, _ready
from tests.test_uop_drafts import UopMemorySession

PERIOD = {"period_start": "2026-02-01", "period_end": "2026-02-28"}


def _ctx(org_id, role="admin"):
    return OrgContext(user=_user(USER_A), organization_id=org_id, role=role)


def _client(session, org_id, role="admin"):
    app = FastAPI()
    app.include_router(energy_router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id, role)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _assets(session):
    equipment = IndustrialEquipment(
        id=uuid.uuid4(),
        organization_id=ORG_A,
        facility_id=FACILITY_A,
        code="EQ-1",
        name="Synthetic boiler",
        category="boiler",
        equipment_type="package",
        operating_status="operating",
    )
    other = IndustrialEquipment(
        id=uuid.uuid4(),
        organization_id=ORG_A,
        facility_id=FACILITY_B,
        code="EQ-X",
        name="Other site boiler",
        category="boiler",
        equipment_type="package",
        operating_status="operating",
    )
    meter_a = IndustrialMeter(
        id=uuid.uuid4(),
        organization_id=ORG_A,
        facility_id=FACILITY_A,
        equipment_id=equipment.id,
        source_key="MTR-A",
        name="Synthetic meter A",
        medium="gas",
        measurement_type="cumulative_register",
        unit="reported",
        transmitter_state="installed",
    )
    meter_b = IndustrialMeter(
        id=uuid.uuid4(),
        organization_id=ORG_A,
        facility_id=FACILITY_A,
        equipment_id=equipment.id,
        source_key="MTR-B",
        name="Synthetic meter B",
        medium="electricity",
        measurement_type="cumulative_register",
        unit="reported",
        transmitter_state="installed",
    )
    session.add(equipment)
    session.add(other)
    session.add(meter_a)
    session.add(meter_b)
    return equipment, other, meter_a, meter_b


def _fuel(client, **overrides):
    body = {
        "facility_id": str(FACILITY_A),
        **PERIOD,
        "source_series": "SERIES-A",
        "fuel_code": "NG",
        "fuel_name": "Synthetic gas",
        "fuel_family": "natural_gas",
        "record_class": "consumption",
        "energy_basis": "hhv_gcv",
        "volume": {"quantity_state": "reported", "quantity": "10", "unit": "m3"},
        "mass": {"quantity_state": "missing", "quantity": None, "unit": None},
        "calorific": {"quantity_state": "reported", "quantity": "2", "unit": "MJ/m3"},
        "energy": {"quantity_state": "reported", "quantity": "7", "unit": "MJ"},
        "quality_status": "as_reported",
    }
    body.update(overrides)
    return client.post("/api/v1/operations/fuel", json=body)


def test_series_and_registers_are_not_combined_or_rewritten():
    facility = str(FACILITY_A)
    meter = "meter-1"

    def fuel(series, quantity, **overrides):
        row = SimpleNamespace(
            facility_id=facility,
            period_start="2026-02-01",
            period_end="2026-02-28",
            record_class="consumption",
            fuel_family="natural_gas",
            source_series=series,
            volume_state="reported",
            volume_quantity=quantity,
            volume_unit="m3",
            mass_state="missing",
            mass_quantity=None,
            mass_unit=None,
            calorific_state="missing",
            calorific_quantity=None,
            calorific_unit=None,
            energy_state="missing",
            energy_quantity=None,
            energy_unit=None,
        )
        for key, value in overrides.items():
            setattr(row, key, value)
        return row

    overlap = fuel_series_checks([fuel("SERIES-A", "10"), fuel("SERIES-B", "10")])
    assert overlap[0]["status"] == "suspected_overlap"
    assert overlap[0]["combined_total"] is None
    assert [item["source_series"] for item in overlap[0]["series"]] == ["SERIES-A", "SERIES-B"]
    assert all(item["combined_total"] is None for item in overlap[0]["series"])

    boundary = fuel_series_checks([fuel("SERIES-A", "10"), fuel("SERIES-B", "4")])
    assert boundary[0]["status"] == "unconfirmed_boundary"
    assert boundary[0]["combined_total"] is None

    repeated = fuel_series_checks([fuel("SERIES-A", "10"), fuel("SERIES-A", "3")])
    assert repeated[0]["status"] == "multiple_records"
    assert repeated[0]["series"][0]["quantities"] == ["10", "3"]
    assert repeated[0]["combined_total"] is None

    def reading(day, quantity, **overrides):
        row = SimpleNamespace(
            id=day,
            facility_id=facility,
            meter_id=meter,
            source_series="REG-1",
            reading_band="total",
            quantity_state="reported",
            quantity=quantity,
            unit="reported-unit",
            read_on=date.fromisoformat(day),
        )
        for key, value in overrides.items():
            setattr(row, key, value)
        return row

    def monthly(role, quantity, **overrides):
        row = SimpleNamespace(
            facility_id=facility,
            meter_id=meter,
            source_series="REG-1",
            reading_band="total",
            electricity_role=role,
            quantity_state="reported",
            quantity=quantity,
            unit="reported-unit",
            period_end=date(2026, 2, 28),
        )
        for key, value in overrides.items():
            setattr(row, key, value)
        return row

    earlier = reading("2026-01-31", "100")
    later = reading("2026-02-28", "140")
    balanced = electricity_reconciliation([earlier, later], [monthly("purchased", "40")])
    assert balanced[0]["status"] == "balanced"
    assert balanced[0]["compared_role"] == "purchased"
    assert balanced[0]["register_delta"] == "40"
    assert later.quantity == "140"

    flagged = electricity_reconciliation([earlier, later], [monthly("purchased", "55")])
    assert flagged[0]["status"] == "discrepancy"
    assert later.quantity == "140"

    split = electricity_reconciliation(
        [earlier, later],
        [monthly("purchased", "40"), monthly("onsite_generated", "40")],
    )
    assert split[0]["status"] == "not_combined"
    assert split[0]["roles_combined"] is False

    decreased = electricity_reconciliation(
        [reading("2026-01-31", "140"), reading("2026-02-28", "100")],
        [],
    )
    assert decreased[0]["status"] == "discrepancy"
    assert decreased[0]["register_delta"] == "-40"


def test_register_keeps_reported_fuel_and_electricity_separate():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    _ready(session, ORG_B, FACILITY_B, grant=True)
    equipment, foreign_equipment, meter_a, meter_b = _assets(session)
    client = _client(session, ORG_A)

    gas = _fuel(client, equipment_id=str(equipment.id), meter_id=str(meter_a.id))
    assert gas.status_code == 201, gas.text
    assert gas.json()["volume"]["quantity"] == "10"
    assert gas.json()["calorific"]["quantity"] == "2"
    assert gas.json()["energy"]["quantity"] == "7"
    assert gas.json()["energy_basis"] == "hhv_gcv"

    ncv = _fuel(
        client,
        source_series="SERIES-NCV",
        energy_basis="ncv",
        fuel_code="NG-NCV",
        volume={"quantity_state": "missing", "quantity": None, "unit": None},
        calorific={"quantity_state": "reported", "quantity": "2", "unit": "MJ/m3"},
        energy={"quantity_state": "reported", "quantity": "7", "unit": "MJ"},
    )
    unknown = _fuel(
        client,
        source_series="SERIES-UNK",
        energy_basis="unknown",
        fuel_code="NG-UNK",
        volume={"quantity_state": "missing", "quantity": None, "unit": None},
        calorific={"quantity_state": "missing", "quantity": None, "unit": None},
        energy={"quantity_state": "missing", "quantity": None, "unit": None},
    )
    assert ncv.status_code == 201, ncv.text
    assert unknown.status_code == 201, unknown.text

    twin = _fuel(
        client,
        source_series="SERIES-B",
        fuel_code="NG-B",
        quality_status="suspected_duplicate",
    )
    assert twin.status_code == 201, twin.text
    listed = client.get("/api/v1/operations/fuel", params={**PERIOD, "facility_id": str(FACILITY_A)}).json()
    assert len(listed) == 4
    assert {row["source_series"] for row in listed} == {"SERIES-A", "SERIES-NCV", "SERIES-UNK", "SERIES-B"}

    diesel = _fuel(
        client,
        source_series="SERIES-D",
        fuel_code="DSL",
        fuel_name="Synthetic diesel",
        fuel_family="diesel",
        record_class="purchase",
        energy_basis="unknown",
        volume={"quantity_state": "reported", "quantity": "6", "unit": "L"},
        mass={"quantity_state": "reported", "quantity": "5", "unit": "kg"},
        calorific={"quantity_state": "missing", "quantity": None, "unit": None},
        energy={"quantity_state": "missing", "quantity": None, "unit": None},
    )
    assert diesel.status_code == 201, diesel.text
    assert diesel.json()["mass"]["quantity"] == "5"
    assert diesel.json()["mass"]["unit"] == "kg"
    assert diesel.json()["volume"]["quantity"] == "6"
    assert diesel.json()["volume"]["unit"] == "L"

    missing = _fuel(
        client,
        source_series="SERIES-M",
        fuel_code="NG-M",
        volume={"quantity_state": "missing", "quantity": None, "unit": None},
        calorific={"quantity_state": "missing", "quantity": None, "unit": None},
        energy={"quantity_state": "missing", "quantity": None, "unit": None},
    )
    assert missing.status_code == 201, missing.text
    assert missing.json()["volume"]["quantity"] is None
    zero = _fuel(
        client,
        source_series="SERIES-Z",
        fuel_code="NG-Z",
        record_class="stock_issued",
        volume={"quantity_state": "explicit_zero", "quantity": "0", "unit": "m3"},
        calorific={"quantity_state": "missing", "quantity": None, "unit": None},
        energy={"quantity_state": "missing", "quantity": None, "unit": None},
    )
    assert zero.status_code == 201, zero.text
    assert zero.json()["volume"]["quantity"] == "0"
    stored_as_zero = _fuel(
        client,
        source_series="SERIES-BAD",
        fuel_code="NG-BAD",
        volume={"quantity_state": "missing", "quantity": "0", "unit": "m3"},
    )
    assert stored_as_zero.status_code == 422
    dash = _fuel(
        client,
        source_series="SERIES-DASH",
        fuel_code="NG-DASH",
        volume={"quantity_state": "reported", "quantity": "-", "unit": "m3"},
    )
    assert dash.status_code == 422
    assert "not zero" in dash.text

    purchased = client.post(
        "/api/v1/operations/electricity",
        json={
            "facility_id": str(FACILITY_A),
            "meter_id": str(meter_b.id),
            **PERIOD,
            "source_series": "REG-1",
            "electricity_role": "purchased",
            "reading_band": "on_peak",
            "supplier": "Synthetic supplier",
            "quantity_state": "reported",
            "quantity": "55",
            "unit": "reported-unit",
        },
    )
    generated = client.post(
        "/api/v1/operations/electricity",
        json={
            "facility_id": str(FACILITY_A),
            "meter_id": str(meter_b.id),
            **PERIOD,
            "source_series": "REG-1",
            "electricity_role": "onsite_generated",
            "reading_band": "on_peak",
            "generation_source": "Synthetic turbine",
            "quantity_state": "reported",
            "quantity": "40",
            "unit": "reported-unit",
        },
    )
    assert purchased.status_code == 201, purchased.text
    assert generated.status_code == 201, generated.text
    assert purchased.json()["electricity_role"] == "purchased"
    assert generated.json()["electricity_role"] == "onsite_generated"
    blank_unit = client.post(
        "/api/v1/operations/electricity",
        json={
            "facility_id": str(FACILITY_A),
            **PERIOD,
            "source_series": "REG-BLANK",
            "electricity_role": "purchased",
            "quantity_state": "unknown",
            "quantity": None,
            "unit": None,
        },
    )
    assert blank_unit.status_code == 201, blank_unit.text
    assert blank_unit.json()["unit"] is None

    first = client.post(
        "/api/v1/operations/meter-readings",
        json={
            "facility_id": str(FACILITY_A),
            "meter_id": str(meter_b.id),
            "period_start": "2026-01-01",
            "period_end": "2026-01-31",
            "read_on": "2026-01-31",
            "source_series": "REG-1",
            "reading_band": "on_peak",
            "quantity_state": "reported",
            "quantity": "100",
            "unit": "reported-unit",
        },
    )
    second = client.post(
        "/api/v1/operations/meter-readings",
        json={
            "facility_id": str(FACILITY_A),
            "meter_id": str(meter_b.id),
            **PERIOD,
            "read_on": "2026-02-28",
            "source_series": "REG-1",
            "reading_band": "on_peak",
            "quantity_state": "reported",
            "quantity": "140",
            "unit": "reported-unit",
        },
    )
    other_meter = client.post(
        "/api/v1/operations/meter-readings",
        json={
            "facility_id": str(FACILITY_A),
            "meter_id": str(meter_a.id),
            **PERIOD,
            "read_on": "2026-02-28",
            "source_series": "REG-2",
            "reading_band": "total",
            "quantity_state": "reported",
            "quantity": "9",
            "unit": "m3",
        },
    )
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert other_meter.status_code == 201, other_meter.text
    checks = client.get("/api/v1/operations/energy-checks", params={"facility_id": str(FACILITY_A)})
    assert checks.status_code == 200, checks.text
    power = [row for row in checks.json()["electricity"] if row["reading_band"] == "on_peak"]
    assert power[0]["status"] == "not_combined"
    assert power[0]["readings_unchanged"] is True
    assert second.json()["quantity"] == "140"
    fuel_checks = checks.json()["fuel"]
    overlap = [row for row in fuel_checks if row["status"] == "suspected_overlap"]
    assert overlap
    assert overlap[0]["combined_total"] is None

    steam = client.post(
        "/api/v1/operations/operating-records",
        json={
            "facility_id": str(FACILITY_A),
            "equipment_id": str(equipment.id),
            **PERIOD,
            "source_series": "STEAM-1",
            "record_kind": "steam_generation",
            "quantity_state": "reported",
            "quantity": "3",
            "unit": "t",
        },
    )
    assert steam.status_code == 201, steam.text
    unchanged = client.patch(f"/api/v1/operations/fuel/{gas.json()['id']}", json={"energy": {"quantity": "20"}})
    assert unchanged.status_code == 422
    noted = client.patch(
        f"/api/v1/operations/fuel/{gas.json()['id']}",
        json={"quality_status": "pending_review", "remark": "kept the reported energy"},
    )
    assert noted.status_code == 200, noted.text
    assert noted.json()["energy"]["quantity"] == "7"
    history = client.get(f"/api/v1/operations/fuel/{gas.json()['id']}/history")
    assert history.json()[0]["previous_quality_status"] == "as_reported"
    mismatch = _fuel(client, equipment_id=str(foreign_equipment.id), source_series="SERIES-X", fuel_code="NG-X")
    assert mismatch.status_code == 422
    assert client.delete(f"/api/v1/operations/fuel/{gas.json()['id']}").status_code == 405
    assert client.delete(f"/api/v1/operations/electricity/{purchased.json()['id']}").status_code == 405
    assert session.tables[EmissionActivity] == []

    viewer = _client(session, ORG_A, role="viewer")
    assert viewer.get("/api/v1/operations/fuel").status_code == 200
    assert _fuel(viewer, source_series="SERIES-V", fuel_code="NG-V").status_code == 403
    other = _client(session, ORG_B)
    assert other.get("/api/v1/operations/fuel").json() == []
    ungranted = UopMemorySession()
    _ready(ungranted, ORG_B, FACILITY_B, grant=False)
    assert _client(ungranted, ORG_B).get("/api/v1/operations/electricity").status_code == 403
