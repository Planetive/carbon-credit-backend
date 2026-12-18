from datetime import date
from decimal import Decimal

import pytest

from fastapi_app.financing_register.models import FinancingFacility, FinancingPositionSnapshot
from fastapi_app.pgt.models import PgtAssessmentActivity, PgtRevision
from tests.test_pgt_taxonomy import ORG_A, ORG_B, COUNTERPARTY, USER_A, _add, _client, _draft, _ready
from tests.test_uop_drafts import UopMemorySession

PGT = "/api/v1/pgt-taxonomy"
INSTANCE = "registered-pgt-position"


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setenv("PGT_TAXONOMY_ENABLED", "1")
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "1")
    db = UopMemorySession()
    _ready(db)
    return db, _client(db, ORG_A)


def _snap(db, *, instance=INSTANCE, org=ORG_A, facility_id=None, **changes):
    if facility_id is None:
        facility = FinancingFacility(
            organization_id=org, counterparty_id=COUNTERPARTY, instance_key=instance, currency="PKR",
        )
        db.add(facility)
        facility_id = facility.id
    fields = {
        "reporting_year": 2025, "period_start": date(2025, 1, 1), "period_end": date(2025, 12, 31),
        "as_of_date": date(2025, 12, 30), "currency": "PKR", "is_effective": True,
        "outstanding_amount": Decimal("987654321012345678.91"), "committed_amount": Decimal("0.00"),
        "disbursed_amount": Decimal("1.11"), "taxonomy_assessment_amount": Decimal("2.22"),
    }
    db.add(row := FinancingPositionSnapshot(
        organization_id=org, facility_id=facility_id, **(fields | changes),
    ))
    return row


def _options(client, **changes):
    return client.get(f"{PGT}/financing-positions", params={
        "counterparty_id": str(COUNTERPARTY), "financing_instance_id": INSTANCE,
        "reporting_year": 2025, "period_start": "2025-01-01", "period_end": "2025-12-31",
        "currency": "PKR", "amount_basis": "outstanding_financing", **changes,
    })


def _bind(client, draft_id, snapshot_id, version):
    return client.patch(f"{PGT}/assessments/{draft_id}/financing-position", json={
        "expected_lock_version": version, "financing_snapshot_id": str(snapshot_id) if snapshot_id else None,
    })


def test_pgt_matching_options_are_explicit_and_amount_bases_preserve_zero(ready):
    db, client = ready
    earlier = _snap(db)
    later = _snap(db, facility_id=earlier.facility_id, as_of_date=date(2025, 12, 31))
    _snap(db, facility_id=earlier.facility_id, reporting_year=2026)
    _snap(db, facility_id=earlier.facility_id, is_effective=False)
    items = _options(client).json()["items"]
    assert [row["id"] for row in items] == [str(later.id), str(earlier.id)]
    assert items[0]["outstanding_amount"] == "987654321012345678.91"
    assert items[0]["committed_amount"] == "0.00"
    assert not _options(client, currency="USD").json()["items"]
    assert not _options(client, period_start="2025-02-01").json()["items"]
    assert not _options(client, amount_basis="facilitated_amount").json()["items"]
    result = _draft(client, financing_instance_id=INSTANCE, amount_basis="committed_financing")
    assert result.status_code == 201, result.text
    draft = result.json()
    assert draft["financing_context"]["status"] == "unbound"
    response = _bind(client, draft["id"], earlier.id, draft["lock_version"])
    assert response.status_code == 200, response.text
    assert response.json()["financing_context"] == {
        "snapshot_id": str(earlier.id), "facility_id": str(earlier.facility_id),
        "as_of_date": "2025-12-30", "amount_basis": "committed_financing",
        "amount": "0.00", "currency": "PKR", "status": "verified", "is_complete": True,
    }
    capped = _add(client, draft["id"], [{
        "entry_route": "listed_card", "activity_code": "M1", "line_role": "component",
        "allocation_amount": "0.01",
    }], lock=2)
    assert capped.status_code == 422 and not db.tables[PgtAssessmentActivity]


@pytest.mark.parametrize("changes", [
    {"reporting_year": 2026}, {"period_start": date(2025, 2, 1)},
    {"currency": "USD"}, {"instance": "another-facility"}, {"org": ORG_B},
])
def test_mismatched_selection_does_not_create_draft(ready, changes):
    db, client = ready
    registered = _snap(db)
    snapshot = _snap(db, **({"facility_id": registered.facility_id} | changes)) if not (
        "instance" in changes or "org" in changes
    ) else _snap(db, **({"instance": "different", "org": ORG_A} | changes))
    bad = _draft(client, financing_instance_id=INSTANCE, financing_snapshot_id=str(snapshot.id))
    assert bad.status_code == 422, bad.text
    assert not db.tables[PgtRevision]


