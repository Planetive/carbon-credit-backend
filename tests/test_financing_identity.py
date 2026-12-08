"""Financing identity is not decided by counterparty and formula alone."""

from fastapi_app.routers.financed_emissions import classify_financing_identity
from fastapi_app.science.boundaries import boundary_conflict, boundary_review


def test_counterparty_and_formula_do_not_mark_a_duplicate():
    unidentified = classify_financing_identity(
        {"financed_emissions_tco2e": 10, "overlap_review": ["old hold"]},
        None,
    )
    assert unidentified["financing_identity"] == "unresolved"
    assert "overlap_review" not in unidentified
    assert "overlap_disposition" not in unidentified


def test_instance_id_resolves_a_pending_hold():
    resolved = classify_financing_identity(
        {"overlap_review": ["held"], "overlap_disposition": "excluded_pending_review"},
        "loan-b",
    )
    assert resolved["financing_identity"] == "resolved"
    assert "overlap_review" not in resolved
    assert "overlap_disposition" not in resolved


def test_two_source_identities_are_separate_activities():
    records = [
        {"activity": "mobile_combustion", "source_identity": "truck-1", "quantity": "10"},
        {"activity": "mobile_combustion", "source_identity": "truck-2", "quantity": "10"},
    ]
    assert boundary_conflict(records) is None
    assert boundary_review(records) == []


def test_repeated_source_is_held_and_names_the_resolution():
    notes = boundary_review(
        [
            {"activity": "refrigerant_leakage", "source_identity": "chiller-1"},
            {"activity": "refrigerant_leakage", "source_identity": "chiller-1"},
        ]
    )
    assert len(notes) == 1
    assert "held out of the official total" in notes[0]
    assert "distinct source identity" in notes[0]
    assert "was not deleted" in notes[0]
