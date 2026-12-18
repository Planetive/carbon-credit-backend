"""PGT.5B.1 offline requirement evaluation tests.

Invokes actual evaluator functions. Does not enable classification endpoints.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from fastapi_app.pgt.evaluation import RequirementEvaluationEngine, enrich_legacy_5a1_vector_inputs
from fastapi_app.pgt.evaluation.groups import combine_group
from fastapi_app.pgt.evaluation.numeric import evaluate_numeric_pilot
from fastapi_app.pgt.evaluation.operators import compare_decimal, parse_decimal
from fastapi_app.pgt.evaluation.pilots import PILOT_ALLOWLIST, load_pilot_definitions
from fastapi_app.pgt.evaluation.results import (
    AlignmentStub,
    NumericPredicateResult,
    RequirementEvaluationResult,
)

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT.parent / "carbon-credit-app-main" / "docs" / "pgt"
REVIEW = DOCS / "reviews" / "PGT_5A1"
CANDIDATE_3 = DOCS / "PGT_5A_RULE_CANDIDATE_3.json"
CANDIDATE_1 = DOCS / "PGT_5A_RULE_CANDIDATE.json"
CANDIDATE_2 = DOCS / "PGT_5A_RULE_CANDIDATE_2.json"
SCHEMA_3 = DOCS / "PGT_5A_DECISION_RULE_SCHEMA_3.json"
VECTORS = REVIEW / "PGT_5A1_NUMERIC_TEST_VECTORS.json"
FROZEN = ROOT / "fastapi_app" / "pgt" / "data" / "methodology-2025.2a.json"


@pytest.fixture(scope="module")
def engine() -> RequirementEvaluationEngine:
    return RequirementEvaluationEngine()


@pytest.fixture(scope="module")
def candidate() -> dict:
    return json.loads(CANDIDATE_3.read_text(encoding="utf-8"))


def _pilot_context(pilot_id: str, **overrides):
    pilot = load_pilot_definitions()[pilot_id]
    base = {
        "measured_value": overrides.pop("measured_value", pilot["value"]),
        "unit": overrides.pop("unit", pilot["unit"]),
        "context_confirmed": overrides.pop("context_confirmed", True),
        "metric": overrides.pop("metric", pilot["metric"]),
        "measurement_boundary": overrides.pop("measurement_boundary", pilot["measurement_boundary"]),
        "activity_code": overrides.pop("activity_code", pilot["activity_code"]),
        "uses_pcaf_attributed_emissions": overrides.pop("uses_pcaf_attributed_emissions", False),
        "reporting_period_matched": overrides.pop("reporting_period_matched", True),
    }
    for condition in pilot.get("typed_conditions") or []:
        if condition.get("type") == "applicability_flag":
            key = condition["key"]
            if key not in overrides:
                base[key] = condition.get("value", True)
    base.update(overrides)
    return base


# --- Supplied 78 vectors through actual evaluator ---


def test_all_78_supplied_vectors_via_evaluator(engine):
    payload = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert payload.get("executable") is False
    tests = payload["tests"]
    assert len(tests) == 78
    failures = []
    for test in tests:
        if test.get("expected_numeric_predicate") == "methodology_blocked" or "pilot_id" not in test:
            result = engine.evaluate_requirement(
                test["requirement_id"],
                {"user_assertion": (test.get("inputs") or {}).get("user_assertion")},
            )
            actual = result.outcome
            expected = test["expected_numeric_predicate"]
            # Engine uses methodology_blocked outcome for blocked requirements.
            ok = actual == expected and result.alignment == "not_determined"
        else:
            # Historical 5A1 vectors are enriched explicitly here — not via engine defaults.
            numeric = engine.evaluate_numeric_pilot(
                test["pilot_id"],
                enrich_legacy_5a1_vector_inputs(test["pilot_id"], test["inputs"]),
            )
            ok = (
                numeric.predicate == test["expected_numeric_predicate"]
                and numeric.alignment == test["expected_alignment"] == "not_determined"
            )
            actual = numeric.predicate
            expected = test["expected_numeric_predicate"]
        if not ok:
            failures.append(
                {
                    "case": test.get("case"),
                    "pilot_id": test.get("pilot_id"),
                    "requirement_id": test.get("requirement_id"),
                    "expected": expected,
                    "actual": actual,
                }
            )
    assert failures == []


# --- Integrity regressions (20) against preserved candidate.3 ---


def test_integrity_candidate_versions_preserved(candidate):
    assert candidate["candidate_version"] == "pgt-decision-rules-2025.2a-candidate.3"
    assert json.loads(CANDIDATE_1.read_text(encoding="utf-8"))["candidate_version"].endswith("candidate.1")
    assert json.loads(CANDIDATE_2.read_text(encoding="utf-8"))["candidate_version"].endswith("candidate.2")
    assert all(r["candidate_version"] == "pgt-decision-rules-2025.2a-candidate.3" for r in candidate["rules"])


def test_integrity_schema_validation_zero_errors(candidate):
    schema = json.loads(SCHEMA_3.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    errors = []
    for rule in candidate["rules"]:
        for err in validator.iter_errors(rule):
            errors.append((rule.get("rule_id"), list(err.path), err.message))
            if len(errors) > 5:
                break
        if len(errors) > 5:
            break
    assert errors == []


def test_integrity_w7_w9_canonical_component_counts(candidate):
    w7 = [
        r
        for r in candidate["rules"]
        if r.get("component_id") and (r.get("review_5a1") or {}).get("disposition") == "dated_schedule"
    ]
    w9 = [
        r
        for r in candidate["rules"]
        if r.get("component_id") and (r.get("review_5a1") or {}).get("disposition") == "capacity_branches"
    ]
    assert len(w7) == 3
    assert len(w9) == 3


def test_integrity_unique_rule_ids_and_no_dup_components(candidate):
    ids = [r["rule_id"] for r in candidate["rules"]]
    assert len(ids) == len(set(ids))
    buckets = {}
    for rule in candidate["rules"]:
        if not rule.get("component_id"):
            continue
        thr = ((rule.get("scientific") or {}).get("threshold") or {})
        key = (
            (rule.get("scientific") or {}).get("metric"),
            thr.get("operator"),
            str(thr.get("value")),
            thr.get("unit"),
            (rule.get("applicability") or {}).get("condition_text"),
        )
        buckets.setdefault(key, []).append(rule["rule_id"])
    dups = {k: v for k, v in buckets.items() if len(v) > 1}
    assert dups == {}


def test_integrity_parent_child_refs(candidate):
    by_id = {r["rule_id"]: r for r in candidate["rules"]}
    for rule in candidate["rules"]:
        for cid in rule.get("child_rule_ids") or []:
            assert cid in by_id
        parent = rule.get("parent_rule_id")
        if parent:
            assert parent in by_id


def test_integrity_blocked_response_restrictions(candidate):
    for rule in candidate["rules"]:
        allowed = set(rule.get("response_states_allowed") or [])
        if rule.get("blocked") or rule.get("evaluation_mode") == "blocked":
            assert "compliant" not in allowed
            assert "non_compliant" not in allowed
        if rule.get("component_id"):
            assert rule.get("blocked") is not True
            assert "compliant" not in allowed


def test_integrity_structured_requires_typed(candidate):
    for rule in candidate["rules"]:
        appl = rule.get("applicability") or {}
        if appl.get("structured"):
            assert appl.get("typed_conditions")


def test_integrity_pilots_allowlisted(candidate):
    assert list(candidate["pilot_allowlist"]) == list(PILOT_ALLOWLIST)
    assert len(PILOT_ALLOWLIST) == 7
    assert all(p["execution_authorized"] is False for p in candidate["pilot_numeric_comparisons"])


def test_integrity_non_question_modes_not_scored(candidate):
    bad = [
        r["rule_id"]
        for r in candidate["rules"]
        if r.get("counts_as_question")
        and r.get("evaluation_mode")
        in {
            "compound_parent",
            "structural_parent_or_fragment",
            "non_question",
            "branch_applicability_selector",
        }
    ]
    assert bad == []


def test_integrity_executable_flags_false(candidate):
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    assert candidate["executable"] is False
    assert candidate["classification_enabled"] is False
    assert frozen["executable"] is False
    assert frozen["classification_enabled"] is False


def test_integrity_lineage_no_response_carryforward(candidate):
    for rule in candidate["rules"]:
        lineage = rule.get("lineage") or {}
        if lineage:
            assert lineage.get("automatic_response_carryforward") is False


def test_integrity_flagging_not_claimed_reconstructed(candidate):
    for rule in candidate["rules"]:
        review = rule.get("review_5a1") or {}
        if review.get("structure_flags"):
            assert review.get("structure_reconstruction_status") == "flagged_incomplete_not_reconstructed"


def test_integrity_research_threshold_states_present(candidate):
    statuses = {
        ((r.get("scientific") or {}).get("threshold") or {}).get("status")
        for r in candidate["rules"]
        if isinstance((r.get("scientific") or {}).get("threshold"), dict)
    }
    ops = {
        ((r.get("scientific") or {}).get("threshold") or {}).get("operator")
        for r in candidate["rules"]
        if isinstance((r.get("scientific") or {}).get("threshold"), dict)
    }
    assert "qualitative" in statuses
    assert "multiple_printed_values" in statuses
    assert "not_stated" in ops


def test_integrity_w7_blocked_historical_remain_blocked(candidate):
    by_req = {r["requirement_id"]: r for r in candidate["rules"] if not r.get("component_id")}
    for i in (3, 4, 5):
        rid = f"pgt2025:mitigation:w7:criterion:amber:{i:03d}"
        assert by_req[rid]["evaluation_mode"] == "blocked"
    comps = [r for r in candidate["rules"] if (r.get("review_5a1") or {}).get("disposition") == "dated_schedule"]
    assert all(not c.get("blocked") for c in comps)


def test_integrity_compound_parents_linked_or_marked(candidate):
    for rule in candidate["rules"]:
        if rule.get("evaluation_mode") != "compound_parent" or rule.get("component_id"):
            continue
        if rule.get("child_rule_ids"):
            continue
        assert (rule.get("review_5a1") or {}).get("structure_reconstruction_status") == "reconstruction_incomplete"


def test_integrity_matrix_exists_and_matches_count(candidate):
    matrix = DOCS / "PGT_5A_RULE_VALIDATION_MATRIX_3.csv"
    assert matrix.exists()
    rows = matrix.read_text(encoding="utf-8").splitlines()
    assert len(rows) - 1 == len(candidate["rules"])


def test_integrity_canonical_parents_present(candidate):
    cans = [
        r
        for r in candidate["rules"]
        if str(r.get("rule_id", "")).startswith("rule:canonical:") and not r.get("component_id")
    ]
    assert len(cans) == 3


def test_integrity_no_alignment_fields_on_numeric_result():
    result = evaluate_numeric_pilot(
        "numeric:pgt2025:mitigation:w5:criterion:green:003",
        _pilot_context(
            "numeric:pgt2025:mitigation:w5:criterion:green:003",
            measured_value="55",
            material_recovery_green_process=True,
        ),
    )
    assert result.alignment == AlignmentStub.VALUE
    assert result.predicate == "threshold_met"


def test_integrity_engine_refuses_classifying_package(tmp_path):
    bad = json.loads(CANDIDATE_3.read_text(encoding="utf-8"))
    bad["classification_enabled"] = True
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(RuntimeError):
        RequirementEvaluationEngine(candidate_path=path)


def test_integrity_pilot_loader_matches_candidate():
    defs = load_pilot_definitions()
    assert set(defs) == set(PILOT_ALLOWLIST)


# --- New evaluator behaviour tests ---


@pytest.mark.parametrize("pilot_id", list(PILOT_ALLOWLIST))
def test_each_allowlisted_pilot_boundary_precision(engine, pilot_id):
    pilot = load_pilot_definitions()[pilot_id]
    threshold = Decimal(str(pilot["value"]))
    op = pilot["operator"]
    # Exact threshold
    exact = engine.evaluate_numeric_pilot(
        pilot_id,
        _pilot_context(pilot_id, measured_value=str(threshold)),
    )
    if op == "<":
        assert exact.predicate == "threshold_not_met"
    elif op == ">=":
        assert exact.predicate == "threshold_met"
    # Epsilon below/above using Decimal, not float.
    eps = Decimal("0.0000001")
    below = engine.evaluate_numeric_pilot(
        pilot_id,
        _pilot_context(pilot_id, measured_value=str(threshold - eps)),
    )
    above = engine.evaluate_numeric_pilot(
        pilot_id,
        _pilot_context(pilot_id, measured_value=str(threshold + eps)),
    )
    if op == "<":
        assert below.predicate == "threshold_met"
        assert above.predicate == "threshold_not_met"
    elif op == ">=":
        assert below.predicate == "threshold_not_met"
        assert above.predicate == "threshold_met"


def test_zero_versus_missing_measured_value(engine):
    pilot_id = "numeric:pgt2025:mitigation:w5:criterion:green:003"
    zero = engine.evaluate_numeric_pilot(pilot_id, _pilot_context(pilot_id, measured_value="0"))
    missing = engine.evaluate_numeric_pilot(pilot_id, _pilot_context(pilot_id, measured_value=None))
    assert zero.predicate == "threshold_not_met"
    assert missing.predicate == "insufficient_information"


def test_non_finite_rejected(engine):
    pilot_id = "numeric:pgt2025:mitigation:e4:criterion:green:001"
    for raw in ("NaN", "Infinity", "-Infinity"):
        result = engine.evaluate_numeric_pilot(pilot_id, _pilot_context(pilot_id, measured_value=raw))
        assert result.predicate == "insufficient_information"


def test_incorrect_measurement_boundary(engine):
    pilot_id = "numeric:pgt2025:mitigation:e4:criterion:green:001"
    result = engine.evaluate_numeric_pilot(
        pilot_id,
        _pilot_context(pilot_id, measured_value="80", measurement_boundary="pcaf_financed_emissions"),
    )
    assert result.predicate == "invalid_measurement_context"


def test_pcaf_attributed_rejected(engine):
    pilot_id = "numeric:pgt2025:mitigation:e4:criterion:green:001"
    result = engine.evaluate_numeric_pilot(
        pilot_id,
        _pilot_context(pilot_id, measured_value="80", uses_pcaf_attributed_emissions=True),
    )
    assert result.predicate == "invalid_measurement_context"


def test_invalid_applicability_flag(engine):
    pilot_id = "numeric:pgt2025:mitigation:m3:criterion:green:002"
    result = engine.evaluate_numeric_pilot(
        pilot_id,
        _pilot_context(pilot_id, measured_value="95", electric_arc_furnace=False),
    )
    assert result.predicate == "invalid_measurement_context"


def test_and_or_group_combinations(engine):
    a = RequirementEvaluationResult("a", "threshold_met")
    b = RequirementEvaluationResult("b", "threshold_not_met")
    c = RequirementEvaluationResult("c", "insufficient_information")
    assert combine_group("g-all", "all", [a, a]).outcome == "group_satisfied"
    assert combine_group("g-all-fail", "all", [a, b]).outcome == "group_not_satisfied"
    assert combine_group("g-all-miss", "all", [a, c]).outcome == "insufficient_information"
    assert combine_group("g-any", "any", [b, a]).outcome == "group_satisfied"
    assert combine_group("g-any-fail", "any", [b, b]).outcome == "group_not_satisfied"


def test_mandatory_versus_recommended_group_details(engine):
    child = RequirementEvaluationResult("c1", "unanswered")
    mandatory = combine_group("m", "all", [child], obligation="mandatory")
    recommended = combine_group("r", "all", [child], obligation="recommended")
    assert mandatory.outcome == "unanswered"
    assert mandatory.details["obligation"] == "mandatory"
    assert recommended.details["obligation"] == "recommended"


def test_unanswered_safeguard(engine):
    result = engine.evaluate_boolean("pgt2025:mitigation:e1:criterion:green:001", value=None)
    assert result.outcome == "unanswered"
    assert result.alignment == "not_determined"


def test_blocked_rule_bypass_attempts(engine):
    rid = "pgt2025:mitigation:m2:criterion:amber:001"
    for assertion in ("compliant", "non_compliant", "not_applicable_with_justification"):
        result = engine.evaluate_requirement(rid, {"user_assertion": assertion})
        assert result.outcome == "methodology_blocked"
        assert result.details.get("bypass_rejected") is True


def test_alternative_pathways(engine):
    left = RequirementEvaluationResult("left", "threshold_met")
    right = RequirementEvaluationResult("right", "threshold_not_met")
    selected = engine.evaluate_alternative_pathways(
        "parent",
        "recycled_content",
        {"recycled_content": left, "msi_score": right},
    )
    assert selected.outcome == "pathway_selected"
    missing = engine.evaluate_alternative_pathways(
        "parent",
        None,
        {"recycled_content": left, "msi_score": right},
    )
    assert missing.outcome == "insufficient_information"


def test_evidence_without_substantive_answer(engine):
    result = engine.evaluate_requirement(
        "pgt2025:mitigation:e1:criterion:green:001",
        {"evidence_only": True},
    )
    assert result.outcome == "evidence_insufficient_without_answer"


def test_pending_evidence(engine):
    result = engine.evaluate_requirement(
        "pgt2025:mitigation:e1:criterion:red:001",
        {"pending_evidence": True},
    )
    assert result.outcome == "pending_evidence"


def test_wrong_unit(engine):
    pilot_id = "numeric:pgt2025:mitigation:m2:criterion:green:003"
    result = engine.evaluate_numeric_pilot(
        pilot_id,
        _pilot_context(pilot_id, measured_value="0.5", unit="tCO2e/t grey cement"),
    )
    assert result.predicate == "invalid_measurement_context"


def test_non_allowlisted_pilot_rejected(engine):
    with pytest.raises(ValueError):
        engine.evaluate_numeric_pilot("numeric:not-allowlisted", {"measured_value": "1", "unit": "x", "context_confirmed": True})


def test_compare_decimal_operators():
    assert compare_decimal("<", Decimal("1"), Decimal("2")) is True
    assert compare_decimal("<=", Decimal("2"), Decimal("2")) is True
    assert compare_decimal(">", Decimal("2"), Decimal("2")) is False
    assert compare_decimal(">=", Decimal("2"), Decimal("2")) is True
    assert compare_decimal("=", Decimal("2.0"), Decimal("2.00")) is True
    assert parse_decimal("Infinity") is None
    assert parse_decimal(True) is None


def test_numeric_result_cannot_set_alignment():
    with pytest.raises(ValueError):
        NumericPredicateResult(
            pilot_id="numeric:pgt2025:mitigation:w5:criterion:green:003",
            predicate="threshold_met",
            alignment="aligned",
        )


def test_requirement_result_cannot_set_compliance():
    with pytest.raises(ValueError):
        RequirementEvaluationResult(
            requirement_id="x",
            outcome="threshold_met",
            compliance="compliant",
        )


def test_worked_example_m2_clinker(engine):
    result = engine.evaluate_numeric_pilot(
        "numeric:pgt2025:mitigation:m2:criterion:green:003",
        _pilot_context(
            "numeric:pgt2025:mitigation:m2:criterion:green:003",
            measured_value="0.79",
            clinker_production=True,
        ),
    )
    assert result.predicate == "threshold_met"
    assert result.alignment == "not_determined"


def test_worked_example_e4_lifecycle(engine):
    result = engine.evaluate_numeric_pilot(
        "numeric:pgt2025:mitigation:e4:criterion:green:001",
        _pilot_context(
            "numeric:pgt2025:mitigation:e4:criterion:green:001",
            measured_value="99.999",
        ),
    )
    assert result.predicate == "threshold_met"
