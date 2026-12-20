"""PGT.4A.3 financing register API. In-memory. Migrations are not applied here."""

from __future__ import annotations

import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.financing_register.models import FinancingAuditEvent, FinancingFacility
from fastapi_app.financing_register.router import router as financing_router
from fastapi_app.financing_register import service as financing_service
from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.pgt.router import router as pgt_router
from fastapi_app.platform.access.authorization import (
    financing_register_explicitly_entitled,
    module_is_granted,
    require_module_access,
)
from fastapi_app.platform.modules.registry import get_module
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import USER_A, _user
from tests.test_uop_drafts import UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
CP_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
CP_A2 = uuid.UUID("11111111-1111-1111-1111-111111111112")
CP_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
VERSION = "pgt-methodology-2025.2a"
ROOT = Path(__file__).resolve().parents[1]


def _ctx(org_id, role="admin", user_id=USER_A):
    return OrgContext(user=_user(user_id), organization_id=org_id, role=role)


def _client(session, org_id, user_id=USER_A, role="admin", *, include_pgt=True):
    app = FastAPI()
    app.include_router(financing_router, prefix="/api/v1")
    if include_pgt:
        app.include_router(pgt_router, prefix="/api/v1")

    def _override():
        return _ctx(org_id, role=role, user_id=user_id)

    app.dependency_overrides[require_org_context] = _override
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _profile(session, org_id, *, access_mode="enforced", modules=None):
    session.add(
        OrganizationProfile(
            organization_id=org_id,
            customer_type="financial_institution",
            access_mode=access_mode,
            countries=["PK"],
            configuration={},
        )
    )
    for code in modules or ():
        session.add(
            OrganizationModuleGrant(
                organization_id=org_id,
                module_code=code,
                enabled=True,
                review_note="synthetic",
            )
        )


def _counterparty(session, org_id, counterparty_id, name="Borrower"):
    session.add(
        Counterparty(
            id=counterparty_id,
            user_id=USER_A,
            name=name,
            sector="Manufacturing",
            geography="PK",
            counterparty_type="corporate",
            organization_id=org_id,
        )
    )


def _emission(session, org_id, counterparty_id, instance_id, formula_id="business-loan"):
    session.add(
        FinancedEmission(
            organization_id=org_id,
            user_id=USER_A,
            counterparty_id=counterparty_id,
            formula_id=formula_id,
            inputs={"financing_instance_id": instance_id},
            results={},
        )
    )


def _ready(session, org_id=ORG_A, *, modules=("financing_register",)):
    _profile(session, org_id, modules=modules)
    _counterparty(session, org_id, CP_A, "Borrower A")
    _counterparty(session, org_id, CP_A2, "Borrower A2")


def _facility_body(**overrides):
    body = {
        "counterparty_id": str(CP_A),
        "facility_reference": "FAC-001",
        "instrument_type": "term_loan",
        "currency": "PKR",
        "status": "active",
        "initial_snapshot": {
            "reporting_year": 2026,
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "as_of_date": "2026-12-31",
            "committed_amount": "1000.00",
            "disbursed_amount": "800.00",
            "outstanding_amount": "750.00",
            "taxonomy_assessment_amount": None,
        },
    }
    body.update(overrides)
    return body


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")


def test_module_stays_planned_and_non_reportable(enabled):
    session = UopMemorySession()
    _profile(session, ORG_A, modules=("financing_register", "industrial_operations"))
    assert get_module("financing_register").status == "planned"
    assert get_module("financing_register").reporting_eligible is False
    assert module_is_granted(session, ORG_A, get_module("financing_register")) is False
    assert module_is_granted(session, ORG_A, get_module("industrial_operations")) is False
    assert get_module("industrial_operations").status == "deferred"
    assert financing_register_explicitly_entitled(session, ORG_A) is True
    require_module_access(session, _ctx(ORG_A), "financing_register", action="edit")


