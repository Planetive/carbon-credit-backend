"""Reporting boundaries already enforced by the module registry.

A method is in an official total only when its module is active and its
method is reportable. Deferred, preview, planned, and generic-write methods
stay out. Two activities conflict only when they share one source identity. Equal
quantities are not that identity. Well-to-tank beside stationary combustion
is allowed.
"""

from __future__ import annotations

from typing import Iterable, List, Mapping, Optional, Sequence, Tuple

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


def boundary_conflict(records: Sequence[Mapping[str, str]]) -> Optional[str]:
    """Overlap only when two activities share one source identity.

    Quantity is not an identity. Equal amounts do not prove the same source.
    A record without source_identity is not paired with anything.
    """
    grouped: dict[str, set[str]] = {}
    for record in records:
        identity = str(record.get("source_identity") or "").strip()
        activity = str(record.get("activity") or "").strip()
        if not identity or not activity:
            continue
        grouped.setdefault(identity, set()).add(activity)
    for activities in grouped.values():
        for left, right, reason in _CONFLICTS:
            if left in activities and right in activities:
                return reason
    return None


def boundary_activity(*, method: str = "", category: str = "", activity: str = "") -> str:
    """Map a stored method or category onto a boundary name. Quantity is unused."""
    explicit = str(activity or "").strip()
    if explicit:
        return explicit
    stored_method = str(method or "").strip()
    if stored_method == "fuel_combustion":
        return "fuel_combustion"
    if stored_method == "category3_a_wtt_fuels":
        return "category3_a_wtt_fuels"
    if stored_method == "market_based":
        return "market_based_electricity"
    return str(category or stored_method).strip()


def boundary_review(records: Sequence[Mapping[str, str]]) -> list[str]:
    """Flag an overlap that cannot be decided. Do not delete a record.

    A shared source identity on a known conflicting pair stays a hard conflict
    from ``boundary_conflict``. Equal quantities are never evidence. A known
    conflicting pair with no source identity is only a review note. Direct
    combustion beside upstream fuel stays allowed.
    """
    notes: list[str] = []
    by_activity: dict[str, list[Mapping[str, str]]] = {}
    for record in records:
        name = boundary_activity(activity=str(record.get("activity") or ""))
        if name:
            by_activity.setdefault(name, []).append(record)
    for left, right, _reason in _CONFLICTS:
        if left not in by_activity or right not in by_activity:
            continue
        paired = by_activity[left] + by_activity[right]
        if any(not str(record.get("source_identity") or "").strip() for record in paired):
            notes.append(
                "Potential overlap between "
                + left
                + " and "
                + right
                + " was flagged for review because a reliable source identity was not available. "
                + "Neither activity was deleted. The activity being saved is held out of the official total until a source identity is supplied."
            )
    seen: dict[tuple[str, str], int] = {}
    for record in records:
        identity = str(record.get("source_identity") or "").strip()
        name = boundary_activity(activity=str(record.get("activity") or ""))
        if not identity or not name:
            continue
        key = (identity, name)
        seen[key] = seen.get(key, 0) + 1
    for (identity, name), count in seen.items():
        if count > 1:
            notes.append(
                "Source "
                + identity
                + " was submitted again as "
                + name
                + ". The repeated physical source is held out of the official total and was not deleted. "
                + "Save it again with a distinct source identity to resolve the review."
            )
    return notes
