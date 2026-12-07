"""The fields a saved result needs so it can be repeated later.

The builder does not recalculate. It refuses a record that omits the edition,
the factor reference, the inputs, or the conversion steps.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .errors import ScientificRejection
from .gwp import require_gwp

REQUIRED = (
    "methodology_version",
    "gwp_version",
    "factor_reference",
    "factor_value",
    "input_quantity",
    "input_unit",
    "conversions",
)


def build_reproducibility_record(
    *,
    methodology_version: str,
    gwp_version: str,
    factor_reference: str,
    factor_value: str,
    input_quantity: str,
    input_unit: str,
    conversions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    record = {
        "methodology_version": str(methodology_version or "").strip(),
        "gwp_version": str(gwp_version or "").strip().upper(),
        "factor_reference": str(factor_reference or "").strip(),
        "factor_value": str(factor_value or "").strip(),
        "input_quantity": str(input_quantity or "").strip(),
        "input_unit": str(input_unit or "").strip(),
        "conversions": list(conversions),
    }
    missing = [key for key in REQUIRED if key != "conversions" and not record[key]]
    if missing:
        raise ScientificRejection("A saved result is missing " + ", ".join(missing) + ".")
    if not isinstance(conversions, Sequence) or isinstance(conversions, (str, bytes)):
        raise ScientificRejection("Conversion details must be a list.")
    require_gwp(record["gwp_version"])
    return record


def from_stationary_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Read the record the stationary engine already stores. Do not recompute it."""
    source = result.get("factor_source") or {}
    accounting = result.get("accounting") or {}
    factors = result.get("factors") or {}
    co2 = factors.get("co2") or {}
    reference = source.get("dataset_code") or source.get("factor_row_id")
    return build_reproducibility_record(
        methodology_version=str(accounting.get("version") or ""),
        gwp_version=str(source.get("gwp_version") or ""),
        factor_reference=str(reference or ""),
        factor_value=str(co2.get("value") or ""),
        input_quantity=str(result.get("quantity") or ""),
        input_unit=str(result.get("unit") or ""),
        conversions=[],
    )
