"""F.2E import identity. Synthetic workbooks only. Does not calculate emissions."""

from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi_app.ghg_models import EmissionActivity
from fastapi_app.platform.import_models import IndustrialImportRevision, IndustrialSourceValue
from fastapi_app.platform.production_models import IndustrialProductionRecord
from tests.test_phase_f2a_register import FACILITY_A, ORG_A, _ready
from tests.test_phase_f2d_register import (
    _body,
    _client,
    _production_mapping,
    _upload,
    _workbook,
)
from tests.test_uop_drafts import UopMemorySession


def _commit(client, content, name, mapping=None):
    uploaded = _upload(client, content, name)
    assert uploaded.status_code == 200, uploaded.text
    response = client.post(
        "/api/v1/operations/imports/commit",
        json=_body(uploaded.json()["file_id"], mapping or _production_mapping()),
    )
    assert response.status_code == 200, response.text
    return response


def _quantities(session):
    return sorted(Decimal(str(row.quantity)) for row in session.tables[IndustrialProductionRecord])


def test_reordered_and_inserted_rows_do_not_replace_the_wrong_record():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    original = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [
            ["P-1", "Synthetic one", "2026-01-01", 40, "t"],
            ["P-2", "Synthetic two", "2026-01-01", 10, "t"],
        ],
    )
    first = _commit(client, original, "original.xlsx")
    assert first.json()["created_count"] == 2
    first_ids = {row.id for row in session.tables[IndustrialProductionRecord]}

    reordered = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [
            ["P-9", "Synthetic nine", "2026-01-01", 40, "t"],
            ["P-2", "Synthetic two", "2026-01-01", 10, "t"],
            ["P-1", "Synthetic one", "2026-01-01", 55, "t"],
        ],
    )
    preview = client.post(
        "/api/v1/operations/imports/preview",
        json=_body(_upload(client, reordered, "reordered.xlsx").json()["file_id"], _production_mapping()),
    )
    assert preview.json()["accepted_writes"] == 0
    second = _commit(client, reordered, "reordered-commit.xlsx")
    assert second.json()["created_count"] == 1
    records = session.tables[IndustrialProductionRecord]
    assert first_ids <= {row.id for row in records}
    kept = next(row for row in records if row.id in first_ids and Decimal(str(row.quantity)) == Decimal("40"))
    assert kept.source_reference == "Operations!2"
    other = next(row for row in records if row.id in first_ids and row.id != kept.id)
    assert Decimal(str(other.quantity)) == Decimal("10")
    pending = client.get("/api/v1/operations/imports/revisions?status_filter=pending")
    match = next(row for row in pending.json() if row["effect"] == "replace" and row["proposed_quantity"] == "55")
    assert match["previous_quantity"] == "40"
    accepted = client.post(
        f"/api/v1/operations/imports/revisions/{match['id']}/accept",
        json={"reason": "Reviewed the moved row"},
    )
    assert accepted.status_code == 200, accepted.text
    assert Decimal(str(kept.quantity)) == Decimal("55")
    assert Decimal(str(other.quantity)) == Decimal("10")
    assert session.tables[EmissionActivity] == []


