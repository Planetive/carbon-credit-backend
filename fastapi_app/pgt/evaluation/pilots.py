"""Seven allowlisted numeric pilots from candidate.3. Separately gated from other rules."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List

PILOT_ALLOWLIST = (
    "numeric:pgt2025:mitigation:m2:criterion:green:003",
    "numeric:pgt2025:mitigation:m2:criterion:green:005",
    "numeric:pgt2025:mitigation:m3:criterion:green:002",
    "numeric:pgt2025:mitigation:m9:criterion:green:005",
    "numeric:pgt2025:mitigation:e4:criterion:green:001",
    "numeric:pgt2025:mitigation:e7:criterion:green:002",
    "numeric:pgt2025:mitigation:w5:criterion:green:003",
)

# Strict measurement contracts for each allowlisted pilot.
_PILOT_CONTRACTS: Dict[str, Dict[str, Any]] = {
    "numeric:pgt2025:mitigation:m2:criterion:green:003": {
        "activity_code": "M2",
        "metric": "Grey clinker production net Scope 1 and 2 emissions intensity",
        "unit": "tCO2e/t grey clinker",
        "measurement_boundary": "net_scope_1_and_2",
        "operator": "<",
        "value": "0.8",
        "typed_conditions": [
            {"type": "activity_code_equals", "value": "M2"},
            {"type": "metric_equals", "value": "Grey clinker production net Scope 1 and 2 emissions intensity"},
            {"type": "unit_equals", "value": "tCO2e/t grey clinker"},
            {"type": "boundary_equals", "value": "net_scope_1_and_2"},
            {"type": "context_confirmed", "value": True},
            {"type": "reporting_period_matched", "value": True},
            {"type": "excludes_pcaf_attributed", "required": True},
            {"type": "applicability_flag", "key": "clinker_production", "value": True},
        ],
    },
    "numeric:pgt2025:mitigation:m2:criterion:green:005": {
        "activity_code": "M2",
        "metric": "Grey cement production net Scope 1 and 2 emissions intensity",
        "unit": "tCO2e/t grey cement",
        "measurement_boundary": "net_scope_1_and_2",
        "operator": "<",
        "value": "0.6",
        "typed_conditions": [
            {"type": "activity_code_equals", "value": "M2"},
            {"type": "metric_equals", "value": "Grey cement production net Scope 1 and 2 emissions intensity"},
            {"type": "unit_equals", "value": "tCO2e/t grey cement"},
            {"type": "boundary_equals", "value": "net_scope_1_and_2"},
            {"type": "context_confirmed", "value": True},
            {"type": "reporting_period_matched", "value": True},
            {"type": "excludes_pcaf_attributed", "required": True},
            {"type": "applicability_flag", "key": "cement_production", "value": True},
        ],
    },
    "numeric:pgt2025:mitigation:m3:criterion:green:002": {
        "activity_code": "M3",
        "metric": "Iron content from scrap steel in final product",
        "unit": "percent",
        "measurement_boundary": "final_product_iron_from_scrap",
        "operator": ">=",
        "value": "90",
        "typed_conditions": [
            {"type": "activity_code_equals", "value": "M3"},
            {"type": "metric_equals", "value": "Iron content from scrap steel in final product"},
            {"type": "unit_equals", "value": "percent"},
            {"type": "boundary_equals", "value": "final_product_iron_from_scrap"},
            {"type": "context_confirmed", "value": True},
            {"type": "applicability_flag", "key": "electric_arc_furnace", "value": True},
            {"type": "excludes_pcaf_attributed", "required": True},
        ],
    },
    "numeric:pgt2025:mitigation:m9:criterion:green:005": {
        "activity_code": "M9",
        "metric": "Insulation thermal conductivity lambda",
        "unit": "W/mK",
        "measurement_boundary": "insulation_product_lambda",
        "operator": "<",
        "value": "0.045",
        "typed_conditions": [
            {"type": "activity_code_equals", "value": "M9"},
            {"type": "metric_equals", "value": "Insulation thermal conductivity lambda"},
            {"type": "unit_equals", "value": "W/mK"},
            {"type": "boundary_equals", "value": "insulation_product_lambda"},
            {"type": "context_confirmed", "value": True},
            {"type": "applicability_flag", "key": "insulation_product", "value": True},
        ],
    },
    "numeric:pgt2025:mitigation:e4:criterion:green:001": {
        "activity_code": "E4",
        "metric": "Power plant lifecycle emissions intensity",
        "unit": "gCO2e/kWh",
        "measurement_boundary": "verified_lifecycle",
        "operator": "<",
        "value": "100",
        "typed_conditions": [
            {"type": "activity_code_equals", "value": "E4"},
            {"type": "metric_equals", "value": "Power plant lifecycle emissions intensity"},
            {"type": "unit_equals", "value": "gCO2e/kWh"},
            {"type": "boundary_equals", "value": "verified_lifecycle"},
            {"type": "context_confirmed", "value": True},
            {"type": "excludes_pcaf_attributed", "required": True},
        ],
    },
    "numeric:pgt2025:mitigation:e7:criterion:green:002": {
        "activity_code": "E7",
        "metric": "Power plant lifecycle emissions intensity",
        "unit": "gCO2e/kWh",
        "measurement_boundary": "verified_lifecycle",
        "operator": "<",
        "value": "100",
        "typed_conditions": [
            {"type": "activity_code_equals", "value": "E7"},
            {"type": "metric_equals", "value": "Power plant lifecycle emissions intensity"},
            {"type": "unit_equals", "value": "gCO2e/kWh"},
            {"type": "boundary_equals", "value": "verified_lifecycle"},
            {"type": "context_confirmed", "value": True},
            {"type": "excludes_pcaf_attributed", "required": True},
            {"type": "applicability_flag", "key": "hydrogen_electricity", "value": True},
        ],
    },
    "numeric:pgt2025:mitigation:w5:criterion:green:003": {
        "activity_code": "W5",
        "metric": "Weight of collected materials converted to secondary raw materials",
        "unit": "percent by weight",
        "measurement_boundary": "collected_materials_by_weight",
        "operator": ">=",
        "value": "50",
        "typed_conditions": [
            {"type": "activity_code_equals", "value": "W5"},
            {
                "type": "metric_equals",
                "value": "Weight of collected materials converted to secondary raw materials",
            },
            {"type": "unit_equals", "value": "percent by weight"},
            {"type": "boundary_equals", "value": "collected_materials_by_weight"},
            {"type": "context_confirmed", "value": True},
            {"type": "applicability_flag", "key": "material_recovery_green_process", "value": True},
        ],
    },
}


def _evaluator_bundle_path() -> Path:
    from .packages import runtime_package_dir

    return runtime_package_dir() / "PGT_EVALUATOR_RULES_BUNDLE.json"


def _legacy_candidate3_path() -> Path:
    # Build-time / legacy fallback only — runtime evaluation prefers the embedded bundle.
    backend = Path(__file__).resolve().parents[3]
    return backend.parent / "carbon-credit-app-main" / "docs" / "pgt" / "PGT_5A_RULE_CANDIDATE_3.json"


@lru_cache(maxsize=1)
def load_pilot_definitions() -> Dict[str, Dict[str, Any]]:
    bundle = _evaluator_bundle_path()
    path = bundle if bundle.is_file() else _legacy_candidate3_path()
    if not path.is_file():
        raise RuntimeError(
            "pilot definitions require PGT_EVALUATOR_RULES_BUNDLE.json in the runtime package "
            "(or a legacy candidate.3 fallback during package build)"
        )
    package = json.loads(path.read_text(encoding="utf-8"))
    if package.get("candidate_version") != "pgt-decision-rules-2025.2a-candidate.3":
        raise RuntimeError("pilot definitions require frozen candidate.3")
    if package.get("executable") or package.get("classification_enabled"):
        raise RuntimeError("candidate.3 must remain non-executable")
    allowlist = list(package.get("pilot_allowlist") or [])
    if allowlist != list(PILOT_ALLOWLIST):
        raise RuntimeError("candidate.3 pilot allowlist does not match engine allowlist")

    by_id = {row["pilot_id"]: row for row in package["pilot_numeric_comparisons"]}
    merged: Dict[str, Dict[str, Any]] = {}
    for pilot_id in PILOT_ALLOWLIST:
        if pilot_id not in by_id:
            raise RuntimeError(f"missing pilot definition: {pilot_id}")
        contract = _PILOT_CONTRACTS[pilot_id]
        source = by_id[pilot_id]
        if source.get("execution_authorized") is not False:
            raise RuntimeError(f"pilot {pilot_id} must not be execution_authorized")
        if str(source.get("operator")) != contract["operator"] or str(source.get("value")) != contract["value"]:
            raise RuntimeError(f"pilot {pilot_id} threshold mismatch against candidate.3")
        if source.get("unit") != contract["unit"] or source.get("metric") != contract["metric"]:
            raise RuntimeError(f"pilot {pilot_id} metric/unit mismatch against candidate.3")
        merged[pilot_id] = {
            **source,
            **contract,
            "execution_authorized": False,
            "classification_enabled": False,
        }
    return merged


def pilot_ids() -> List[str]:
    return list(PILOT_ALLOWLIST)
