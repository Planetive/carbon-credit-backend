"""Conservative financing-instrument mapping for PCAF facility binding.

Listed and unlisted equity formula keys are the PCAF corporate-finance formulae
used by both business loans and corporate bonds. They are checked separately
from debt asset-class markers. An equity investment uses those formulae with an
outstanding equity holding; a term loan uses the same formula keys with a loan
outstanding. The shared formula name does not make the two amount bases equal.
"""

from __future__ import annotations

from typing import Optional

INSTRUMENT_ASSET_CLASSES = {
    "term_loan": {"business-loan", "commercial-real-estate", "sovereign-debt"},
    "revolving_credit": {"business-loan"},
    "working_capital": {"business-loan"},
    "project_finance": {"project-finance"},
    "mortgage": {"mortgage"},
    "vehicle_finance": {"motor-vehicle-loan"},
    "bond": {"corporate-bond", "sovereign-debt"},
    "equity_investment": {"corporate-bond"},
    "other_debt": {"business-loan", "commercial-real-estate", "sovereign-debt", "corporate-bond"},
    "other": set(),
}

CORPORATE_FINANCE_ASSET_CLASSES = {"business-loan", "corporate-bond"}


def formula_uses_equity_holding(formula_id: Optional[str]) -> bool:
    key = (formula_id or "").strip().lower()
    return "listed-equity" in key or "unlisted-equity" in key


def asset_classes_for_formula(formula_id: Optional[str]) -> set[str]:
    key = (formula_id or "").strip().lower()
    if not key:
        return set()
    if formula_uses_equity_holding(key):
        return set(CORPORATE_FINANCE_ASSET_CLASSES)
    if "corporate-bond" in key:
        return {"corporate-bond"}
    matched = set()
    for asset_class in (
        "business-loan",
        "project-finance",
        "mortgage",
        "sovereign-debt",
        "motor-vehicle-loan",
        "commercial-real-estate",
    ):
        if asset_class in key:
            matched.add(asset_class)
    return matched


def asset_class_for_formula(formula_id: Optional[str]) -> Optional[str]:
    classes = asset_classes_for_formula(formula_id)
    if not classes:
        return None
    if classes == CORPORATE_FINANCE_ASSET_CLASSES:
        return "corporate-bond"
    return sorted(classes)[0]


def _allowed_asset_classes(
    instrument: str,
    counterparty_type: Optional[str],
) -> set[str]:
    allowed = set(INSTRUMENT_ASSET_CLASSES.get(instrument, set()))
    sovereign = (counterparty_type or "").strip().lower() == "sovereign"
    if instrument == "bond" and not sovereign:
        allowed.discard("sovereign-debt")
    if sovereign:
        allowed &= {"sovereign-debt", "business-loan"}
    return allowed


def instrument_supports_formula(
    instrument_type: Optional[str],
    formula_id: Optional[str],
    counterparty_type: Optional[str] = None,
) -> bool:
    instrument = (instrument_type or "").strip()
    formula_classes = asset_classes_for_formula(formula_id)
    if not instrument or not formula_classes:
        return False
    allowed = _allowed_asset_classes(instrument, counterparty_type)
    if instrument == "equity_investment":
        return formula_uses_equity_holding(formula_id) and "corporate-bond" in formula_classes
    if formula_uses_equity_holding(formula_id):
        return bool(allowed & CORPORATE_FINANCE_ASSET_CLASSES)
    return bool(allowed & formula_classes)