def test_create_facility_without_pcaf_and_pgt_draft(enabled):
    session = UopMemorySession()
    _ready(session, modules=("financing_register", "pgt_taxonomy"))
    client = _client(session, ORG_A)
    created = client.post("/api/v1/financing-facilities/", json=_facility_body())
    assert created.status_code == 201, created.text
    facility = created.json()
    assert facility["instance_key"]
    assert Decimal(str(facility["latest_effective_snapshot"]["outstanding_amount"])) == Decimal("750.00")
    assert facility["latest_effective_snapshot"]["taxonomy_assessment_amount"] is None
    assert facility["latest_effective_snapshot"]["warnings"] == []

    draft = client.post(
        "/api/v1/pgt-taxonomy/assessments",
        json={
            "counterparty_id": str(CP_A),
            "financing_instance_id": facility["instance_key"],
            "reporting_year": 2026,
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "methodology_version": VERSION,
            "currency": "PKR",
            "amount_basis": "outstanding_financing",
        },
    )
    assert draft.status_code == 201, draft.text
    assert draft.json()["financing_instance_id"] == facility["instance_key"]

    options = client.get(f"/api/v1/pgt-taxonomy/financing-options?counterparty_id={CP_A}")
    assert options.status_code == 200
    keys = [row["financing_instance_id"] for row in options.json()["items"]]
    assert facility["instance_key"] in keys
    assert options.json()["items"][0]["facility_reference"] == "FAC-001"


def test_legacy_pcaf_identity_and_ambiguous_rejection(enabled):
    session = UopMemorySession()
    _ready(session, modules=("financing_register", "pgt_taxonomy"))
    _emission(session, ORG_A, CP_A, "legacy-pcaf-key")
    _emission(session, ORG_A, CP_A, "shared-collision-key")
    _emission(session, ORG_A, CP_A2, "shared-collision-key")
    client = _client(session, ORG_A)

    ok = client.post(
        "/api/v1/pgt-taxonomy/assessments",
        json={
            "counterparty_id": str(CP_A),
            "financing_instance_id": "legacy-pcaf-key",
            "reporting_year": 2025,
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
            "methodology_version": VERSION,
            "currency": "PKR",
            "amount_basis": "outstanding_financing",
        },
    )
    assert ok.status_code == 201, ok.text

    bad = client.post(
        "/api/v1/pgt-taxonomy/assessments",
        json={
            "counterparty_id": str(CP_A),
            "financing_instance_id": "shared-collision-key",
            "reporting_year": 2025,
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
            "methodology_version": VERSION,
            "currency": "PKR",
            "amount_basis": "outstanding_financing",
        },
    )
    assert bad.status_code == 422

    collide = client.post(
        "/api/v1/financing-facilities/",
        json=_facility_body(reuse_financing_instance_id="shared-collision-key", facility_reference="FAC-COL"),
    )
    assert collide.status_code == 422
    assert "ambiguous" in collide.json()["detail"].lower()

    options = client.get("/api/v1/pgt-taxonomy/financing-options").json()["items"]
    keys = {row["financing_instance_id"] for row in options}
    assert "legacy-pcaf-key" in keys
    assert "shared-collision-key" not in keys


def test_facility_ownership_blocks_pcaf_fallback(enabled):
    session = UopMemorySession()
    _ready(session, modules=("financing_register", "pgt_taxonomy"))
    _emission(session, ORG_A, CP_A2, "owned-key")
    client = _client(session, ORG_A)
    created = client.post(
        "/api/v1/financing-facilities/",
        json=_facility_body(
            facility_reference="FAC-OWN",
            reuse_financing_instance_id=None,
        ),
    )
    # Minted key facility for CP_A, then plant a conflicting PCAF-looking key via direct create with reuse after emission on A
    minted = created.json()["instance_key"]
    assert financing_service.financing_instance_is_owned(session, ORG_A, CP_A, minted)

    # Create facility for CP_A with a key, then PCAF row for CP_A2 with same key must not unlock CP_A2 drafts
    reuse = client.post(
        "/api/v1/financing-facilities/",
        json=_facility_body(
            facility_reference="FAC-TRUST",
            reuse_financing_instance_id="owned-key",
            counterparty_id=str(CP_A2),
            initial_snapshot=None,
        ),
    )
    assert reuse.status_code == 201, reuse.text
    # Conflict: if someone adds PCAF for CP_A with same key, facility for CP_A2 still blocks CP_A
    _emission(session, ORG_A, CP_A, "owned-key")
    assert financing_service.financing_instance_is_owned(session, ORG_A, CP_A2, "owned-key") is True
    assert financing_service.financing_instance_is_owned(session, ORG_A, CP_A, "owned-key") is False


