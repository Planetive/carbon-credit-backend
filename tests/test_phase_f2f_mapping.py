"""F.2F mapping ranges and fixed values. Synthetic workbooks only."""

from __future__ import annotations

import io

from openpyxl import Workbook

from fastapi_app.ghg_models import EmissionActivity
from fastapi_app.platform.energy_models import IndustrialElectricityRecord, IndustrialFuelRecord, IndustrialMeterReading
from fastapi_app.platform.import_models import IndustrialSourceValue
from fastapi_app.platform.production_models import IndustrialMaterialMovement, IndustrialProductionRecord
from tests.test_phase_f2a_register import FACILITY_A, FACILITY_B, ORG_A, ORG_B, _ready
from tests.test_phase_f2d_register import _body, _client, _upload
from tests.test_uop_drafts import UopMemorySession


def _book() -> bytes:
    book = Workbook()
    materials = book.active
    materials.title = "Materials"
    materials.append(["Synthetic materials"])
    materials.append(["Period", "Receipts", "Consumption", "Opening"])
    materials.append(["Period", "Receipts", "Consumption", "Opening"])
    materials.append(["2026-01-01", 8, 3, 20])
    materials.append(["Footnote stays outside the range"])

    months = book.create_sheet("Months")
    months.append(["Code", "Name", "January", "February"])
    months.append(["P-1", "Synthetic product", 40, 70])
    months.append(["P-2", "Synthetic product two", 10, 12])

    fuel = book.create_sheet("Fuel")
    fuel.append(["Period", "Gas volume", "Gas energy", "Diesel volume"])
    fuel.append(["2026-01-01", 10, 7, 4])

    power = book.create_sheet("Power")
    power.append(["Monthly power"])
    power.append(["Period", "Total"])
    power.append(["2026-01-01", 10])
    power.append(["Register"])
    power.append(["Read on", "Register"])
    power.append(["2026-01-31", 100])
    power.append(["2026-02-28", 140])

    meters = book.create_sheet("Meters")
    meters.append(["Key", "Name"])
    meters.append(["SYN-MTR", "Synthetic meter"])

    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


def _material(name: str, quantity_column: str, movement_type: str) -> dict:
    return {
        "name": name,
        "record_type": "material_movement",
        "sheet_name": "Materials",
        "header_row": 2,
        "start_row": 3,
        "end_row": 4,
        "columns": {"period": "A", "quantity": quantity_column},
        "constants": {
            "material_code": "PX",
            "material_name": "Synthetic feed",
            "category": "feedstock",
            "movement_type": movement_type,
            "feed_class": "fresh",
            "unit": "kg",
            "inventory_boundary": "gross-store",
        },
    }


def _mappings() -> list[dict]:
    return [
        _material("material-receipts", "B", "receipt"),
        _material("material-consumption", "C", "consumption"),
        {
            "name": "month-january",
            "record_type": "production",
            "sheet_name": "Months",
            "header_row": 1,
            "start_row": 2,
            "end_row": 3,
            "columns": {"product_code": "A", "product_name": "B", "quantity": "C"},
            "constants": {"period": "2026-01-01", "unit": "t"},
        },
        {
            "name": "month-february",
            "record_type": "production",
            "sheet_name": "Months",
            "header_row": 1,
            "start_row": 2,
            "end_row": 3,
            "columns": {"product_code": "A", "product_name": "B", "quantity": "D"},
            "constants": {"period": "2026-02-01", "unit": "t"},
        },
        {
            "name": "fuel-gas",
            "record_type": "fuel",
            "sheet_name": "Fuel",
            "header_row": 1,
            "columns": {"period": "A", "volume": "B", "energy": "C"},
            "constants": {
                "source_series": "GAS-A",
                "fuel_code": "NG",
                "fuel_name": "Synthetic gas",
                "fuel_family": "natural_gas",
                "record_class": "consumption",
                "energy_basis": "hhv_gcv",
                "volume_unit": "m3",
                "energy_unit": "MJ",
            },
        },
        {
            "name": "fuel-diesel",
            "record_type": "fuel",
            "sheet_name": "Fuel",
            "header_row": 1,
            "columns": {"period": "A", "volume": "D"},
            "constants": {
                "source_series": "GAS-B",
                "fuel_code": "DSL",
                "fuel_name": "Synthetic diesel",
                "fuel_family": "diesel",
                "record_class": "consumption",
                "energy_basis": "unknown",
                "volume_unit": "kg",
            },
        },
        {
            "name": "power-meter",
            "record_type": "meter",
            "sheet_name": "Meters",
            "header_row": 1,
            "columns": {"source_key": "A", "name": "B"},
            "constants": {
                "medium": "electricity",
                "measurement_type": "cumulative_register",
                "unit": "kWh",
                "transmitter_state": "installed",
            },
        },
        {
            "name": "power-monthly",
            "record_type": "electricity",
            "sheet_name": "Power",
            "header_row": 2,
            "start_row": 3,
            "end_row": 3,
            "columns": {"period": "A", "quantity": "B"},
            "constants": {
                "source_series": "ELEC",
                "electricity_role": "purchased",
                "reading_band": "total",
                "unit": "kWh",
            },
        },
        {
            "name": "power-register",
            "record_type": "meter_reading",
            "sheet_name": "Power",
            "header_row": 5,
            "start_row": 6,
            "end_row": 7,
            "columns": {"read_on": "A", "quantity": "B"},
            "constants": {
                "meter_source_key": "SYN-MTR",
                "source_series": "ELEC",
                "reading_band": "total",
                "unit": "kWh",
            },
        },
    ]


