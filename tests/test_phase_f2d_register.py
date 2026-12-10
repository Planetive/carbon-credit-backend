"""F.2D workbook import. Synthetic workbooks only. Does not calculate emissions."""

from __future__ import annotations

import io
import threading
import uuid
import zipfile
from datetime import date
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.ghg_models import EmissionActivity
from fastapi_app.platform.energy_models import IndustrialElectricityRecord, IndustrialFuelRecord, IndustrialMeterReading
from fastapi_app.platform.import_models import IndustrialImportBatch, IndustrialImportRevision, IndustrialSourceValue
from fastapi_app.platform.imports import router as imports_router
from fastapi_app.platform.industrial_models import IndustrialMeter
from fastapi_app.platform.production_models import IndustrialMaterialMovement, IndustrialProductionRecord
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_phase_f2a_register import FACILITY_A, FACILITY_B, ORG_A, ORG_B, _ready
from tests.test_uop_drafts import UopMemorySession

SENTINEL = "CONFIDENTIAL-SENTINEL"


def _ctx(org_id, role="admin"):
    return OrgContext(user=_user(USER_A), organization_id=org_id, role=role)


def _client(session, org_id, role="admin"):
    app = FastAPI()
    app.include_router(imports_router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id, role)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _workbook(headers, rows, sheet="Operations"):
    book = Workbook()
    sheet_obj = book.active
    sheet_obj.title = sheet
    sheet_obj.append(headers)
    for row in rows:
        sheet_obj.append(list(row))
    if rows:
        quantity = sheet_obj.cell(2, 4)
        if isinstance(quantity.value, str) and quantity.value.startswith("="):
            quantity.value = quantity.value
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


def _with_cached_formula(content: bytes, cached: str) -> bytes:
    source = io.BytesIO(content)
    target = io.BytesIO()
    with zipfile.ZipFile(source, "r") as incoming, zipfile.ZipFile(target, "w") as outgoing:
        for info in incoming.infolist():
            payload = incoming.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                text = payload.decode("utf-8")
                text = text.replace("<f>1+1</f>", f"<f>1+1</f><v>{cached}</v>", 1)
                payload = text.encode("utf-8")
            outgoing.writestr(info, payload)
    return target.getvalue()


