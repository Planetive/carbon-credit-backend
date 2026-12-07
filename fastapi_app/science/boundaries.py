"""Reporting boundaries already enforced by the module registry.

A method is in an official total only when its module is active and its
method is reportable. Deferred, preview, planned, and generic-write methods
stay out. Two activities conflict only when the caller says they describe the
same physical quantity. Well-to-tank beside stationary combustion is allowed.
"""

from __future__ import annotations

from typing import Iterable, List, Optional, Sequence, Tuple

from fastapi_app.platform.modules.registry import MODULES, get_method

_CONFLICTS: Tuple[Tuple[str, str, str], ...] = (
    (
        "purchased_electricity",
        "market_based_electricity",
        "Location-based and market-based electricity count the same purchased electricity.",
    ),
    (
        "stationary_combustion",
        "purchased_heat_steam",
        "On-site fuel and purchased heat count the same energy when that fuel raised the heat.",
    ),
    (
        "stationary_combustion",
        "fuel_combustion",
        "Own-operations fuel and leased-asset fuel count the same quantity when both describe it.",
    ),
)


def included_in_official_total(method_id: str) -> bool:
    spec = get_method(method_id)
    if spec is None or not spec.reportable or spec.generic_write:
        return False
    for module in MODULES.values():
        if any(method.method_id == spec.method_id for method in module.methods):
            return module.status == "active"
    return False


def partition_official(method_ids: Iterable[str]) -> Tuple[List[str], List[str]]:
    allowed: List[str] = []
    refused: List[str] = []
    for method_id in method_ids:
        if included_in_official_total(method_id):
            allowed.append(method_id)
        else:
            refused.append(method_id)
    return allowed, refused


def boundary_conflict(activities: Sequence[str], *, same_physical_quantity: bool) -> Optional[str]:
    if not same_physical_quantity:
        return None
    present = set(activities)
    for left, right, reason in _CONFLICTS:
        if left in present and right in present:
            return reason
    return None
