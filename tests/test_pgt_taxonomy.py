"""PGT.2B evidence collection. In-memory API tests. The migration is not applied here."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fastapi_app.auth_org import OrgContext
from fastapi_app.db import get_db
from fastapi_app.ghg_models import FinancedEmission
from fastapi_app.pgt.catalogue import load_package, requirements_for_activity
from fastapi_app.pgt.models import PgtRevision
from fastapi_app.pgt.router import router as pgt_router
from fastapi_app.pgt.service import evidence_is_current, reject_history_write
from fastapi_app.platform.access.authorization import module_is_granted, require_module_access
from fastapi_app.platform.modules.registry import get_module
from fastapi_app.platform.tenancy.models import OrganizationModuleGrant, OrganizationProfile
from fastapi_app.portfolio_models import Counterparty
from fastapi_app.routers.deps import require_org_context
from tests.test_phase_a_tenant_isolation import OTHER_USER, USER_A, _user
from tests.test_uop_drafts import UopMemorySession

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
COUNTERPARTY = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER_COUNTERPARTY = uuid.UUID("22222222-2222-2222-2222-222222222222")
INSTANCE = "fin-pgt-2025-001"
VERSION = "pgt-methodology-2025.2a"
SHARED = "pgt2025:generic-dnsh:climate-change-adaptation:001"
ROOT = Path(__file__).resolve().parents[1]


def _ctx(org_id, role="admin", user_id=USER_A):
    return OrgContext(user=_user(user_id), organization_id=org_id, role=role)


def _client(session, org_id, user_id=USER_A, role="admin"):
    app = FastAPI()
    app.include_router(pgt_router, prefix="/api/v1")

    def _override(org_id=org_id, user_id=user_id, role=role):
        return _ctx(org_id, role=role, user_id=user_id)

    app.dependency_overrides[require_org_context] = _override
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _profile(session, org_id, access_mode="enforced", grant=True):
    session.add(
        OrganizationProfile(
            organization_id=org_id,
            customer_type="financial_institution",
            access_mode=access_mode,
            countries=["PK"],
            configuration={},
        )
    )
    if grant:
        session.add(
            OrganizationModuleGrant(
                organization_id=org_id,
                module_code="pgt_taxonomy",
                enabled=True,
                review_note="synthetic",
            )
        )


def _counterparty(session, org_id, counterparty_id=COUNTERPARTY):
    session.add(
        Counterparty(
            id=counterparty_id,
            user_id=USER_A,
            name="Synthetic borrower",
            sector="Manufacturing",
            geography="PK",
            counterparty_type="corporate",
            organization_id=org_id,
        )
    )


def _emission(session, org_id, counterparty_id, instance_id, formula_id="listed_equity"):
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


def _ready(session, org_id=ORG_A):
    _profile(session, org_id)
    _counterparty(session, org_id)
    _emission(session, org_id, COUNTERPARTY, INSTANCE)


def _draft(client, **overrides):
    body = {
        "counterparty_id": str(COUNTERPARTY),
        "financing_instance_id": INSTANCE,
        "reporting_year": 2025,
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
        "methodology_version": VERSION,
        "currency": "PKR",
        "amount_basis": "outstanding_financing",
    }
    body.update(overrides)
    return client.post("/api/v1/pgt-taxonomy/assessments", json=body)


def _add(client, assessment_id, activities, lock=1):
    return client.post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities",
        json={"expected_lock_version": lock, "activities": activities},
    )


def _keys(value, found):
    if isinstance(value, dict):
        found.update(value)
        for item in value.values():
            _keys(item, found)
    elif isinstance(value, list):
        for item in value:
            _keys(item, found)


def _walk(nodes, found):
    for node in nodes:
        found.append(node)
        _walk(node.get("children") or [], found)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")


def test_package_counts_and_refs():
    package = load_package()
    assert package["methodology_version"] == VERSION
    assert package["module_code"] == "pgt_taxonomy"
    assert package["executable"] is False
    assert package["classification_enabled"] is False
    assert package["counts"]["activities"] == 146
    assert package["counts"]["practices"] == 104
    assert package["counts"]["screening"] == 1461
    assert package["counts"]["generic_dnsh"] == 13
    assert package["counts"]["mss"] == 20
    chemicals = next(row for row in package["activities"] if row["code"] == "M1")
    assert chemicals["description"]
    assert chemicals["sdg_goals"] == [9, 12]
    assert chemicals["sdg_source_id"] == "PGT-SRC-09"
    mss = [row for row in package["requirements"] if row["layer"] == "mss" and row["counts_as_question"]]
    assert len(mss) == 20
    assert all(row["text"] for row in mss)
    tourism = requirements_for_activity("TO2", "listed_card")
    assert any(row["id"] == "pgt2025:tourism:sector:criterion:tourism_green_investment:001" for row in tourism)
    assert any(row["blocked"] and row["discrepancy_ids"] for row in requirements_for_activity("M1", "listed_card"))
    ids = [row["id"] for row in package["requirements"]]
    assert len(ids) == len(set(ids))
    catalogue_source = (ROOT / "fastapi_app/pgt/catalogue.py").read_text(encoding="utf-8")
    assert "pgt-2025-activities.json" not in catalogue_source
    assert "docs/pgt/" not in catalogue_source


def test_migration_declares_tenant_constraints_and_immutable_history():
    forward = (ROOT / "db/migrations/0034_pgt_taxonomy.sql").read_text(encoding="utf-8")
    rollback = (ROOT / "db/migrations/0034_pgt_taxonomy_rollback.sql").read_text(encoding="utf-8")
    assert forward.count("FORCE ROW LEVEL SECURITY") == 10
    assert "pgt_response_activity_requirement_key" in forward
    assert "pgt_mss_response_file_requirement_key" in forward
    assert "pgt_assessment_counterparty_same_org_fkey" in forward
    assert "pgt_counterparties_id_org_key" in forward
    assert "GRANT SELECT, INSERT ON TABLE public.pgt_revision TO rethink_app" in forward
    assert "GRANT SELECT, INSERT ON TABLE public.pgt_audit_event TO rethink_app" in forward
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pgt_revision" not in forward
    assert "BEFORE UPDATE OR DELETE ON public.pgt_revision" in forward
    assert "BEFORE UPDATE OR DELETE ON public.pgt_audit_event" in forward
    assert "membership_can_approve" in forward
    assert "document_state = 'metadata_only'" in forward
    assert "FOR UPDATE" in forward
    assert "contribution_class" not in forward
    assert "taxonomy_alignment" not in forward
    assert "refusing to drop them" in rollback
    assert "DROP INDEX IF EXISTS public.pgt_counterparties_id_org_key" in rollback
    with pytest.raises(HTTPException) as changed:
        reject_history_write("update")
    assert changed.value.status_code == 409
    with pytest.raises(HTTPException):
        reject_history_write("delete")


def test_legacy_and_other_modules_keep_their_access(enabled):
    session = UopMemorySession()
    _profile(session, ORG_A, access_mode="legacy", grant=True)
    assert module_is_granted(session, ORG_A, get_module("corporate_stationary")) is True
    assert module_is_granted(session, ORG_A, get_module("industrial_operations")) is False
    assert get_module("industrial_operations").status == "deferred"
    assert module_is_granted(session, ORG_A, get_module("pgt_taxonomy")) is False
    assert get_module("pgt_taxonomy").status == "planned"
    assert get_module("pgt_taxonomy").reporting_eligible is False
    assert "can_approve" in get_module("pgt_taxonomy").permissions
    allowed = require_module_access(session, _ctx(ORG_A), "corporate_stationary")
    assert allowed.code == "corporate_stationary"
    with pytest.raises(HTTPException) as industrial_denied:
        require_module_access(session, _ctx(ORG_A), "industrial_operations")
    assert industrial_denied.value.status_code == 403
    with pytest.raises(HTTPException) as denied:
        require_module_access(session, _ctx(ORG_A), "pgt_taxonomy")
    assert denied.value.status_code == 403


def test_explicit_entitlement_and_cross_organisation_denial(enabled, monkeypatch):
    session = UopMemorySession()
    _ready(session, ORG_A)
    _profile(session, ORG_B, grant=False)
    open_client = _client(session, ORG_A)
    created = _draft(open_client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]

    missing_grant = _client(session, ORG_B)
    assert missing_grant.get("/api/v1/pgt-taxonomy/catalogue").status_code == 403
    assert missing_grant.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}").status_code == 403

    _profile_grant = OrganizationModuleGrant(
        organization_id=ORG_B,
        module_code="pgt_taxonomy",
        enabled=True,
        review_note="synthetic",
    )
    session.add(_profile_grant)
    other = _client(session, ORG_B)
    assert other.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}").status_code == 404

    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "0")
    assert open_client.get("/api/v1/pgt-taxonomy/catalogue").status_code == 403


def test_financing_instance_must_belong_to_the_counterparty(enabled):
    session = UopMemorySession()
    _profile(session, ORG_A)
    _counterparty(session, ORG_A)
    _counterparty(session, ORG_A, OTHER_COUNTERPARTY)
    _emission(session, ORG_A, OTHER_COUNTERPARTY, "someone-elses-loan")
    _emission(session, ORG_A, COUNTERPARTY, INSTANCE, formula_id="aggregate")
    client = _client(session, ORG_A)
    rejected = _draft(client)
    assert rejected.status_code == 422
    arbitrary = _draft(client, financing_instance_id="not-a-recorded-instance")
    assert arbitrary.status_code == 422
    _emission(session, ORG_A, COUNTERPARTY, INSTANCE, formula_id="listed_equity")
    accepted = _draft(client)
    assert accepted.status_code == 201, accepted.text
    again = _draft(client)
    assert again.status_code == 409


def test_multiple_activities_keep_shared_requirements_separate(enabled):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    created = _draft(client)
    assessment_id = created.json()["id"]
    added = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M1",
                "entry_route": "listed_card",
                "line_role": "component",
                "allocation_share": "0.25",
                "allocation_amount": "0",
                "objectives": ["climate_change_mitigation"],
            },
            {
                "activity_code": "M2",
                "entry_route": "listed_card",
                "line_role": "component",
                "allocation_share": "0.25",
                "objectives": ["climate_change_mitigation", "pollution_prevention_and_control"],
            },
        ],
    )
    assert added.status_code == 200, added.text
    body = added.json()
    assert len(body["activities"]) == 2
    assert body["activities"][0]["allocation_amount"] == "0"
    assert "contribution_class" not in body
    first, second = body["activities"]
    for activity_id, text in ((first["id"], "first plant"), (second["id"], "second plant")):
        current_lock = client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}").json()["lock_version"]
        saved = client.put(
            f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities/{activity_id}/responses",
            json={
                "expected_lock_version": current_lock,
                "requirement_id": SHARED,
                "answer_type": "text",
                "state": "insufficient_information",
                "text_value": text,
            },
        )
        assert saved.status_code == 200, saved.text
    body = client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}").json()
    reads = []
    for activity in body["activities"]:
        rows = client.get(
            f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities/{activity['id']}/responses"
        ).json()
        assert len(rows) == 1
        assert rows[0]["requirement_id"] == SHARED
        reads.append(rows[0]["text_value"])
    assert reads == ["first plant", "second plant"]
    unknown = client.post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities",
        json={
            "expected_lock_version": body["lock_version"],
            "activities": [
                {
                    "activity_code": "NOT-A-CARD",
                    "entry_route": "listed_card",
                    "line_role": "component",
                    "allocation_share": "0.1",
                    "objectives": ["climate_change_adaptation"],
                }
            ],
        },
    )
    assert unknown.status_code == 422
    transversal = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "NOT-A-CARD",
                "entry_route": "transversal_adaptation",
                "line_role": "component",
                "allocation_share": "0.1",
                "objectives": ["climate_change_adaptation"],
            }
        ],
        lock=body["lock_version"],
    )
    assert transversal.status_code == 200, transversal.text
    transversal_id = next(
        row["id"] for row in transversal.json()["activities"] if row["entry_route"] == "transversal_adaptation"
    )
    tree = client.get(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities/{transversal_id}/requirements"
    )
    assert tree.status_code == 200
    nodes = []
    _walk(tree.json()["requirements"], nodes)
    assert any(node["id"] == "pgt2025:adaptation:transversal:criterion:gate" for node in nodes)


def test_mss_evidence_is_isolated_and_undated_evidence_is_not_current(enabled):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    assessment = _draft(client).json()
    activity = _add(
        client,
        assessment["id"],
        [
            {
                "activity_code": "M2",
                "entry_route": "listed_card",
                "line_role": "whole_facility",
                "objectives": ["climate_change_mitigation"],
            }
        ],
    ).json()["activities"][0]
    mss = client.post(
        "/api/v1/pgt-taxonomy/mss-files",
        json={"counterparty_id": str(COUNTERPARTY), "methodology_version": VERSION},
    )
    assert mss.status_code == 201, mss.text
    package = load_package()
    mss_requirement = next(row["id"] for row in package["requirements"] if row["layer"] == "mss")
    written = client.put(
        f"/api/v1/pgt-taxonomy/mss-files/{mss.json()['id']}/responses",
        json={
            "requirement_id": mss_requirement,
            "answer_type": "boolean",
            "state": "pending_evidence",
            "boolean_value": False,
        },
    )
    assert written.status_code == 200, written.text
    undated = client.post(
        "/api/v1/pgt-taxonomy/evidence",
        json={
            "counterparty_id": str(COUNTERPARTY),
            "mss_file_id": mss.json()["id"],
            "requirement_id": mss_requirement,
            "storage_ref": f"org/{ORG_A}/pgt/mss/note.txt",
            "valid_from": "2025-01-01T00:00:00Z",
        },
    )
    assert undated.status_code == 201, undated.text
    assert undated.json()["current"] is False
    assert undated.json()["document_state"] == "metadata_only"
    assert undated.json()["uploaded"] is False
    assert undated.json()["verified"] is False
    current = client.post(
        "/api/v1/pgt-taxonomy/evidence",
        json={
            "counterparty_id": str(COUNTERPARTY),
            "mss_file_id": mss.json()["id"],
            "requirement_id": mss_requirement,
            "storage_ref": f"org/{ORG_A}/pgt/mss/current.txt",
            "valid_from": "2025-01-01T00:00:00Z",
            "valid_until": "2027-01-01T00:00:00Z",
        },
    )
    assert current.status_code == 201, current.text
    assert current.json()["current"] is True
    activity_evidence = client.post(
        "/api/v1/pgt-taxonomy/evidence",
        json={
            "counterparty_id": str(COUNTERPARTY),
            "assessment_activity_id": activity["id"],
            "requirement_id": SHARED,
            "storage_ref": f"org/{ORG_A}/pgt/activity/meter.txt",
            "valid_from": "2025-06-01T00:00:00Z",
            "valid_until": "2027-01-01T00:00:00Z",
            "expected_lock_version": client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment['id']}").json()["lock_version"],
        },
    )
    assert activity_evidence.status_code == 201, activity_evidence.text
    public = client.post(
        "/api/v1/pgt-taxonomy/evidence",
        json={
            "counterparty_id": str(COUNTERPARTY),
            "mss_file_id": mss.json()["id"],
            "requirement_id": mss_requirement,
            "storage_ref": "https://example.invalid/secret.pdf",
            "valid_from": "2025-01-01T00:00:00Z",
            "valid_until": "2027-01-01T00:00:00Z",
        },
    )
    assert public.status_code == 422
    claimed = client.post(
        "/api/v1/pgt-taxonomy/evidence",
        json={
            "counterparty_id": str(COUNTERPARTY),
            "mss_file_id": mss.json()["id"],
            "requirement_id": mss_requirement,
            "storage_ref": f"org/{ORG_A}/pgt/mss/claimed.txt",
            "valid_from": "2025-01-01T00:00:00Z",
            "valid_until": "2027-01-01T00:00:00Z",
            "verified": True,
        },
    )
    assert claimed.status_code == 422
    mss_rows = client.get("/api/v1/pgt-taxonomy/evidence", params={"mss_file_id": mss.json()["id"]}).json()
    activity_rows = client.get(
        "/api/v1/pgt-taxonomy/evidence", params={"assessment_activity_id": activity["id"]}
    ).json()
    assert {row["requirement_id"] for row in mss_rows} == {mss_requirement}
    assert [row["requirement_id"] for row in activity_rows] == [SHARED]
    other = UopMemorySession()
    assert client.__class__ is TestClient
    foreign = _client(session, ORG_B)
    _profile(session, ORG_B)
    assert foreign.get("/api/v1/pgt-taxonomy/evidence", params={"mss_file_id": mss.json()["id"]}).json() == []
    del other


def test_allocation_overlap_and_concurrent_updates(enabled):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    assessment_id = _draft(client).json()["id"]
    first = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M1",
                "entry_route": "listed_card",
                "line_role": "component",
                "allocation_share": "0.60",
                "objectives": ["climate_change_mitigation"],
            }
        ],
    )
    assert first.status_code == 200, first.text
    stale = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M9",
                "entry_route": "listed_card",
                "line_role": "component",
                "allocation_share": "0.10",
                "objectives": ["climate_change_mitigation"],
            }
        ],
        lock=1,
    )
    assert stale.status_code == 409
    overlap = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M9",
                "entry_route": "listed_card",
                "line_role": "component",
                "allocation_share": "0.50",
                "objectives": ["climate_change_mitigation"],
            }
        ],
        lock=2,
    )
    assert overlap.status_code == 409
    missing_share = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M9",
                "entry_route": "listed_card",
                "line_role": "component",
                "objectives": ["climate_change_mitigation"],
            }
        ],
        lock=2,
    )
    assert missing_share.status_code == 200, missing_share.text
    assert missing_share.json()["activities"][1]["allocation_share"] is None
    whole = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M4",
                "entry_route": "listed_card",
                "line_role": "whole_facility",
                "objectives": ["climate_change_mitigation"],
            }
        ],
        lock=missing_share.json()["lock_version"],
    )
    assert whole.status_code == 409


def test_invalid_inputs_blocked_criteria_and_no_classification(enabled):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    invalid = _draft(client, methodology_version="pgt-methodology-1999")
    assert invalid.status_code == 422
    classified = client.post(
        "/api/v1/pgt-taxonomy/assessments",
        json={
            "counterparty_id": str(COUNTERPARTY),
            "financing_instance_id": INSTANCE,
            "reporting_year": 2025,
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
            "methodology_version": VERSION,
            "currency": "PKR",
            "amount_basis": "outstanding_financing",
            "alignment": True,
        },
    )
    assert classified.status_code == 422
    created = _draft(client)
    assert created.status_code == 201, created.text
    assessment_id = created.json()["id"]
    added = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M1",
                "entry_route": "listed_card",
                "line_role": "whole_facility",
                "objectives": ["climate_change_mitigation"],
            }
        ],
    )
    assert added.status_code == 200, added.text
    activity_id = added.json()["activities"][0]["id"]
    tree = client.get(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities/{activity_id}/requirements"
    ).json()
    nodes = []
    _walk(tree["requirements"], nodes)
    blocked = next(node for node in nodes if node["blocked"] and node["counts_as_question"])
    refused = client.put(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities/{activity_id}/responses",
        json={
            "expected_lock_version": added.json()["lock_version"],
            "requirement_id": blocked["id"],
            "answer_type": "numeric",
            "state": "compliant",
            "numeric_value": "1",
            "unit": "t",
        },
    )
    assert refused.status_code == 422
    held = client.put(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/activities/{activity_id}/responses",
        json={
            "expected_lock_version": added.json()["lock_version"],
            "requirement_id": blocked["id"],
            "answer_type": "numeric",
            "state": "requires_expert_review",
            "numeric_value": "12.5",
            "unit": "t",
        },
    )
    assert held.status_code == 200, held.text
    assert held.json()["numeric_value"] == "12.5"
    assert held.json()["state"] == "requires_expert_review"
    keys = set()
    _keys(held.json(), keys)
    assert "alignment" not in keys
    assert "contribution_class" not in keys
    progress = client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/progress").json()
    progress_keys = set()
    _keys(progress, progress_keys)
    assert "alignment" not in progress_keys
    assert "contribution_class" not in progress_keys
    assert "percentage" not in progress_keys
    activity_progress = progress["activities"][0]
    assert activity_progress["answered"] == 1
    assert activity_progress["unanswered"] > 0
    assert activity_progress["in_review"] == 1
    assert activity_progress["blocked_requirements"] >= 1
    search = client.get("/api/v1/pgt-taxonomy/activities", params={"code": "M1", "sector": "Manufacturing"})
    assert search.status_code == 200
    assert search.json()["activities"][0]["code"] == "M1"
    assert client.put(f"/api/v1/pgt-taxonomy/revisions/{uuid.uuid4()}").status_code == 409
    assert client.delete(f"/api/v1/pgt-taxonomy/audit-events/{uuid.uuid4()}").status_code == 409
    revision = session.query(PgtRevision).filter(PgtRevision.assessment_id == uuid.UUID(assessment_id)).first()
    assert revision is not None
    assert "alignment" not in revision.snapshot
    current_lock = client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}").json()["lock_version"]
    editor = _client(session, ORG_A, user_id=OTHER_USER, role="editor")
    denied = editor.post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/revisions/{revision.id}/approvals",
        json={"expected_lock_version": current_lock, "decision": "recorded"},
    )
    assert denied.status_code == 403
    own = client.post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/revisions/{revision.id}/approvals",
        json={"expected_lock_version": current_lock, "decision": "recorded"},
    )
    assert own.status_code == 403
    other = _client(session, ORG_A, user_id=OTHER_USER)
    recorded = other.post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/revisions/{revision.id}/approvals",
        json={"expected_lock_version": current_lock, "decision": "recorded"},
    )
    assert recorded.status_code == 201, recorded.text
    assert recorded.json()["decision"] == "recorded"
    assert "alignment" not in recorded.json()
    current_lock = client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}").json()["lock_version"]
    duplicate = other.post(
        f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/revisions/{revision.id}/approvals",
        json={"expected_lock_version": current_lock, "decision": "returned"},
    )
    assert duplicate.status_code == 409


def test_register_filters_and_safeguard_snapshots_stay_immutable(enabled):
    session = UopMemorySession()
    _ready(session)
    client = _client(session, ORG_A)
    created = _draft(client)
    assessment_id = created.json()["id"]
    added = _add(
        client,
        assessment_id,
        [
            {
                "activity_code": "M1",
                "entry_route": "listed_card",
                "line_role": "whole_facility",
                "objectives": ["climate_change_mitigation"],
            }
        ],
    )
    assert added.status_code == 200, added.text
    mss = client.post(
        "/api/v1/pgt-taxonomy/mss-files",
        json={"counterparty_id": str(COUNTERPARTY), "methodology_version": VERSION},
    )
    assert mss.status_code == 201, mss.text
    package = load_package()
    mss_requirement = next(row["id"] for row in package["requirements"] if row["layer"] == "mss")
    written = client.put(
        f"/api/v1/pgt-taxonomy/mss-files/{mss.json()['id']}/responses",
        json={
            "requirement_id": mss_requirement,
            "answer_type": "text",
            "state": "insufficient_information",
            "text_value": "original safeguard",
        },
    )
    assert written.status_code == 200, written.text
    history = client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/revisions")
    assert history.status_code == 200, history.text
    frozen = next(row for row in history.json() if row["snapshot"]["mss"]["responses"])
    assert frozen["snapshot"]["mss"]["responses"][0]["text_value"] == "original safeguard"
    assert "evidence" in frozen["snapshot"]
    changed = client.put(
        f"/api/v1/pgt-taxonomy/mss-files/{mss.json()['id']}/responses",
        json={
            "requirement_id": mss_requirement,
            "answer_type": "text",
            "state": "pending_evidence",
            "text_value": "later safeguard",
        },
    )
    assert changed.status_code == 200, changed.text
    again = client.get(f"/api/v1/pgt-taxonomy/assessments/{assessment_id}/revisions").json()
    stored = next(row for row in again if row["id"] == frozen["id"])
    assert stored["snapshot"]["mss"]["responses"][0]["text_value"] == "original safeguard"
    latest = again[-1]["snapshot"]["mss"]["responses"][0]["text_value"]
    assert latest == "later safeguard"
    register = client.get(
        "/api/v1/pgt-taxonomy/assessments",
        params={"sector": "Manufacturing", "reporting_year": 2025, "status": "draft", "limit": 1, "offset": 0},
    )
    assert register.status_code == 200, register.text
    body = register.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == assessment_id
    assert body["items"][0]["sectors"] == ["Manufacturing"]
    assert "alignment" not in body["items"][0]
    empty = client.get("/api/v1/pgt-taxonomy/assessments", params={"sector": "Tourism"})
    assert empty.json()["total"] == 0
    other_year = client.get("/api/v1/pgt-taxonomy/assessments", params={"reporting_year": 1999})
    assert other_year.json()["total"] == 0


def test_undated_evidence_helper_does_not_treat_null_as_current():
    row = type("Evidence", (), {})()
    row.valid_from = datetime(2020, 1, 1, tzinfo=timezone.utc)
    row.valid_until = None
    assert evidence_is_current(row, datetime(2026, 12, 15, tzinfo=timezone.utc)) is False