def test_cross_org_and_grants(enabled, monkeypatch):
    session = UopMemorySession()
    _ready(session, ORG_A, modules=("financing_register",))
    _profile(session, ORG_B, modules=())
    _counterparty(session, ORG_B, CP_B, "Other")
    client = _client(session, ORG_A)
    created = client.post("/api/v1/financing-facilities/", json=_facility_body(initial_snapshot=None))
    assert created.status_code == 201
    facility_id = created.json()["id"]

    other = _client(session, ORG_B)
    assert other.get("/api/v1/financing-facilities/").status_code == 403
    _profile(session, ORG_B, modules=("financing_register",))  # duplicate profile may exist
    # Replace B grants: add grant row
    session.add(
        OrganizationModuleGrant(
            organization_id=ORG_B,
            module_code="financing_register",
            enabled=True,
            review_note="synthetic",
        )
    )
    entitled = _client(session, ORG_B)
    assert entitled.get(f"/api/v1/financing-facilities/{facility_id}").status_code == 404

    viewer = _client(session, ORG_A, role="viewer")
    assert viewer.post("/api/v1/financing-facilities/", json=_facility_body(facility_reference="X")).status_code == 403

    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "0")
    assert client.get("/api/v1/financing-facilities/").status_code == 403


def test_pgt_only_read_and_module_link_visibility(enabled):
    session = UopMemorySession()
    _ready(session, modules=("financing_register",))
    writer = _client(session, ORG_A)
    created = writer.post("/api/v1/financing-facilities/", json=_facility_body(initial_snapshot=None))
    facility_id = created.json()["id"]
    instance = created.json()["instance_key"]
    _emission(session, ORG_A, CP_A, instance)

    # PGT-only org can read facilities via PGT entitlement, not write
    session2 = UopMemorySession()
    # reuse same rows by sharing session instead
    session.add(
        OrganizationModuleGrant(
            organization_id=ORG_A,
            module_code="pgt_taxonomy",
            enabled=True,
            review_note="synthetic",
        )
    )
    # Remove financing_register grant: mark disabled
    for row in list(session.tables.get(OrganizationModuleGrant, [])):
        if row.module_code == "financing_register" and row.organization_id == ORG_A:
            row.enabled = False

    pgt_client = _client(session, ORG_A)
    listed = pgt_client.get("/api/v1/financing-facilities/")
    assert listed.status_code == 200, listed.text
    assert pgt_client.post("/api/v1/financing-facilities/", json=_facility_body(facility_reference="NO")).status_code == 403

    links = pgt_client.get(f"/api/v1/financing-facilities/{facility_id}/links").json()
    assert links["pcaf"] == []
    assert links["pgt"] == []

    # Restore financing grant + pcaf + pgt
    for row in list(session.tables.get(OrganizationModuleGrant, [])):
        if row.module_code == "financing_register":
            row.enabled = True
    session.add(
        OrganizationModuleGrant(
            organization_id=ORG_A,
            module_code="pcaf_financed",
            enabled=True,
            review_note="synthetic",
        )
    )
    full = _client(session, ORG_A)
    # also need pgt assessment for pgt links
    from fastapi_app.pgt.models import PgtAssessment
    from datetime import date

    session.add(
        PgtAssessment(
            organization_id=ORG_A,
            counterparty_id=CP_A,
            financing_instance_id=instance,
            reporting_year=2026,
            period_start=date(2026, 1, 1),
            period_end=date(2026, 12, 31),
            methodology_version=VERSION,
            currency="PKR",
            amount_basis="outstanding_financing",
            status="draft",
        )
    )
    for row in session.tables.get(FinancedEmission, []):
        if row.counterparty_id == CP_A:
            row.financing_facility_id = uuid.UUID(facility_id)
    visible = full.get(f"/api/v1/financing-facilities/{facility_id}/links").json()
    assert len(visible["pcaf"]) == 1
    assert len(visible["pgt"]) == 1


