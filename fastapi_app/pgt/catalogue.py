"""Load the frozen methodology package. Editable research catalogues are not imported."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import METHODOLOGY_VERSION, MODULE_CODE

_PACKAGE = Path(__file__).resolve().parent / "data" / "methodology-2025.2a.json"
_EXPECTED = {
    "activities": 146,
    "practices": 104,
    "screening": 1461,
    "generic_dnsh": 13,
    "mss": 20,
}
_LOGICS = {"not_specified", "all", "any", "one_of", "one_of_risk_level", "all_named"}
# F1 is the printed alias of card F.1. The other phrase is a conditional cross-reference, not a card code.
_CODE_ALIASES = {"F1": "F.1"}
_NON_CODE_REFERENCES = {"adapted-activity criteria"}
_GROUP_ACTIVITIES = {"pgt2025:tourism:sector": frozenset({"TO1", "TO2", "TO3", "TO4", "TO5", "TO6", "TO7"})}


class MethodologyPackageError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def load_package() -> Dict[str, Any]:
    if not _PACKAGE.is_file():
        raise MethodologyPackageError("PGT methodology package is missing")
    package = json.loads(_PACKAGE.read_text(encoding="utf-8"))
    if package.get("methodology_version") != METHODOLOGY_VERSION:
        raise MethodologyPackageError("PGT methodology version does not match the runtime")
    if package.get("module_code") != MODULE_CODE:
        raise MethodologyPackageError("PGT methodology package uses a different module code")
    if package.get("executable") or package.get("classification_enabled"):
        raise MethodologyPackageError("PGT methodology package must not enable classification")
    counts = package.get("counts") or {}
    for key, expected in _EXPECTED.items():
        if counts.get(key) != expected:
            raise MethodologyPackageError(f"PGT {key} count {counts.get(key)} != {expected}")
    requirements = package.get("requirements") or []
    ids = [row["id"] for row in requirements]
    if len(ids) != len(set(ids)):
        raise MethodologyPackageError("PGT requirement ids are not unique")
    codes = [row["code"] for row in package.get("activities") or []]
    if len(codes) != len(set(codes)) or len(codes) != 146:
        raise MethodologyPackageError("PGT activity codes are not a unique set of 146")
    _validate_references(package)
    return package


def _validate_references(package: Dict[str, Any]) -> None:
    requirements = package["requirements"]
    activities = package["activities"]
    activity_ids = {row["id"] for row in activities}
    codes = {row["code"] for row in activities}
    requirement_ids = {row["id"] for row in requirements}
    for row in requirements:
        if row.get("logic") not in _LOGICS:
            raise MethodologyPackageError(f"PGT requirement {row['id']} has an unknown conditional logic")
        parent = row.get("parent_id")
        if parent and parent not in requirement_ids:
            raise MethodologyPackageError(f"PGT requirement {row['id']} points at a missing parent")
        parent_activity = row.get("parent_activity_id")
        if parent_activity and parent_activity not in activity_ids and parent_activity not in _GROUP_ACTIVITIES:
            raise MethodologyPackageError(f"PGT requirement {row['id']} points at a missing activity")
        if row.get("blocked") and not row.get("discrepancy_ids"):
            raise MethodologyPackageError(f"Blocked requirement {row['id']} has no discrepancy")
        for ref in row.get("referenced_activity_codes") or []:
            resolved = _CODE_ALIASES.get(ref, ref)
            if ref not in _NON_CODE_REFERENCES and resolved not in codes:
                raise MethodologyPackageError(f"PGT requirement {row['id']} cites an unknown activity {ref}")
    for practice in package["practices"]:
        if practice["parent_activity_id"] not in activity_ids:
            raise MethodologyPackageError(f"Practice {practice['id']} points at a missing activity")
    transversal = [
        row for row in requirements if row.get("layer") == "screening" and row.get("entry_route") == "transversal_adaptation"
    ]
    if len(transversal) < 27:
        raise MethodologyPackageError("Transversal adaptation criteria are incomplete")
    if not any(row["id"] == "pgt2025:adaptation:transversal:criterion:gate" for row in transversal):
        raise MethodologyPackageError("Transversal adaptation gate is missing")


def activities() -> List[Dict[str, Any]]:
    return list(load_package()["activities"])


def activity_by_code(code: str) -> Optional[Dict[str, Any]]:
    wanted = (code or "").strip()
    for row in activities():
        if row["code"] == wanted:
            return row
    return None


def requirements() -> List[Dict[str, Any]]:
    return list(load_package()["requirements"])


def requirements_for_activity(activity_code: Optional[str], entry_route: str) -> List[Dict[str, Any]]:
    """Questions that apply to one activity route. This does not score them."""
    rows = requirements()
    if entry_route == "transversal_adaptation":
        selected = [
            row
            for row in rows
            if row["layer"] == "screening" and row.get("entry_route") == "transversal_adaptation"
        ]
        specific: List[Dict[str, Any]] = []
    else:
        card = activity_by_code(activity_code or "")
        if card is None:
            return []
        groups = [parent for parent, codes in _GROUP_ACTIVITIES.items() if card["code"] in codes]
        selected = [
            row
            for row in rows
            if row["layer"] == "screening"
            and (
                row.get("parent_activity_id") == card["id"]
                or row.get("code") == card["code"]
                or row.get("parent_activity_id") in groups
            )
        ]
        specific = [
            row
            for row in rows
            if row["layer"] == "specific_dnsh" and row.get("code") == card["code"] and row.get("counts_as_question")
        ]
    generic = [row for row in rows if row["layer"] == "generic_dnsh"]
    return selected + generic + specific


def search_activities(
    *,
    code: Optional[str] = None,
    sector: Optional[str] = None,
    title: Optional[str] = None,
) -> List[Dict[str, Any]]:
    code_q = (code or "").strip().lower()
    sector_q = (sector or "").strip().lower()
    title_q = (title or "").strip().lower()
    found = []
    for row in activities():
        if code_q and code_q not in row["code"].lower():
            continue
        if sector_q and sector_q not in (row.get("sector") or "").lower():
            continue
        if title_q and title_q not in row["title"].lower():
            continue
        found.append(row)
    return found
