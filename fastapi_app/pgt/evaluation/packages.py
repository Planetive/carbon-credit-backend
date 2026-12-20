"""Load offline activity packages and shared DNSH/MSS from the immutable runtime package.

Not a runtime catalogue. Docs under carbon-credit-app-main/docs/pgt remain research artefacts only.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List

SUPPORTED_ACTIVITY_CODES = (
    "E1",
    "E2",
    "E4",
    "E10",
    "E11",
    "E12",
    "T2",
    "T8",
    "M7",
    "W2",
    "B2",
    "B3",
    "E8",
    "W3",
    "W4",
    "B1",
    "E5",
    "T1",
    "M6",
    "M8",
    "M2",
    "W5",
)
PACKAGE_VERSION = "pgt-evaluation-package-2025.2a.5"
CANDIDATE_VERSION = "pgt-decision-rules-2025.2a-candidate.3"
METHODOLOGY_VERSION = "pgt-methodology-2025.2a"

_RUNTIME_PACKAGE_DIR = (
    Path(__file__).resolve().parent / "runtime_packages" / PACKAGE_VERSION
)

_ACTIVITY_FILES = {
    "E1": "PGT_5B1_ACTIVITY_E1.json",
    "E2": "PGT_5B1_ACTIVITY_E2.json",
    "E4": "PGT_5B1_ACTIVITY_E4.json",
    "E10": "PGT_5B1_ACTIVITY_E10.json",
    "E11": "PGT_5B1_ACTIVITY_E11.json",
    "E12": "PGT_5B1_ACTIVITY_E12.json",
    "T2": "PGT_5B1_ACTIVITY_T2.json",
    "T8": "PGT_5B1_ACTIVITY_T8.json",
    "M7": "PGT_5B1_ACTIVITY_M7.json",
    "W2": "PGT_5B1_ACTIVITY_W2.json",
    "B2": "PGT_5B1_ACTIVITY_B2.json",
    "B3": "PGT_5B1_ACTIVITY_B3.json",
    "E8": "PGT_5B1_ACTIVITY_E8.json",
    "W3": "PGT_5B1_ACTIVITY_W3.json",
    "W4": "PGT_5B1_ACTIVITY_W4.json",
    "B1": "PGT_5B1_ACTIVITY_B1.json",
    "E5": "PGT_5B1_ACTIVITY_E5.json",
    "T1": "PGT_5B1_ACTIVITY_T1.json",
    "M6": "PGT_5B1_ACTIVITY_M6.json",
    "M8": "PGT_5B1_ACTIVITY_M8.json",
    "M2": "PGT_5B1_ACTIVITY_M2.json",
    "W5": "PGT_5B1_ACTIVITY_W5.json",
}
_SHARED_FILE = "PGT_5B1_SHARED_DNSH_MSS.json"
_MANIFEST_FILE = "PACKAGE_MANIFEST.json"


def runtime_package_dir() -> Path:
    return _RUNTIME_PACKAGE_DIR


def activity_packages_dir() -> Path:
    """Backward-compatible alias: evaluation packages load from the immutable runtime directory."""
    return runtime_package_dir()


def clear_package_caches() -> None:
    load_package_manifest.cache_clear()
    load_shared_framework.cache_clear()
    load_activity_package.cache_clear()


def _canonical_package_bytes(path: Path) -> bytes:
    """Hash JSON packages independently of Git CRLF checkout on Windows."""
    return path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _sha256(path: Path) -> str:
    return hashlib.sha256(_canonical_package_bytes(path)).hexdigest()


@lru_cache(maxsize=1)
def load_package_manifest() -> Dict[str, Any]:
    path = runtime_package_dir() / _MANIFEST_FILE
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not manifest.get("immutable"):
        raise RuntimeError("evaluation package manifest must set immutable=true")
    if manifest.get("classification_enabled_default") is not False:
        raise RuntimeError("evaluation package must default classification disabled")
    if manifest.get("package_version") != PACKAGE_VERSION:
        raise RuntimeError("evaluation package_version mismatch")
    if manifest.get("candidate_version") != CANDIDATE_VERSION:
        raise RuntimeError("evaluation package must reference candidate.3")
    if manifest.get("methodology_version") != METHODOLOGY_VERSION:
        raise RuntimeError("evaluation methodology_version mismatch")
    files = manifest.get("files") or {}
    for name, expected in files.items():
        actual = _sha256(runtime_package_dir() / name)
        if actual != expected:
            raise RuntimeError(f"immutable package file hash mismatch for {name}")
    return manifest


@lru_cache(maxsize=1)
def load_shared_framework() -> Dict[str, Any]:
    load_package_manifest()
    path = runtime_package_dir() / _SHARED_FILE
    package = json.loads(path.read_text(encoding="utf-8"))
    if package.get("executable") or package.get("classification_enabled"):
        raise RuntimeError("shared DNSH/MSS package must remain non-executable")
    if not (package.get("validation") or {}).get("pass"):
        raise RuntimeError("shared DNSH/MSS package failed validation")
    return package


@lru_cache(maxsize=32)
def load_activity_package(activity_code: str) -> Dict[str, Any]:
    load_package_manifest()
    code = (activity_code or "").strip().upper()
    if code not in SUPPORTED_ACTIVITY_CODES:
        raise ValueError(f"unsupported activity package: {activity_code}")
    path = runtime_package_dir() / _ACTIVITY_FILES[code]
    package = json.loads(path.read_text(encoding="utf-8"))
    if package.get("activity_code") != code:
        raise RuntimeError(f"activity package code mismatch for {code}")
    if package.get("executable") or package.get("classification_enabled"):
        raise RuntimeError("activity package must remain non-executable")
    if package.get("candidate_version") != CANDIDATE_VERSION:
        raise RuntimeError("activity package must reference candidate.3")
    return package


def shared_question_requirement_ids() -> Dict[str, List[str]]:
    """Independently scored generic DNSH and MSS IDs from the shared framework."""
    shared = load_shared_framework()
    dnsh = [
        row["requirement_id"]
        for row in question_requirements(shared.get("generic_dnsh", {}).get("requirements") or [])
    ]
    mss = [
        row["requirement_id"]
        for row in question_requirements(shared.get("entity_level_mss", {}).get("requirements") or [])
    ]
    return {"generic_dnsh": dnsh, "mss": mss}


def question_requirements(branch_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Independently scored questions only (not headings, N.A., absorbed fragments).

    Allowlisted numeric pilots remain scored even when a prior structural pass
    demoted counts_as_question on the historical fragment record.
    """
    scored = []
    for row in branch_rows:
        mode = row.get("evaluation_mode")
        is_pilot = bool(row.get("pilot_id") or mode == "provisionally_automatically_evaluable")
        # Incorrect fragment joins must not hide numeric pilots / evaluable criteria.
        if row.get("absorbed_into") and not is_pilot:
            continue
        if mode in {
            "non_question",
            "structural_parent_or_fragment",
            "compound_parent",
            "branch_applicability_selector",
        }:
            continue
        if row.get("counts_as_question") or is_pilot:
            scored.append(row)
    return scored


def validate_package_coverage(activity_code: str) -> Dict[str, Any]:
    """Mandatory coverage check — blocked/incomplete rows must remain visible."""
    package = load_activity_package(activity_code)
    shared = load_shared_framework()
    issues: List[str] = []
    mandatory_blocked: List[str] = []
    for branch_name, branch in (package.get("branches") or {}).items():
        for row in branch.get("requirements") or []:
            if row.get("blocked") and row.get("obligation") == "mandatory":
                mandatory_blocked.append(row["requirement_id"])
            if (
                row.get("obligation") == "mandatory"
                and row.get("counts_as_question") is False
                and row.get("blocked")
            ):
                issues.append(f"{branch_name}:{row['requirement_id']}:blocked_non_question")
    shared_ok = bool((shared.get("validation") or {}).get("pass"))
    if not shared_ok:
        issues.append("shared_framework_validation_failed")
    # Blocked mandatory rows are retained visibly; coverage still "passes" when shared OK.
    return {
        "pass": shared_ok,
        "shared_ok": shared_ok,
        "issues": issues,
        "mandatory_blocked_retained": mandatory_blocked,
    }