def test_snapshot_correction_precision_null_zero_and_warnings(enabled):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    created = client.post(
        "/api/v1/financing-facilities/",
        json=_facility_body(
            initial_snapshot={
                "reporting_year": 2026,
                "period_start": "2026-01-01",
                "period_end": "2026-12-31",
                "as_of_date": "2026-12-31",
                "committed_amount": "100.00",
                "disbursed_amount": "120.00",
                "outstanding_amount": "0.00",
                "taxonomy_assessment_amount": None,
            }
        ),
    )
    assert created.status_code == 201, created.text
    snap = created.json()["latest_effective_snapshot"]
    assert Decimal(str(snap["outstanding_amount"])) == Decimal("0.00")
    assert snap["taxonomy_assessment_amount"] is None
    assert "disbursed_amount exceeds committed_amount" in snap["warnings"]

    facility_id = created.json()["id"]
    snap_id = snap["id"]
    corrected = client.post(
        f"/api/v1/financing-facilities/{facility_id}/snapshots/{snap_id}/correct",
        json={
            "correction_reason": "Fix as-of date",
            "as_of_date": "2026-06-30",
            "outstanding_amount": "90.00",
            "disbursed_amount": "100.00",
            "committed_amount": "100.00",
        },
    )
    assert corrected.status_code == 201, corrected.text
    assert corrected.json()["is_effective"] is True
    assert corrected.json()["supersedes_snapshot_id"] == snap_id
    history = client.get(f"/api/v1/financing-facilities/{facility_id}/snapshots").json()
    assert history["total"] == 2
    prior = next(row for row in history["items"] if row["id"] == snap_id)
    assert prior["is_effective"] is False
    assert prior["superseded_by_id"] == corrected.json()["id"]

    bad = client.post(
        f"/api/v1/financing-facilities/{facility_id}/snapshots",
        json={
            "reporting_year": 2026,
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "as_of_date": "2026-03-31",
            "outstanding_amount": "-1",
            "currency": "PKR",
        },
    )
    assert bad.status_code == 422


def test_allocations_and_idempotent_create(enabled):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    first = client.post(
        "/api/v1/financing-facilities/",
        headers={"Idempotency-Key": "create-1"},
        json=_facility_body(),
    )
    assert first.status_code == 201
    facility_id = first.json()["id"]
    snap_id = first.json()["latest_effective_snapshot"]["id"]
    replay = client.post(
        "/api/v1/financing-facilities/",
        headers={"Idempotency-Key": "create-1"},
        json=_facility_body(),
    )
    assert replay.status_code == 200
    assert replay.json()["id"] == facility_id
    conflict = client.post(
        "/api/v1/financing-facilities/",
        headers={"Idempotency-Key": "create-1"},
        json=_facility_body(facility_reference="OTHER"),
    )
    assert conflict.status_code == 409

    replaced = client.put(
        f"/api/v1/financing-facilities/{facility_id}/allocations",
        json={
            "snapshot_id": snap_id,
            "amount_kind": "outstanding",
            "allocations": [
                {"label": "A", "share": "0.40", "amount": "300.00"},
                {"label": "B", "share": "0.60", "amount": "450.00"},
            ],
        },
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["total"] == 2

    over = client.put(
        f"/api/v1/financing-facilities/{facility_id}/allocations",
        json={
            "snapshot_id": snap_id,
            "amount_kind": "outstanding",
            "allocations": [
                {"label": "A", "share": "0.70"},
                {"label": "B", "share": "0.40"},
            ],
        },
    )
    assert over.status_code == 422


def test_audit_attribution_and_rollback_on_audit_failure(enabled, monkeypatch):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    created = client.post("/api/v1/financing-facilities/", json=_facility_body(initial_snapshot=None))
    assert created.status_code == 201
    facility_id = created.json()["id"]
    events = [
        row
        for row in session.tables.get(FinancingAuditEvent, [])
        if row.facility_id == uuid.UUID(facility_id)
    ]
    assert len(events) == 1
    assert events[0].actor_id == USER_A
    assert events[0].action == "facility.created"

    def _boom(*args, **kwargs):
        raise RuntimeError("audit failed")

    monkeypatch.setattr(financing_service, "_audit", _boom)
    before = len(session.tables.get(FinancingFacility, []))
    with pytest.raises(RuntimeError):
        financing_service.create_facility(
            session,
            ORG_A,
            USER_A,
            {
                "counterparty_id": CP_A,
                "facility_reference": "FAC-FAIL",
                "instrument_type": "bond",
                "currency": "PKR",
                "status": "active",
            },
            None,
        )
    assert session.rolled_back is True
    assert len(session.tables.get(FinancingFacility, [])) == before


def test_flag_off_keeps_other_modules(enabled, monkeypatch):
    session = UopMemorySession()
    _profile(session, ORG_A, modules=("financing_register", "industrial_operations", "pcaf_financed"))
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "0")
    assert module_is_granted(session, ORG_A, get_module("pcaf_financed")) is True
    with pytest.raises(HTTPException) as denied:
        require_module_access(session, _ctx(ORG_A), "financing_register", action="view")
    assert denied.value.status_code == 403


def test_migration_0036_declares_idempotency():
    forward = (ROOT / "db/migrations/0036_financing_register_idempotency.sql").read_text(encoding="utf-8")
    assert "idempotency_key" in forward
    assert "financing_facility_org_idempotency_key" in forward