def test_duplicate_batches_renamed_mapping_and_same_quantity_stay_separate():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    batches = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [
            ["P-1", "Synthetic one", "2026-01-01", 40, "t"],
            ["P-1", "Synthetic one", "2026-01-01", 70, "t"],
        ],
    )
    _commit(client, batches, "batches.xlsx")
    assert _quantities(session) == [Decimal("40"), Decimal("70")]
    swapped = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [
            ["P-1", "Synthetic one", "2026-01-01", 70, "t"],
            ["P-1", "Synthetic one", "2026-01-01", 40, "t"],
        ],
    )
    again = _commit(client, swapped, "swapped.xlsx")
    assert again.json()["created_count"] == 0
    assert _quantities(session) == [Decimal("40"), Decimal("70")]
    assert not any(row.effect == "replace" and row.status == "pending" for row in session.tables[IndustrialImportRevision])

    renamed = dict(_production_mapping())
    renamed["name"] = "renamed-production"
    uploaded = _upload(client, batches, "renamed.xlsx")
    preview = client.post("/api/v1/operations/imports/preview", json=_body(uploaded.json()["file_id"], renamed))
    assert preview.json()["accepted_writes"] == 0
    assert any(item["kind"] == "ambiguous_identity" for item in preview.json()["issues"])
    renamed_commit = client.post("/api/v1/operations/imports/commit", json=_body(uploaded.json()["file_id"], renamed))
    assert renamed_commit.status_code == 200, renamed_commit.text
    assert renamed_commit.json()["created_count"] == 0
    assert len(session.tables[IndustrialProductionRecord]) == 2

    other = _workbook(
        ["Code", "Name", "Period", "Quantity", "Unit"],
        [["P-8", "Synthetic eight", "2026-01-01", 40, "t"]],
    )
    _commit(client, other, "other.xlsx")
    assert len(session.tables[IndustrialProductionRecord]) == 3
    assert _quantities(session).count(Decimal("40")) == 2
    moved = dict(_production_mapping())
    moved["columns"] = {**moved["columns"], "quantity": "F", "unit": "G"}
    shifted = _workbook(
        ["Code", "Name", "Period", "Note", "Quantity", "Unit"],
        [["P-8", "Synthetic eight", "2026-01-01", "note", 40, "t"]],
    )
    shifted_commit = _commit(client, shifted, "shifted.xlsx", moved)
    assert shifted_commit.json()["created_count"] == 0
    assert len(session.tables[IndustrialProductionRecord]) == 3
    assert session.tables[EmissionActivity] == []


def test_unlinked_review_and_dangling_record_do_not_change_accepted_quantities():
    session = UopMemorySession()
    _ready(session, ORG_A, FACILITY_A)
    client = _client(session, ORG_A)
    _commit(
        client,
        _workbook(
            ["Code", "Name", "Period", "Quantity", "Unit"],
            [
                ["P-1", "Synthetic one", "2026-01-01", 40, "t"],
                ["P-1", "Synthetic one", "2026-01-01", 70, "t"],
            ],
        ),
        "batches.xlsx",
    )
    changed = _commit(
        client,
        _workbook(
            ["Code", "Name", "Period", "Quantity", "Unit"],
            [
                ["P-1", "Synthetic one", "2026-01-01", 70, "t"],
                ["P-1", "Synthetic one", "2026-01-01", 41, "t"],
            ],
        ),
        "changed-batch.xlsx",
    )
    assert changed.json()["created_count"] == 0
    pending = client.get("/api/v1/operations/imports/revisions?status_filter=pending")
    held = next(row for row in pending.json() if row["effect"] == "unlinked")
    accepted = client.post(
        f"/api/v1/operations/imports/revisions/{held['id']}/accept",
        json={"reason": "Reviewed as a separate batch"},
    )
    assert accepted.status_code == 200, accepted.text
    assert Decimal("40") in _quantities(session)
    assert Decimal("70") in _quantities(session)

    _commit(
        client,
        _workbook(
            ["Code", "Name", "Period", "Quantity", "Unit"],
            [["P-3", "Synthetic three", "2026-01-01", 40, "t"]],
        ),
        "unique.xlsx",
    )
    source = next(
        row for row in session.tables[IndustrialSourceValue]
        if row.field_key == "quantity" and row.parsed_quantity is not None and row.row_key.startswith("p-3|")
    )
    source.record_id = uuid.uuid4()
    session.commit()
    revised = _commit(
        client,
        _workbook(
            ["Code", "Name", "Period", "Quantity", "Unit"],
            [["P-3", "Synthetic three", "2026-01-01", 55, "t"]],
        ),
        "dangling.xlsx",
    )
    assert revised.json()["created_count"] == 0
    dangling = client.get("/api/v1/operations/imports/revisions?status_filter=pending")
    replace = next(row for row in dangling.json() if row["effect"] == "replace")
    refused = client.post(
        f"/api/v1/operations/imports/revisions/{replace['id']}/accept",
        json={"reason": "Cannot attach this source"},
    )
    assert refused.status_code == 409
    assert Decimal("40") in _quantities(session)
    assert session.tables[EmissionActivity] == []
