"""
GHG Protocol Scope 3 Chapters 8 & 13 — leased-asset eligibility screening.

Lease type alone never decides the category. Classification uses reporting role,
organizational consolidation approach, who holds operational control of the
asset, and whether emissions are already in the company's Scope 1 or 2.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

CATEGORY_8 = "upstream_leased_assets"
CATEGORY_13 = "downstream_leased_assets"

ROLES = {"lessee", "lessor"}
CONSOLIDATION = {"operational_control", "financial_control", "equity_share"}
CONTROL_HOLDERS = {"reporting_company", "other_party", "shared_or_unclear"}
ALREADY_FLAGS = {"yes", "no", "unknown"}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().split())


def _norm(value: Any) -> str:
    return _text(value).lower().replace("-", "_").replace(" ", "_")


def normalize_role(value: Any) -> Optional[str]:
    key = _norm(value)
    if key in ROLES:
        return key
    return None


def normalize_consolidation(value: Any) -> Optional[str]:
    key = _norm(value)
    aliases = {
        "operational_control": "operational_control",
        "operational": "operational_control",
        "financial_control": "financial_control",
        "financial": "financial_control",
        "equity_share": "equity_share",
        "equity": "equity_share",
    }
    return aliases.get(key)


def normalize_control_holder(value: Any) -> Optional[str]:
    """
    Who holds operational control of the asset for consolidation screening.

    Role words (lessee/lessor) are intentionally not accepted here: they collide
    with reporting_role and would mis-classify Scope 1/2 vs Category 8/13.
    """
    key = _norm(value)
    aliases = {
        "reporting_company": "reporting_company",
        "reporting": "reporting_company",
        "company": "reporting_company",
        "other_party": "other_party",
        "other": "other_party",
        "counterparty": "other_party",
        "shared_or_unclear": "shared_or_unclear",
        "shared": "shared_or_unclear",
        "unclear": "shared_or_unclear",
        "unknown": "shared_or_unclear",
    }
    return aliases.get(key)


def normalize_already_in_scope12(value: Any) -> Optional[str]:
    key = _norm(value)
    if key in {"yes", "true", "1"}:
        return "yes"
    if key in {"no", "false", "0"}:
        return "no"
    if key in {"unknown", "unsure", "unclear"}:
        return "unknown"
    return None


def expected_category_for_role(role: str) -> str:
    return CATEGORY_8 if role == "lessee" else CATEGORY_13


def screen_leased_asset_eligibility(
    *,
    category: str,
    reporting_role: Any,
    consolidation_approach: Any,
    asset_control_holder: Any,
    already_in_scope_1_or_2: Any,
    lease_type: Any = None,
) -> Dict[str, Any]:
    """
    Return eligibility for verified Category 8 or 13 saving.

    outcomes:
      eligible | scope_1_or_2 | needs_review | role_mismatch | ineligible
    """
    cat = _norm(category).replace("category_", "")
    if cat in {"8", "upstream", "upstream_leased", "upstream_leased_assets"}:
        target = CATEGORY_8
    elif cat in {"13", "downstream", "downstream_leased", "downstream_leased_assets"}:
        target = CATEGORY_13
    else:
        return {
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "ineligible",
            "error": "category must be upstream_leased_assets (8) or downstream_leased_assets (13)",
        }

    role = normalize_role(reporting_role)
    consolidation = normalize_consolidation(consolidation_approach)
    control = normalize_control_holder(asset_control_holder)
    already = normalize_already_in_scope12(already_in_scope_1_or_2)
    lease = _text(lease_type) or None

    missing = []
    if role is None:
        missing.append("reporting_role (lessee|lessor)")
    if consolidation is None:
        missing.append("consolidation_approach (operational_control|financial_control|equity_share)")
    if control is None:
        missing.append("asset_control_holder (reporting_company|other_party|shared_or_unclear)")
    if already is None:
        missing.append("already_in_scope_1_or_2 (yes|no|unknown)")
    if missing:
        return {
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "needs_review",
            "error": "Accounting-boundary screening incomplete: " + ", ".join(missing),
            "missing_fields": missing,
            "lease_type_noted": lease,
            "note": "Lease type alone does not determine Scope 3 category.",
        }

    assert role and consolidation and control and already

    base = {
        "ok": True,
        "category": target,
        "ghg_number": 8 if target == CATEGORY_8 else 13,
        "reporting_role": role,
        "consolidation_approach": consolidation,
        "asset_control_holder": control,
        "already_in_scope_1_or_2": already,
        "lease_type": lease,
        "note": "Lease type alone does not determine Scope 3 category.",
    }

    # Role must match chapter: Cat 8 = lessee, Cat 13 = lessor.
    expected = expected_category_for_role(role)
    if expected != target:
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "role_mismatch",
            "error": (
                f"Reporting role '{role}' maps to {expected.replace('_', ' ')} "
                f"(GHG Protocol), not {target.replace('_', ' ')}. "
                "Correct the category or the role before verified saving."
            ),
        }

    if already == "yes":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "scope_1_or_2",
            "error": (
                "Emissions from this asset are already included in the reporting company's "
                "Scope 1 or Scope 2. They must not be counted again in Category 8 or 13."
            ),
        }

    if already == "unknown":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "needs_review",
            "error": (
                "Whether this asset is already in Scope 1/2 is unknown. "
                "Verified Category 8/13 saving is blocked until that is established."
            ),
        }

    # Under operational/financial control, assets controlled by the reporting company
    # belong in Scope 1/2, not Cat 8/13.
    if control == "reporting_company" and consolidation in {
        "operational_control",
        "financial_control",
    }:
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "scope_1_or_2",
            "error": (
                f"Under {consolidation.replace('_', ' ')}, the reporting company holds "
                "operational control of the asset, so emissions belong in Scope 1/2 "
                "rather than Category 8/13."
            ),
        }

    if control == "shared_or_unclear":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "needs_review",
            "error": (
                "Asset operational control is shared or unclear. "
                "Classification cannot be established safely for verified saving."
            ),
        }

    if consolidation == "equity_share" and control != "other_party":
        return {
            **base,
            "ok": False,
            "eligible": False,
            "save_allowed": False,
            "outcome": "needs_review",
            "error": (
                "Equity-share leased assets require a clear determination that the "
                "reporting company does not already consolidate the asset in Scope 1/2."
            ),
        }

    # Eligible: other party holds control; not already in S1/S2; role matches category.
    return {
        **base,
        "eligible": True,
        "save_allowed": True,
        "outcome": "eligible",
        "error": None,
        "explanation": (
            f"Eligible for GHG Protocol Category {8 if target == CATEGORY_8 else 13}: "
            f"reporting company is {role}; asset control held by other party; "
            "emissions not already in Scope 1/2."
        ),
    }
