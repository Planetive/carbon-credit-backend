"""PGT.5C evaluation output quality fixes (outstanding DNSH/MSS, evidence, failures)."""

from __future__ import annotations

from fastapi_app.pgt.evaluation import ActivityAssessmentEngine, ClassificationEngine
from fastapi_app.pgt.evaluation.packages import (
    PACKAGE_VERSION,
    clear_package_caches,
    load_package_manifest,
    load_shared_framework,
    runtime_package_dir,
    shared_question_requirement_ids,
)


def test_runtime_package_loads_from_immutable_directory():
    clear_package_caches()
    manifest = load_package_manifest()
    assert manifest["package_version"] == PACKAGE_VERSION
    assert manifest["immutable"] is True
    assert manifest["classification_enabled_default"] is False
    assert (runtime_package_dir() / "PACKAGE_MANIFEST.json").is_file()
    assert "docs" not in str(runtime_package_dir()).replace("\\", "/").split("runtime_packages")[0]


def test_runtime_package_hashes_ignore_crlf_checkout():
    """Linux production checkouts store LF; Windows Git may check out CRLF."""
    import hashlib

    from fastapi_app.pgt.evaluation.packages import _canonical_package_bytes, _sha256

    clear_package_caches()
    manifest = load_package_manifest()
    for name, expected in manifest["files"].items():
        path = runtime_package_dir() / name
        canonical = _canonical_package_bytes(path)
        assert b"\r\n" not in canonical
        assert hashlib.sha256(canonical).hexdigest() == expected
        assert _sha256(path) == expected
        crlf = canonical.replace(b"\n", b"\r\n")
        assert hashlib.sha256(crlf.replace(b"\r\n", b"\n")).hexdigest() == expected


def test_missing_evidence_outstanding_includes_generic_dnsh_and_mss():
    assessor = ActivityAssessmentEngine()
    result = assessor.assess_activity(
        "E1",
        requirement_inputs={},
        eligibility_context={
            "activity_description_confirmed": True,
            "technology_matches_card": True,
            "financed_purpose_in_scope": True,
            "applicable_scope_confirmed": True,
        },
    )
    shared = shared_question_requirement_ids()
    outstanding = set(result.outstanding_requirements)
    assert shared["generic_dnsh"]
    assert shared["mss"]
    assert any(rid in outstanding for rid in shared["generic_dnsh"])
    assert any(rid in outstanding for rid in shared["mss"])
    # Shared framework IDs themselves appear when unanswered.
    for rid in shared["generic_dnsh"][:3]:
        assert rid in outstanding
    for rid in shared["mss"][:3]:
        assert rid in outstanding


def test_evidence_limitations_non_empty_for_missing_evidence():
    assessor = ActivityAssessmentEngine()
    result = assessor.assess_activity(
        "E1",
        requirement_inputs={
            "pgt2025:mitigation:e1:criterion:green:001": {"state": "pending_evidence"},
        },
        eligibility_context={
            "activity_description_confirmed": True,
            "technology_matches_card": True,
            "financed_purpose_in_scope": True,
            "applicable_scope_confirmed": True,
        },
    )
    assert result.evidence_limitations
    assert all(isinstance(item, dict) for item in result.evidence_limitations)
    assert all(item.get("requirement_id") and item.get("reason") for item in result.evidence_limitations)
    shared = shared_question_requirement_ids()
    limitation_ids = {item["requirement_id"] for item in result.evidence_limitations}
    assert shared["generic_dnsh"][0] in limitation_ids
    assert shared["mss"][0] in limitation_ids


def test_failed_safeguard_explanations_present():
    shared = load_shared_framework()
    dnsh_fail_id = next(
        row["requirement_id"]
        for row in shared["generic_dnsh"]["requirements"]
        if row.get("counts_as_question")
    )
    mss_ok = {
        row["requirement_id"]: {"reviewed_qualitative_met": True}
        for row in shared["entity_level_mss"]["requirements"]
        if row.get("counts_as_question")
    }
    dnsh_inputs = {
        row["requirement_id"]: {"reviewed_qualitative_met": True}
        for row in shared["generic_dnsh"]["requirements"]
        if row.get("counts_as_question")
    }
    dnsh_inputs[dnsh_fail_id] = {"reviewed_qualitative_met": False}

    assessor = ActivityAssessmentEngine()
    result = assessor.assess_activity(
        "E1",
        requirement_inputs={
            **dnsh_inputs,
            **mss_ok,
            "pgt2025:mitigation:e1:criterion:green:001": {"reviewed_qualitative_met": True},
            "pgt2025:mitigation:e1:criterion:red:001": {"boolean_value": False},
        },
        eligibility_context={
            "activity_description_confirmed": True,
            "technology_matches_card": True,
            "financed_purpose_in_scope": True,
            "applicable_scope_confirmed": True,
        },
    )
    assert result.generic_dnsh.outcome == "safeguards_failed"
    explanations = (result.details or {}).get("failed_requirement_explanations") or []
    assert explanations
    assert any(item["requirement_id"] == dnsh_fail_id for item in explanations)
    layer_explanations = (result.generic_dnsh.details or {}).get("failed_requirement_explanations") or []
    assert any(item["requirement_id"] == dnsh_fail_id for item in layer_explanations)


def test_classification_audit_exposes_criterion_source_references():
    shared = load_shared_framework()
    inputs = {
        row["requirement_id"]: {"reviewed_qualitative_met": True}
        for row in shared["generic_dnsh"]["requirements"]
        if row.get("counts_as_question")
    }
    inputs.update(
        {
            row["requirement_id"]: {"reviewed_qualitative_met": True}
            for row in shared["entity_level_mss"]["requirements"]
            if row.get("counts_as_question")
        }
    )
    inputs["pgt2025:mitigation:e1:criterion:green:001"] = {"reviewed_qualitative_met": True}
    inputs["pgt2025:mitigation:e1:criterion:red:001"] = {"boolean_value": False}

    proposal = ClassificationEngine().classify(
        "E1",
        requirement_inputs=inputs,
        eligibility_context={
            "activity_description_confirmed": True,
            "technology_matches_card": True,
            "financed_purpose_in_scope": True,
            "applicable_scope_confirmed": True,
        },
        preparer_id="prep",
        assessment_revision_id="rev",
    )
    green = proposal.audit["evaluated_criteria"]["green"]["results"]
    assert green
    assert green[0]["requirement_id"]
    assert "outcome" in green[0]
    assert "details" in green[0]
    assert "pages" in green[0]
    assert "source_references" in green[0]
    assert green[0]["source_references"]["requirement_id"] == green[0]["requirement_id"]