def test_snapshot_supersession_and_replacement_keep_immutable_revision_and_actor(ready):
    db, client = ready
    old = _snap(db, outstanding_amount=None)
    new = _snap(db, facility_id=old.facility_id, outstanding_amount=Decimal("100.01"))
    result = _draft(client, financing_instance_id=INSTANCE, financing_snapshot_id=str(old.id))
    assert result.status_code == 201, result.text
    draft = result.json()
    assert draft["financing_context"]["status"] == "missing_amount"
    assert draft["financing_context"]["amount"] is None
    path = f"{PGT}/assessments/{draft['id']}"
    old.is_effective = False
    old.superseded_by_id = new.id
    assert client.get(path).json()["financing_context"]["status"] == "superseded"
    assert not client.get(path).json()["financing_context"]["is_complete"]
    assert _bind(_client(db, ORG_A, role="viewer"), draft["id"], new.id, 1).status_code == 403
    assert _bind(client, draft["id"], new.id, 0).status_code == 422
    replaced = _bind(client, draft["id"], new.id, 1)
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["financing_context"]["amount"] == "100.01"
    assert _bind(client, draft["id"], old.id, 2).status_code == 409
    revisions = client.get(path + "/revisions").json()
    assert revisions[0]["snapshot"]["financing_context"] == draft["financing_context"]
    assert revisions[0]["financing_position_needs_review"]
    assert revisions[1]["snapshot"]["financing_context"]["snapshot_id"] == str(new.id)
    audit = client.get(path + "/financing-position/history").json()
    assert [row["action"] for row in audit] == ["financing_position_selected", "financing_position_replaced"]
    assert all(row["actor_id"] == str(USER_A) for row in audit)


def test_unsupported_basis_allows_incomplete_draft_but_not_binding(ready):
    db, client = ready
    snapshot = _snap(db)
    denied = _draft(client, financing_instance_id=INSTANCE, amount_basis="other",
                    financing_snapshot_id=str(snapshot.id))
    assert denied.status_code == 422
    allowed = _draft(client, financing_instance_id=INSTANCE, amount_basis="other")
    assert allowed.status_code == 201
    assert allowed.json()["financing_context"]["status"] == "unsupported_basis"


def test_replacement_does_not_change_existing_allocation_and_rejects_smaller_cap(ready):
    db, client = ready
    active = _snap(db, outstanding_amount=Decimal("100.00"))
    smaller = _snap(db, facility_id=active.facility_id, outstanding_amount=Decimal("50.00"))
    result = _draft(client, financing_instance_id=INSTANCE, financing_snapshot_id=str(active.id))
    draft = result.json()
    line = {"entry_route": "listed_card", "activity_code": "M1", "line_role": "component"}
    assert _add(client, draft["id"], [
        {**line, "allocation_amount": "40.01"}, {**line, "allocation_amount": "20.00"},
    ]).status_code == 200
    assert _add(client, draft["id"], [{**line, "allocation_amount": "40.00"}], lock=2).status_code == 422
    assert _bind(client, draft["id"], smaller.id, 2).status_code == 422
    assert [row.allocation_amount for row in db.tables[PgtAssessmentActivity]] == [Decimal("40.01"), Decimal("20")]


def test_share_and_amount_on_different_lines_cannot_exceed_one_budget(ready):
    db, client = ready
    active = _snap(db, outstanding_amount=Decimal("100.00"))
    draft = _draft(client, financing_instance_id=INSTANCE, financing_snapshot_id=str(active.id)).json()
    line = {"entry_route": "listed_card", "activity_code": "M1", "line_role": "component"}
    response = _add(client, draft["id"], [
        {**line, "allocation_share": "0.60"}, {**line, "allocation_amount": "50.00"},
    ])
    assert response.status_code == 422, response.text
    assert not db.tables[PgtAssessmentActivity]
    response = _add(client, draft["id"], [
        {**line, "allocation_share": "0.60", "allocation_amount": "60.00"},
        {**line, "allocation_amount": "40.00"},
    ])
    assert response.status_code == 200, response.text


def test_saved_context_and_legacy_draft_remain_readable_when_register_is_disabled(ready, monkeypatch):
    db, client = ready
    snapshot = _snap(db)
    result = _draft(client, financing_instance_id=INSTANCE, financing_snapshot_id=str(snapshot.id))
    assert result.status_code == 201, result.text
    saved = result.json()
    legacy = _draft(client)
    assert legacy.status_code == 201, legacy.text
    monkeypatch.setenv("FINANCING_REGISTER_ENABLED", "0")
    assert _options(client).json()["items"] == []
    assert client.get(f"{PGT}/assessments/{saved['id']}").json()["financing_context"] == saved["financing_context"]
    assert client.get(f"{PGT}/assessments/{legacy.json()['id']}").json()["financing_context"]["status"] == "unbound"
