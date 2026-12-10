"""F.2B production and material register. In-memory only. Does not calculate emissions."""

from __future__ import annotations

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.ghg_models import EmissionActivity
from fastapi_app.platform.production import router as production_router
from fastapi_app.platform.stock_reconcile import reconcile_stock
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_phase_f2a_register import FACILITY_A, FACILITY_B, ORG_A, ORG_B, _ready
from tests.test_uop_drafts import UopMemorySession

PERIOD = {"period_start": "2026-02-01", "period_end": "2026-02-28"}


def _ctx(org_id, role="admin"):
    return OrgContext(user=_user(USER_A), organization_id=org_id, role=role)


def _client(session, org_id, role="admin"):
    app = FastAPI()
    app.include_router(production_router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id, role)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _product(client, code="SYN-P1", name="Synthetic product one", unit="t"):
    return client.post(
        "/api/v1/operations/products",
        json={"code": code, "name": name, "production_unit": unit},
    )


def _material(client, code="SYN-M1", name="Synthetic material", category="feedstock", unit="kg"):
    return client.post(
        "/api/v1/operations/materials",
        json={"code": code, "name": name, "category": category, "measurement_unit": unit},
    )


def _production(client, facility_id, product_id, **overrides):
    body = {
        "facility_id": str(facility_id),
        "product_id": str(product_id),
        **PERIOD,
        "quantity_state": "reported",
        "quantity": "12.50",
        "unit": "t",
        "quality_status": "as_reported",
        "source_reference": "synthetic sheet",
        "remark": "synthetic",
    }
    body.update(overrides)
    return client.post("/api/v1/operations/production", json=body)


def _movement(client, facility_id, material_id, **overrides):
    body = {
        "facility_id": str(facility_id),
        "material_id": str(material_id),
        **PERIOD,
        "movement_type": "receipt",
        "feed_class": "fresh",
        "quantity_state": "reported",
        "quantity": "5",
        "unit": "kg",
        "quantity_origin": "reported",
        "inventory_boundary": "site-store",
        "quality_status": "as_reported",
    }
    body.update(overrides)
    return client.post("/api/v1/operations/material-movements", json=body)


def test_stock_identity_flags_a_difference_without_combining_feed_classes():
    facility = str(FACILITY_A)
    material = "material-1"
    other = "material-2"
    base = {
        "facility_id": facility,
        "material_id": material,
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "inventory_boundary": "site-store",
        "unit": "kg",
        "quantity_origin": "reported",
        "feed_class": "fresh",
    }

    def row(movement_type, quantity, **overrides):
        item = {
            **base,
            "movement_type": movement_type,
            "quantity_state": "reported",
            "quantity": quantity,
        }
        item.update(overrides)
        return item

    balanced = reconcile_stock(
        [
            row("opening_stock", "10"),
            row("receipt", "4"),
            row("receipt", "1"),
            row("transfer_in", "2"),
            row("transfer_out", "1"),
            row("consumption", "3"),
            row("adjustment_increase", "1"),
            row("adjustment_decrease", "1"),
            row("closing_stock", "13"),
        ]
    )
    assert balanced[0]["status"] == "balanced"
    assert balanced[0]["expected_closing"] == "13"
    assert balanced[0]["consumption_basis"] == "reported"

    broken = reconcile_stock(
        [
            row("opening_stock", "10"),
            row("receipt", "5"),
            row("consumption", "3"),
            row("closing_stock", "11"),
        ]
    )
    assert broken[0]["status"] == "discrepancy"
    assert broken[0]["closing"] == "11"
    assert broken[0]["expected_closing"] == "12"

    split = reconcile_stock(
        [
            row("opening_stock", "10", feed_class="not_applicable"),
            row("receipt", "5", feed_class="fresh"),
            row("consumption", "3", feed_class="fresh"),
            row("consumption", "1", feed_class="recycled"),
            row("closing_stock", "11", feed_class="not_applicable"),
        ]
    )
    assert split[0]["status"] == "not_combined"
    assert split[0]["receipts"] is None
    assert split[0]["consumption_by_feed"]["fresh"] == "3"
    assert split[0]["consumption_by_feed"]["recycled"] == "1"

    inferred = reconcile_stock(
        [
            row("opening_stock", "10"),
            row("consumption", "4", quantity_origin="inferred"),
            row("closing_stock", "6"),
        ]
    )
    assert inferred[0]["status"] == "balanced"
    assert inferred[0]["consumption_basis"] == "inferred"
    assert inferred[0]["reported_consumption"] is None

    both = reconcile_stock(
        [
            row("opening_stock", "10"),
            row("consumption", "4"),
            row("consumption", "9", quantity_origin="inferred"),
            row("closing_stock", "6"),
        ]
    )
    assert both[0]["consumption_basis"] == "reported"
    assert both[0]["expected_closing"] == "6"
    assert both[0]["inferred_consumption"] == "9"

    missing = reconcile_stock(
        [
            row("opening_stock", None, quantity_state="missing"),
            row("closing_stock", "0", quantity_state="explicit_zero"),
        ]
    )
    assert missing[0]["status"] == "insufficient"
    assert missing[0]["opening"] is None

    separated = reconcile_stock(
        [
            row("opening_stock", "1", unit="kg"),
            row("closing_stock", "1", unit="kg"),
            row("opening_stock", "1", unit="t", material_id=other),
            row("closing_stock", "9", unit="t", material_id=other),
            row("opening_stock", "1", inventory_boundary="yard"),
            row("closing_stock", "1", inventory_boundary="yard"),
        ]
    )
    assert {item["status"] for item in separated} == {"balanced", "discrepancy"}
    assert len(separated) == 3