def _upload(client, content, name="synthetic.xlsx"):
    return client.post(
        "/api/v1/operations/imports/files",
        files={"file": (name, content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )


def _production_mapping(sheet="Operations"):
    return {
        "name": "synthetic-production",
        "record_type": "production",
        "sheet_name": sheet,
        "header_row": 1,
        "columns": {
            "product_code": "A",
            "product_name": "B",
            "period": "C",
            "quantity": "D",
            "unit": "E",
        },
    }


def _body(file_id, mapping, facility=FACILITY_A):
    return {"file_id": file_id, "facility_id": str(facility), "mapping": mapping}


def test_preview_does_not_write_and_commit_keeps_monthly_values_separate():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    _ready(session, ORG_B, FACILITY_B)
    client = _client(session, ORG_A)
    content = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [
            ["P-1", "Synthetic product", "2026-01-01", 50, "t"],
            ["P-2", "Synthetic product two", "2026-01-01", 30, "t"],
            ["P-3", "Synthetic product three", "2026-02-01", "-", "t"],
            ["P-4", "Synthetic product four", "2026-03-01", 0, "t"],
            ["P-5", "Synthetic product five", "2026-04-01", "", "t"],
        ],
    )
    uploaded = _upload(client, content)
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["worksheets"][0]["name"] == "Operations"
    file_id = uploaded.json()["file_id"]
    preview = client.post("/api/v1/operations/imports/preview", json=_body(file_id, _production_mapping()))
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["accepted_writes"] == 0
    assert body["periods"] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert body["mapped_columns"]
    assert session.tables[IndustrialProductionRecord] == []
    assert session.tables[IndustrialImportBatch] == []
    assert session.tables[EmissionActivity] == []
    dash = next(row for row in body["rows"] if row["row_number"] == 4)
    assert dash["fields"]["quantity"]["state"] == "token_unresolved"
    assert dash["fields"]["quantity"]["quantity"] is None
    assert dash["committable"] is False
    zero = next(row for row in body["rows"] if row["row_number"] == 5)
    assert zero["fields"]["quantity"]["state"] == "explicit_zero"
    missing = next(row for row in body["rows"] if row["row_number"] == 6)
    assert missing["fields"]["quantity"]["state"] == "missing"
    assert all(SENTINEL not in issue["message"] for issue in body["issues"])

    committed = client.post("/api/v1/operations/imports/commit", json=_body(file_id, _production_mapping()))
    assert committed.status_code == 200, committed.text
    assert committed.json()["created_count"] == 4
    records = session.tables[IndustrialProductionRecord]
    assert len(records) == 4
    january = sorted(Decimal(str(row.quantity)) for row in records if row.period_start == date(2026, 1, 1))
    assert january == [Decimal("30"), Decimal("50")]
    assert all(row.period_end == date(2026, 1, 31) for row in records if row.period_start == date(2026, 1, 1))
    assert not any(row.quantity_state == "token_unresolved" for row in records)
    zero_row = next(row for row in records if row.quantity_state == "explicit_zero")
    assert Decimal(str(zero_row.quantity)) == 0
    missing_row = next(row for row in records if row.quantity_state == "missing")
    assert missing_row.quantity is None
    source = next(row for row in session.tables[IndustrialSourceValue] if row.field_key == "quantity" and row.cell_ref == "D2")
    assert source.original_text == "50"
    assert source.sheet_name == "Operations"
    assert source.row_number == 2
    assert str(source.file_id) == file_id
    assert source.mapping_name == "synthetic-production"
    assert source.parsed_state == "reported"

    again = client.post("/api/v1/operations/imports/commit", json=_body(file_id, _production_mapping()))
    assert again.status_code == 200, again.text
    assert again.json()["created_count"] == 0
    assert again.json()["skipped_count"] > 0
    assert len(session.tables[IndustrialProductionRecord]) == 4

    changed = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [["P-1", "Synthetic product", "2026-01-01", 60, "t"]],
    )
    changed_upload = _upload(client, changed, "synthetic-revised.xlsx")
    revised = client.post(
        "/api/v1/operations/imports/commit",
        json=_body(changed_upload.json()["file_id"], _production_mapping()),
    )
    assert revised.status_code == 200, revised.text
    assert revised.json()["revision_count"] >= 1
    assert Decimal(str(next(row for row in records if row.source_reference == "Operations!2").quantity)) == Decimal("50")
    pending = client.get("/api/v1/operations/imports/revisions?status_filter=pending")
    assert pending.status_code == 200
    match = next(row for row in pending.json() if row["previous_quantity"] == "50" and row["proposed_quantity"] == "60")
    accepted = client.post(
        f"/api/v1/operations/imports/revisions/{match['id']}/accept",
        json={"reason": "Reviewed source cell"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["reviewer_id"]
    assert accepted.json()["reviewed_at"]
    assert Decimal(str(next(row for row in records if row.source_reference == "Operations!2").quantity)) == Decimal("60")
    assert session.tables[EmissionActivity] == []

    outsider = _client(session, ORG_B)
    hidden = outsider.get(f"/api/v1/operations/imports/files/{file_id}")
    assert hidden.status_code == 404
    assert session.tables[IndustrialProductionRecord] == records


def test_fuel_electricity_materials_and_formulas_stay_unmerged():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    meter = IndustrialMeter(
        organization_id=ORG_A,
        facility_id=FACILITY_A,
        source_key="REG-1",
        name="Synthetic register",
        medium="electricity",
        measurement_type="cumulative_register",
        unit="kWh",
        transmitter_state="installed",
    )
    session.add(meter)
    session.commit()
    fuel = _workbook(
        ["A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K"],
        [
            ["GAS-A", "NG", "Synthetic gas", "natural_gas", "consumption", "hhv_gcv", "2026-01-01", 10, "m3", "", ""],
            ["GAS-B", "NG", "Synthetic gas", "natural_gas", "consumption", "hhv_gcv", "2026-01-01", 10, "m3", "", ""],
            ["DSL", "DSL", "Synthetic diesel", "diesel", "consumption", "unknown", "2026-01-01", "", "", 4, "kg"],
            ["DSL", "DSL", "Synthetic diesel", "diesel", "consumption", "unknown", "2026-02-01", "", "", "", ""],
        ],
        sheet="Fuel",
    )
    fuel_mapping = {
        "name": "synthetic-fuel",
        "record_type": "fuel",
        "sheet_name": "Fuel",
        "header_row": 1,
        "columns": {
            "source_series": "A",
            "fuel_code": "B",
            "fuel_name": "C",
            "fuel_family": "D",
            "record_class": "E",
            "energy_basis": "F",
            "period": "G",
            "volume": "H",
            "volume_unit": "I",
            "mass": "J",
            "mass_unit": "K",
        },
    }
    uploaded = _upload(client, fuel, "fuel.xlsx")
    assert uploaded.status_code == 200, uploaded.text
    preview = client.post("/api/v1/operations/imports/preview", json=_body(uploaded.json()["file_id"], fuel_mapping))
    assert preview.status_code == 200, preview.text
    assert any(item["kind"] == "suspected_overlap" for item in preview.json()["issues"])
    assert session.tables[IndustrialFuelRecord] == []
    committed = client.post("/api/v1/operations/imports/commit", json=_body(uploaded.json()["file_id"], fuel_mapping))
    assert committed.status_code == 200, committed.text
    fuels = session.tables[IndustrialFuelRecord]
    assert sorted(row.source_series for row in fuels) == ["DSL", "DSL", "GAS-A", "GAS-B"]
    assert [Decimal(str(row.volume_quantity)) for row in fuels if row.source_series.startswith("GAS")] == [Decimal("10"), Decimal("10")]
    february = next(row for row in fuels if row.period_start == date(2026, 2, 1))
    assert february.mass_state == "missing"
    assert february.mass_quantity is None
    assert not any(row.period_start == date(2026, 3, 1) for row in fuels)

    power = _workbook(
        ["Series", "Role", "Band", "Period", "Quantity", "Unit"],
        [["REG-1", "purchased", "total", "2026-01-01", 10, "kWh"]],
        sheet="Power",
    )
    power_mapping = {
        "name": "synthetic-power",
        "record_type": "electricity",
        "sheet_name": "Power",
        "header_row": 1,
        "columns": {
            "source_series": "A",
            "electricity_role": "B",
            "reading_band": "C",
            "period": "D",
            "quantity": "E",
            "unit": "F",
        },
    }
    power_file = _upload(client, power, "power.xlsx")
    assert client.post("/api/v1/operations/imports/commit", json=_body(power_file.json()["file_id"], power_mapping)).status_code == 200
    readings = _workbook(
        ["Meter", "Series", "Band", "Read", "Quantity", "Unit"],
        [
            ["REG-1", "REG-1", "total", "2025-12-31", 100, "kWh"],
            ["REG-1", "REG-1", "total", "2026-01-31", 9000001, "kWh"],
        ],
        sheet="Readings",
    )
    reading_mapping = {
        "name": "synthetic-readings",
        "record_type": "meter_reading",
        "sheet_name": "Readings",
        "header_row": 1,
        "columns": {
            "meter_source_key": "A",
            "source_series": "B",
            "reading_band": "C",
            "read_on": "D",
            "quantity": "E",
            "unit": "F",
        },
    }
    reading_file = _upload(client, readings, "readings.xlsx")
    anomaly_preview = client.post("/api/v1/operations/imports/preview", json=_body(reading_file.json()["file_id"], reading_mapping))
    assert anomaly_preview.status_code == 200, anomaly_preview.text
    assert any(item["kind"] == "discrepancy" for item in anomaly_preview.json()["issues"])
    assert session.tables[IndustrialMeterReading] == []
    reading_commit = client.post("/api/v1/operations/imports/commit", json=_body(reading_file.json()["file_id"], reading_mapping))
    assert reading_commit.status_code == 200, reading_commit.text
    stored = next(row for row in session.tables[IndustrialMeterReading] if row.read_on == date(2026, 1, 31))
    assert Decimal(str(stored.quantity)) == Decimal("9000001")
    assert Decimal(str(session.tables[IndustrialElectricityRecord][0].quantity)) == Decimal("10")

    stock = _workbook(
        ["Code", "Name", "Category", "Period", "Movement", "Class", "Quantity", "Unit", "Boundary"],
        [
            ["MAT", "Synthetic material", "feedstock", "2026-01-01", "receipt", "fresh", 8, "t", "gross-store"],
            ["MAT", "Synthetic material", "feedstock", "2026-01-01", "receipt", "fresh", 8, "t", "fresh-store"],
        ],
        sheet="Stock",
    )
    stock_mapping = {
        "name": "synthetic-stock",
        "record_type": "material_movement",
        "sheet_name": "Stock",
        "header_row": 1,
        "columns": {
            "material_code": "A",
            "material_name": "B",
            "category": "C",
            "period": "D",
            "movement_type": "E",
            "feed_class": "F",
            "quantity": "G",
            "unit": "H",
            "inventory_boundary": "I",
        },
    }
    stock_file = _upload(client, stock, "stock.xlsx")
    stock_commit = client.post("/api/v1/operations/imports/commit", json=_body(stock_file.json()["file_id"], stock_mapping))
    assert stock_commit.status_code == 200, stock_commit.text
    movements = session.tables[IndustrialMaterialMovement]
    assert sorted(row.inventory_boundary for row in movements) == ["fresh-store", "gross-store"]
    assert [Decimal(str(row.quantity)) for row in movements] == [Decimal("8"), Decimal("8")]

    formula = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [["P-9", "Synthetic formula", "2026-05-01", "=1+1", "t"]],
    )
    formula_file = _upload(client, formula, "formula.xlsx")
    formula_preview = client.post("/api/v1/operations/imports/preview", json=_body(formula_file.json()["file_id"], _production_mapping()))
    assert formula_preview.status_code == 200, formula_preview.text
    parsed = formula_preview.json()["rows"][0]["fields"]["quantity"]
    assert parsed["state"] == "formula_uncached"
    assert parsed["quantity"] is None
    assert parsed["formula_text"]
    before = len(session.tables[IndustrialProductionRecord])
    assert client.post("/api/v1/operations/imports/commit", json=_body(formula_file.json()["file_id"], _production_mapping())).status_code == 200
    assert len(session.tables[IndustrialProductionRecord]) == before
    cached = _with_cached_formula(formula, "2")
    cached_file = _upload(client, cached, "cached.xlsx")
    cached_preview = client.post("/api/v1/operations/imports/preview", json=_body(cached_file.json()["file_id"], _production_mapping()))
    cached_cell = cached_preview.json()["rows"][0]["fields"]["quantity"]
    assert cached_cell["formula_text"]
    assert cached_cell["state"] == "reported"
    assert cached_cell["quantity"] == "2"
    assert session.tables[EmissionActivity] == []


def test_rejected_workbooks_viewer_and_rollback(monkeypatch):
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    rejected = _upload(client, b"PK" + SENTINEL.encode("utf-8"), "bad.xlsx")
    assert rejected.status_code == 422
    assert SENTINEL not in rejected.text
    encrypted = io.BytesIO()
    with zipfile.ZipFile(encrypted, "w") as archive:
        archive.writestr("EncryptionInfo", SENTINEL)
        archive.writestr("[Content_Types].xml", "<Types></Types>")
    encrypted_response = _upload(client, encrypted.getvalue(), "locked.xlsx")
    assert encrypted_response.status_code == 422
    assert SENTINEL not in encrypted_response.text
    assert _upload(client, _workbook(["A"], [["x"]]), "../secret.xlsx").status_code == 422
    assert _upload(client, _workbook(["A"], [["x"]]), "book.xlsm").status_code == 422
    assert _upload(client, b"PK" + (b"a" * 1_048_576), "large.xlsx").status_code == 422
    viewer = _client(session, ORG_A, role="viewer")
    assert _upload(viewer, _workbook(["A"], [["x"]]), "viewer.xlsx").status_code == 403
    assert viewer.post("/api/v1/operations/imports/preview", json=_body(str(uuid.uuid4()), _production_mapping())).status_code == 403

    content = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [["P-1", "Synthetic product", "2026-01-01", 50, "t"]],
    )
    uploaded = _upload(client, content)
    file_id = uploaded.json()["file_id"]

    def boom(db, ctx, stored, facility_id, mapping):
        db.add(IndustrialProductionRecord(
            organization_id=ORG_A,
            facility_id=FACILITY_A,
            product_id=uuid.uuid4(),
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            quantity_state="reported",
            quantity=Decimal("1"),
            unit="t",
            quality_status="as_reported",
            selected=False,
        ))
        raise RuntimeError(SENTINEL)

    monkeypatch.setattr("fastapi_app.platform.imports.persist_import", boom)
    failed = client.post("/api/v1/operations/imports/commit", json=_body(file_id, _production_mapping()))
    assert failed.status_code == 500
    assert SENTINEL not in failed.text
    assert session.tables[IndustrialProductionRecord] == []
    assert session.tables[IndustrialSourceValue] == []
    assert session.tables[EmissionActivity] == []


def test_concurrent_commits_create_one_record():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    content = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [["P-1", "Synthetic product", "2026-01-01", 50, "t"]],
    )
    uploaded = _upload(client, content)
    payload = _body(uploaded.json()["file_id"], _production_mapping())
    barrier = threading.Barrier(2)
    statuses = []

    def run():
        local = _client(session, ORG_A)
        barrier.wait()
        statuses.append(local.post("/api/v1/operations/imports/commit", json=payload).status_code)

    threads = [threading.Thread(target=run), threading.Thread(target=run)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses == [200, 200]
    assert len(session.tables[IndustrialProductionRecord]) == 1
    assert sum(row.created_count for row in session.tables[IndustrialImportBatch]) == 1