def test_ranges_fixed_values_and_multiple_mappings_stay_separate():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    _ready(session, ORG_B, FACILITY_B)
    client = _client(session, ORG_A)
    uploaded = _upload(client, _book(), "synthetic-layout.xlsx")
    assert uploaded.status_code == 200, uploaded.text
    file_id = uploaded.json()["file_id"]
    headers = client.post(
        "/api/v1/operations/imports/headers",
        json={"file_id": file_id, "sheet_name": "Power", "header_row": 5},
    )
    assert headers.status_code == 200, headers.text
    assert headers.json()["headers"][0]["header"] == "Read on"
    assert "100" not in headers.text

    preview = client.post(
        "/api/v1/operations/imports/preview",
        json={"file_id": file_id, "facility_id": str(FACILITY_A), "mappings": _mappings()},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["accepted_writes"] == 0
    receipt = next(item for item in body["mappings"] if item["mapping_name"] == "material-receipts")
    assert receipt["rows"][0]["row_number"] == 4
    assert all(row["row_number"] != 3 for row in receipt["rows"])
    unit = receipt["rows"][0]["fields"]["unit"]
    assert unit["origin"] == "constant"
    assert unit["cell_ref"] == "constant:unit"
    assert unit["original_text"] == "kg"
    assert session.query(IndustrialMaterialMovement).all() == []

    saved = client.post(
        "/api/v1/operations/imports/commit",
        json={"file_id": file_id, "facility_id": str(FACILITY_A), "mappings": _mappings()},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["created_count"] == 12
    movements = session.query(IndustrialMaterialMovement).all()
    assert sorted(row.movement_type for row in movements) == ["consumption", "receipt"]
    assert sorted(int(row.quantity) for row in movements) == [3, 8]
    productions = session.query(IndustrialProductionRecord).all()
    assert sorted((int(row.quantity), row.period_start.isoformat()) for row in productions) == [
        (10, "2026-01-01"),
        (12, "2026-02-01"),
        (40, "2026-01-01"),
        (70, "2026-02-01"),
    ]
    fuels = session.query(IndustrialFuelRecord).all()
    assert sorted(row.source_series for row in fuels) == ["GAS-A", "GAS-B"]
    assert len(session.query(IndustrialElectricityRecord).all()) == 1
    assert len(session.query(IndustrialMeterReading).all()) == 2
    constant = session.query(IndustrialSourceValue).filter(IndustrialSourceValue.cell_ref == "constant:unit").first()
    assert constant is not None
    assert constant.original_text == "kg"
    assert session.query(EmissionActivity).all() == []

    again = client.post(
        "/api/v1/operations/imports/commit",
        json={"file_id": file_id, "facility_id": str(FACILITY_A), "mappings": _mappings()},
    )
    assert again.status_code == 200, again.text
    assert again.json()["created_count"] == 0
    assert len(session.query(IndustrialProductionRecord).all()) == 4

    overlap = client.post(
        "/api/v1/operations/imports/commit",
        json={
            "file_id": file_id,
            "facility_id": str(FACILITY_A),
            "mappings": [_material("material-receipts-repeat", "B", "receipt")],
        },
    )
    assert overlap.status_code == 200, overlap.text
    assert overlap.json()["created_count"] == 0
    assert overlap.json()["revision_count"] >= 1
    receipts = [
        row for row in session.query(IndustrialMaterialMovement).all()
        if row.movement_type == "receipt"
    ]
    assert len(receipts) == 1

    other = client.post(
        "/api/v1/operations/imports/commit",
        json={"file_id": file_id, "facility_id": str(FACILITY_B), "mappings": _mappings()},
    )
    assert other.status_code == 404
    viewer = _client(session, ORG_A, role="viewer")
    assert viewer.post(
        "/api/v1/operations/imports/headers",
        json={"file_id": file_id, "sheet_name": "Power", "header_row": 5},
    ).status_code == 403
    assert viewer.post(
        "/api/v1/operations/imports/preview",
        json={"file_id": file_id, "facility_id": str(FACILITY_A), "mappings": _mappings()},
    ).status_code == 403


def test_reordered_rows_and_changed_values_keep_the_accepted_record():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    book = Workbook()
    sheet = book.active
    sheet.title = "Months"
    sheet.append(["Code", "Name", "Quantity"])
    sheet.append(["P-1", "Synthetic product", 40])
    sheet.append(["P-2", "Synthetic product two", 10])
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    uploaded = _upload(client, buffer.getvalue(), "synthetic-order.xlsx")
    mapping = {
        "name": "ordered-production",
        "record_type": "production",
        "sheet_name": "Months",
        "header_row": 1,
        "columns": {"product_code": "A", "product_name": "B", "quantity": "C"},
        "constants": {"period": "2026-01-01", "unit": "t"},
    }
    saved = client.post("/api/v1/operations/imports/commit", json=_body(uploaded.json()["file_id"], mapping))
    assert saved.status_code == 200, saved.text
    assert saved.json()["created_count"] == 2

    revised = Workbook()
    revised_sheet = revised.active
    revised_sheet.title = "Months"
    revised_sheet.append(["Code", "Name", "Quantity"])
    revised_sheet.append(["P-2", "Synthetic product two", 10])
    revised_sheet.append(["P-1", "Synthetic product", 55])
    revised_buffer = io.BytesIO()
    revised.save(revised_buffer)
    revised.close()
    second = _upload(client, revised_buffer.getvalue(), "synthetic-order-revised.xlsx")
    changed = client.post("/api/v1/operations/imports/commit", json=_body(second.json()["file_id"], mapping))
    assert changed.status_code == 200, changed.text
    assert changed.json()["created_count"] == 0
    assert changed.json()["revision_count"] >= 1
    quantities = sorted(row.quantity for row in session.query(IndustrialProductionRecord).all())
    assert quantities == [10, 40]
    assert session.query(EmissionActivity).all() == []


def test_rejected_choice_is_not_inferred():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    book = Workbook()
    sheet = book.active
    sheet.title = "Equipment"
    sheet.append(["Code", "Name"])
    sheet.append(["BLR", "Synthetic boiler"])
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    uploaded = _upload(client, buffer.getvalue(), "synthetic-equipment.xlsx")
    mapping = {
        "name": "equipment-fixed",
        "record_type": "equipment",
        "sheet_name": "Equipment",
        "header_row": 1,
        "columns": {"code": "A", "name": "B"},
        "constants": {
            "category": "turbine",
            "equipment_type": "steam boiler",
            "operating_status": "operating",
            "effective_on": "2026-01-01",
        },
    }
    preview = client.post("/api/v1/operations/imports/preview", json=_body(uploaded.json()["file_id"], mapping))
    assert preview.status_code == 200, preview.text
    assert any(issue["message"] == "This value is not an accepted choice." for issue in preview.json()["issues"])
    saved = client.post("/api/v1/operations/imports/commit", json=_body(uploaded.json()["file_id"], mapping))
    assert saved.status_code == 200, saved.text
    assert saved.json()["created_count"] == 0