def test_register_keeps_many_rows_and_does_not_rewrite_quantities():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    first = _product(client)
    second = _product(client, code="SYN-P2", name="Synthetic product two")
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    early = _production(client, FACILITY_A, first.json()["id"], quantity="12.50", selected=True)
    later = _production(client, FACILITY_A, first.json()["id"], quantity="13.00", selected=True)
    other = _production(client, FACILITY_A, second.json()["id"], quantity="1")
    assert early.status_code == 201, early.text
    assert later.status_code == 201, later.text
    assert other.status_code == 201, other.text
    rows = client.get("/api/v1/operations/production", params=PERIOD).json()
    assert len(rows) == 3
    assert early.json()["quantity"] == "12.50"
    selected = [row for row in rows if row["product_id"] == first.json()["id"] and row["selected"]]
    assert len(selected) == 1
    assert selected[0]["id"] == later.json()["id"]
    unchanged = client.patch(
        f"/api/v1/operations/production/{early.json()['id']}",
        json={"quantity": "0", "unit": "kg"},
    )
    assert unchanged.status_code == 422
    noted = client.patch(
        f"/api/v1/operations/production/{early.json()['id']}",
        json={"remark": "kept the first figure", "quality_status": "as_reported"},
    )
    assert noted.status_code == 200, noted.text
    assert noted.json()["quantity"] == "12.50"
    history = client.get(f"/api/v1/operations/production/{early.json()['id']}/history")
    assert history.status_code == 200
    assert history.json()[0]["previous_remark"] == "synthetic"
    missing = _production(
        client,
        FACILITY_A,
        second.json()["id"],
        quantity_state="missing",
        quantity=None,
        unit=None,
    )
    assert missing.status_code == 201, missing.text
    assert missing.json()["quantity"] is None
    zero_as_missing = _production(
        client,
        FACILITY_A,
        second.json()["id"],
        quantity_state="missing",
        quantity="0",
        unit="t",
    )
    assert zero_as_missing.status_code == 422
    explicit = _production(
        client,
        FACILITY_A,
        second.json()["id"],
        quantity_state="explicit_zero",
        quantity="0",
        unit="t",
    )
    assert explicit.status_code == 201, explicit.text
    assert explicit.json()["quantity"] == "0"

    material = _material(client)
    assert material.status_code == 201, material.text
    material_id = material.json()["id"]
    assert _movement(client, FACILITY_A, material_id, movement_type="opening_stock", quantity="10").status_code == 201
    assert _movement(client, FACILITY_A, material_id, movement_type="receipt", quantity="5").status_code == 201
    assert _movement(client, FACILITY_A, material_id, movement_type="receipt", quantity="1", feed_class="unknown").status_code == 201
    assert _movement(client, FACILITY_A, material_id, movement_type="consumption", quantity="4").status_code == 201
    recycled = _movement(
        client,
        FACILITY_A,
        material_id,
        movement_type="consumption",
        quantity="1",
        feed_class="recycled",
    )
    assert recycled.status_code == 201, recycled.text
    assert _movement(client, FACILITY_A, material_id, movement_type="transfer_out", quantity="1", feed_class="not_applicable").status_code == 201
    assert _movement(
        client,
        FACILITY_A,
        material_id,
        movement_type="adjustment_decrease",
        quantity="1",
        feed_class="not_applicable",
    ).status_code == 201
    closing = _movement(client, FACILITY_A, material_id, movement_type="closing_stock", quantity="9", feed_class="not_applicable")
    assert closing.status_code == 201, closing.text
    unknown_class = _movement(
        client,
        FACILITY_A,
        material_id,
        movement_type="consumption",
        quantity_state="unknown",
        quantity=None,
        unit=None,
        feed_class="unknown",
    )
    assert unknown_class.status_code == 201, unknown_class.text
    assert unknown_class.json()["quantity"] is None
    inferred_receipt = _movement(client, FACILITY_A, material_id, quantity_origin="inferred")
    assert inferred_receipt.status_code == 422
    checks = client.get("/api/v1/operations/reconciliation", params={**PERIOD, "facility_id": str(FACILITY_A)})
    assert checks.status_code == 200, checks.text
    group = checks.json()[0]
    assert group["status"] == "not_combined"
    assert group["closing"] == "9"
    assert "were not added into one feed" in group["note"]
    assert client.delete(f"/api/v1/operations/production/{early.json()['id']}").status_code == 405
    assert client.delete(f"/api/v1/operations/material-movements/{closing.json()['id']}").status_code == 405
    assert session.tables[EmissionActivity] == []


def test_viewer_and_other_organization_cannot_change_production():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    _ready(session, ORG_B, FACILITY_B, grant=True)
    editor = _client(session, ORG_A)
    product = _product(editor)
    assert product.status_code == 201
    created = _production(editor, FACILITY_A, product.json()["id"])
    assert created.status_code == 201
    viewer = _client(session, ORG_A, role="viewer")
    assert viewer.get("/api/v1/operations/production").status_code == 200
    assert _production(viewer, FACILITY_A, product.json()["id"]).status_code == 403
    other = _client(session, ORG_B)
    assert _production(other, FACILITY_A, product.json()["id"]).status_code == 404
    foreign_product = _product(other, code="OTHER")
    assert _production(editor, FACILITY_A, foreign_product.json()["id"]).status_code == 404
    assert _production(editor, FACILITY_B, product.json()["id"]).status_code == 404
    assert other.get("/api/v1/operations/products").json() == [foreign_product.json()]
    ungranted = UopMemorySession()
    _ready(ungranted, ORG_B, FACILITY_B, grant=False)
    assert _client(ungranted, ORG_B).get("/api/v1/operations/products").status_code == 403
