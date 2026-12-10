"""F.2A register API. In-memory only. Does not calculate emissions."""

from __future__ import annotations

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.ghg_models import EmissionActivity
from fastapi_app.platform.onboarding.recommend import build_recommendation
from fastapi_app.platform.operations import router as operations_router
from fastapi_app.platform.tenancy.models import Facility, OrganizationModuleGrant, OrganizationProfile
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_phase_d_onboarding import _codes, _modules
from tests.test_uop_drafts import UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
FACILITY_A = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
FACILITY_B = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")


def _ctx(org_id, role="admin"):
    return OrgContext(user=_user(USER_A), organization_id=org_id, role=role)


def _client(session, org_id, role="admin"):
    app = FastAPI()
    app.include_router(operations_router, prefix="/api/v1")
    app.dependency_overrides[require_org_context] = lambda: _ctx(org_id, role)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _ready(session, org_id, facility_id, *, grant=True):
    session.add(
        OrganizationProfile(
            organization_id=org_id,
            customer_type="corporate_operator",
            access_mode="enforced",
            countries=["PK"],
            configuration={},
        )
    )
    session.add(Facility(id=facility_id, organization_id=org_id, name="Synthetic plant", country_code="PK", status="active"))
    if grant:
        session.add(
            OrganizationModuleGrant(
                organization_id=org_id,
                module_code="industrial_operations",
                enabled=True,
                review_note="synthetic",
            )
        )


def _equipment(client, facility_id, **overrides):
    body = {
        "facility_id": str(facility_id),
        "code": "BLR-A",
        "name": "Synthetic boiler",
        "category": "boiler",
        "equipment_type": "package",
        "operating_status": "operating",
        "effective_on": "2025-01-01",
        "source_reference": "synthetic register",
    }
    body.update(overrides)
    return client.post("/api/v1/operations/equipment", json=body)


def test_recommendations_do_not_grant_the_operations_register():
    result = build_recommendation(
        {
            "customer_type": "corporate_operator",
            "primary_industry": "chemical_manufacturing",
            "burn_fuel": "yes",
            "pta": "yes",
        },
        _modules("corporate_stationary"),
    )
    assert "industrial_operations" not in _codes(result["recommended"])
    assert "industrial_operations" not in _codes(result["authorized"])


def test_register_keeps_history_meters_and_absent_transmitters():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    created = _equipment(client, FACILITY_A)
    assert created.status_code == 201, created.text
    equipment_id = created.json()["id"]
    turbine = _equipment(
        client,
        FACILITY_A,
        code="GTG-1",
        name="Synthetic turbine",
        category="gas_turbine",
        equipment_type="frame",
        operating_status="operating",
    )
    _equipment(client, FACILITY_A, code="GEN-1", name="Synthetic generator", category="generator", equipment_type="diesel")
    _equipment(client, FACILITY_A, code="RX-1", name="Synthetic reactor", category="reactor", equipment_type="oxidation")
    _equipment(
        client,
        FACILITY_A,
        code="CR-1",
        name="Synthetic crystallizer",
        category="crystallizer",
        equipment_type="first",
    )
    assert turbine.status_code == 201
    offline = client.post(
        f"/api/v1/operations/equipment/{turbine.json()['id']}/status",
        json={"operating_status": "offline", "effective_on": "2025-03-27", "source_reference": "synthetic note"},
    )
    assert offline.status_code == 201, offline.text
    history = client.get(f"/api/v1/operations/equipment/{turbine.json()['id']}/status")
    assert {row["operating_status"] for row in history.json()} == {"operating", "offline"}
    steam = client.post(
        "/api/v1/operations/meters",
        json={
            "facility_id": str(FACILITY_A),
            "equipment_id": equipment_id,
            "source_key": "SYN-STEAM-1",
            "name": "Synthetic steam flow",
            "medium": "steam",
            "measurement_type": "flow",
            "unit": "t/h",
            "transmitter_state": "installed",
        },
    )
    gas = client.post(
        "/api/v1/operations/meters",
        json={
            "facility_id": str(FACILITY_A),
            "equipment_id": equipment_id,
            "source_key": "SYN-GAS-1",
            "name": "Synthetic gas tag",
            "medium": "gas",
            "measurement_type": "interval_quantity",
            "unit": "unknown",
            "transmitter_state": "unknown",
        },
    )
    site_meter = client.post(
        "/api/v1/operations/meters",
        json={
            "facility_id": str(FACILITY_A),
            "source_key": "SYN-POWER-1",
            "name": "Synthetic site power",
            "medium": "electricity",
            "measurement_type": "power",
            "unit": "MW",
            "transmitter_state": "installed",
            "calibration_note": "synthetic certificate",
        },
    )
    assert steam.status_code == 201, steam.text
    assert gas.status_code == 201, gas.text
    assert gas.json()["unit"] == "unknown"
    assert site_meter.status_code == 201, site_meter.text
    assert site_meter.json()["equipment_id"] is None
    linked = client.get("/api/v1/operations/meters", params={"equipment_id": equipment_id})
    assert {row["source_key"] for row in linked.json()} == {"SYN-STEAM-1", "SYN-GAS-1"}
    absent = client.post(
        "/api/v1/operations/streams",
        json={
            "facility_id": str(FACILITY_A),
            "equipment_id": turbine.json()["id"],
            "stream_role": "outlet_offgas",
            "transmitter_state": "absent",
            "source_reference": "no dedicated transmitter",
        },
    )
    assert absent.status_code == 201, absent.text
    assert absent.json()["meter_id"] is None
    invented = client.post(
        "/api/v1/operations/meters",
        json={
            "facility_id": str(FACILITY_A),
            "source_key": "MADE-UP-OUTLET",
            "name": "Should be rejected",
            "medium": "flow",
            "measurement_type": "flow",
            "unit": "Nm3/h",
            "transmitter_state": "absent",
        },
    )
    assert invented.status_code == 422
    blank_unit = client.post(
        "/api/v1/operations/meters",
        json={
            "facility_id": str(FACILITY_A),
            "source_key": "SYN-BLANK",
            "name": "Blank unit",
            "medium": "gas",
            "measurement_type": "flow",
            "unit": " ",
            "transmitter_state": "installed",
        },
    )
    assert blank_unit.status_code == 422
    assert session.tables[EmissionActivity] == []


def test_viewer_and_other_organization_cannot_change_the_register():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    _ready(session, ORG_B, FACILITY_B, grant=False)
    editor = _client(session, ORG_A)
    created = _equipment(editor, FACILITY_A)
    assert created.status_code == 201
    viewer = _client(session, ORG_A, role="viewer")
    assert viewer.get("/api/v1/operations/equipment").status_code == 200
    denied = _equipment(viewer, FACILITY_A, code="NO-WRITE")
    assert denied.status_code == 403
    ungranted = _client(session, ORG_B)
    assert ungranted.get("/api/v1/operations/equipment").status_code == 403
    foreign = _equipment(editor, FACILITY_B, code="OTHER-SITE")
    assert foreign.status_code == 404
    assert editor.delete(f"/api/v1/operations/equipment/{created.json()['id']}").status_code == 405
