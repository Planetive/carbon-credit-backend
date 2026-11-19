"""
PCAF 2025 Part A §5.8 SSP preview calculation engine (Phase 6C.1).

Formulas locked in PHASE_6C0B. Preview only — never reportable, never writes
app.financed_emissions. Absolute underlying emissions come from ssp_underlying;
CAF/LAF/TAF/IAF are applied here so attribution is never double-counted.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .ssp_models import SSP_METHODOLOGY_VERSION
from .ssp_underlying import absolute_emissions_for_collateral

# First-release supported structure types (eligibility may list more).
SUPPORTED_STRUCTURE_TYPES = frozenset(
    {
        "rmbs",
        "cmbs",
        "auto-abs",
        "clo-cdo",
        "true-sale-abs",
        "untranched",
        "mortgage-covered-bond",
        "cre-covered-bond",
        "private-abs",
        "synthetic",
        "warehouse",
        "",  # allow blank if eligibility already passed SSP outcome
    }
)

BLOCKED_STRUCTURE_TYPES = frozenset(
    {
        "master-trust",  # complex re-lever deferred
        "whole-loan",  # boundary unresolved
    }
)

RE_TYPES = frozenset({"mortgage", "commercial-real-estate"})
MOTOR_TYPES = frozenset({"motor-vehicle-loan", "other-hard-asset"})
BUSINESS_TYPES = frozenset({"business-loan", "unlisted-equity"})
LISTED_TYPES = frozenset({"corporate-bond", "listed-equity"})


class SspCalcError(Exception):
    def __init__(self, code: str, message: str, *, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _pick(data: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if isinstance(data, dict) and key in data and data[key] is not None:
            return data[key]
    return default


def _round(value: Optional[float], ndigits: int = 8) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), ndigits)


def compute_caf(
    *,
    collateral_type: str,
    loan_coa: Optional[float],
    loan_ooa: Optional[float],
    avo: Optional[float],
    uav: Optional[float],
    equity_plus_debt: Optional[float],
    evic: Optional[float],
) -> Dict[str, Any]:
    """Table 5.8-2 CAF with min(1, ·) and fallback priority."""
    ctype = _text(collateral_type)
    if ctype in RE_TYPES or ctype in MOTOR_TYPES:
        pairs = [
            ("coa_avo", loan_coa, avo),
            ("ooa_avo", loan_ooa, avo),
            ("coa_uav", loan_coa, uav),
            ("ooa_uav", loan_ooa, uav),
        ]
    elif ctype in BUSINESS_TYPES:
        pairs = [
            ("coa_equity_debt", loan_coa, equity_plus_debt),
            ("ooa_equity_debt", loan_ooa, equity_plus_debt),
        ]
    elif ctype in LISTED_TYPES:
        pairs = [
            ("coa_evic", loan_coa, evic),
            ("ooa_evic", loan_ooa, evic),
        ]
    else:
        return {
            "status": "unsupported",
            "code": "unsupported_caf_type",
            "caf": None,
            "caf_basis": None,
            "message": f"No CAF mapping for collateral type '{ctype}'.",
        }

    for basis, num, den in pairs:
        if num is None or den is None:
            continue
        if den <= 0:
            return {
                "status": "error",
                "code": "zero_denominator",
                "caf": None,
                "caf_basis": basis,
                "message": f"CAF denominator must be > 0 (basis={basis}).",
            }
        if num < 0:
            return {
                "status": "error",
                "code": "negative_numerator",
                "caf": None,
                "caf_basis": basis,
                "message": f"CAF numerator must be >= 0 (basis={basis}).",
            }
        raw = num / den
        return {
            "status": "complete",
            "code": None,
            "caf": min(1.0, raw),
            "caf_raw": raw,
            "caf_capped": raw > 1.0,
            "caf_basis": basis,
            "numerator": num,
            "denominator": den,
            "message": None,
        }

    return {
        "status": "incomplete",
        "code": "missing_caf_inputs",
        "caf": None,
        "caf_basis": None,
        "message": "CAF needs loan COA/OOA and the class denominator (AVO/UAV/Equity+Debt/EVIC).",
    }


def _company_denoms(class_inputs: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    form = class_inputs.get("formData") or class_inputs.get("form_data") or {}
    if not isinstance(form, dict):
        form = {}
    equity = _num(_pick(form, "totalEquity", "total_equity"))
    debt = _num(_pick(form, "totalDebt", "total_debt"))
    equity_debt = None
    if equity is not None or debt is not None:
        equity_debt = (equity or 0.0) + (debt or 0.0)

    share_price = _num(_pick(form, "sharePrice", "share_price"))
    shares = _num(_pick(form, "outstandingShares", "outstanding_shares"))
    minority = _num(_pick(form, "minorityInterest", "minority_interest")) or 0.0
    preferred = _num(_pick(form, "preferredStock", "preferred_stock")) or 0.0
    total_debt = _num(_pick(form, "totalDebt", "total_debt")) or 0.0
    evic = None
    if share_price is not None and shares is not None:
        evic = share_price * shares + total_debt + minority + preferred
    elif _num(_pick(form, "evic", "EVIC")) is not None:
        evic = _num(_pick(form, "evic", "EVIC"))
    return equity_debt, evic


def _loan_pool_membership(
    pools: Sequence[Dict[str, Any]],
) -> Dict[str, List[Tuple[str, Optional[float]]]]:
    """loan_id -> [(pool_id, amount_in_pool), ...]"""
    membership: Dict[str, List[Tuple[str, Optional[float]]]] = {}
    for pool in pools:
        pid = _text(_pick(pool, "poolId", "pool_id"))
        allocations = _pick(pool, "loanAllocations", "loan_allocations", default=None)
        if isinstance(allocations, list) and allocations:
            for row in allocations:
                if not isinstance(row, dict):
                    continue
                lid = _text(_pick(row, "loanId", "loan_id"))
                amt = _num(_pick(row, "amountInPool", "amount_in_pool"))
                if lid:
                    membership.setdefault(lid, []).append((pid, amt))
            continue
        for lid in _pick(pool, "loanIds", "loan_ids", default=[]) or []:
            membership.setdefault(_text(lid), []).append((pid, None))
    return membership


def resolve_laf(
    *,
    loan_id: str,
    loan_coa: Optional[float],
    pool_id: str,
    membership: Dict[str, List[Tuple[str, Optional[float]]]],
) -> Dict[str, Any]:
    entries = membership.get(loan_id) or []
    in_pool = [e for e in entries if e[0] == pool_id]
    if not in_pool:
        return {
            "status": "error",
            "code": "loan_not_in_pool",
            "laf": None,
            "message": f"Loan {loan_id} is not linked to pool {pool_id}.",
        }
    amount = in_pool[0][1]
    if amount is None:
        # Exclusive single-pool membership → treat full loan COA as in-pool (explicit exclusive link).
        if len(entries) == 1 and loan_coa is not None and loan_coa >= 0:
            amount = loan_coa
            inferred = True
        else:
            return {
                "status": "incomplete",
                "code": "missing_laf_amount",
                "laf": None,
                "message": (
                    f"Loan {loan_id}: amountInPool is required when the loan is in multiple pools "
                    "or loan COA is missing."
                ),
            }
    else:
        inferred = False

    if loan_coa is None or loan_coa <= 0:
        return {
            "status": "error",
            "code": "zero_denominator",
            "laf": None,
            "message": f"Loan {loan_id}: total loan COA must be > 0 for LAF.",
        }
    if amount < 0:
        return {
            "status": "error",
            "code": "negative_laf_amount",
            "laf": None,
            "message": f"Loan {loan_id}: amountInPool cannot be negative.",
        }
    if amount - loan_coa > 1e-9:
        return {
            "status": "error",
            "code": "laf_exceeds_loan",
            "laf": None,
            "message": f"Loan {loan_id}: amountInPool cannot exceed loan COA.",
        }
    return {
        "status": "complete",
        "laf": amount / loan_coa,
        "amount_in_pool": amount,
        "loan_coa": loan_coa,
        "inferred_full_allocation": inferred,
        "code": None,
        "message": None,
    }


def calculate_ssp_draft(
    draft: Dict[str, Any],
    *,
    holding_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Pure preview calculation over an SspDraft-shaped dict.

    Returns status complete|incomplete|unsupported|error with layer results.
    Never fabricates zero FE for missing inputs.
    """
    notes: List[str] = []
    warnings: List[str] = []
    deal = draft.get("deal") if isinstance(draft.get("deal"), dict) else {}
    eligibility = draft.get("eligibility") if isinstance(draft.get("eligibility"), dict) else {}
    emissions_path = _text(_pick(draft, "emissionsPath", "emissions_path") or _pick(deal, "emissionsPath"))
    structure_type = _text(_pick(deal, "structureType", "structure_type"))
    has_pop = _text(_pick(deal, "hasPoolOfPools", "has_pool_of_pools") or _pick(eligibility, "hasPoolOfPools"))
    has_tranches = _text(_pick(deal, "hasTranches", "has_tranches") or _pick(eligibility, "hasTranches"))
    pools_linked = _text(
        _pick(deal, "poolsLinkedToSpecificTranches") or _pick(eligibility, "poolsLinkedToSpecificTranches")
    )

    result: Dict[str, Any] = {
        "status": "incomplete",
        "code": None,
        "message": None,
        "methodology_version": SSP_METHODOLOGY_VERSION,
        "pcaf_ref": "PCAF 2025 Part A §5.8 / Tables 5.8-2 & 5.8-3",
        "formula_id": "ssp-lookthrough" if emissions_path != "reported_pool" else "ssp-reported-pool",
        "formula_name": "SSP preview (Phase 6C.3)",
        "emissions_path": emissions_path or None,
        "structure_type": structure_type or None,
        "emissions_unit": "tCO2e",
        "is_reportable": False,
        "include_in_portfolio": False,
        "financed_emissions": None,
        "scope_breakdown": {"scope1": None, "scope2": None, "scope3": None},
        "data_quality_score": None,
        "collateral": [],
        "loans": [],
        "pools": [],
        "tranches": [],
        "holdings": [],
        "notes": notes,
        "warnings": warnings,
        "provenance": {
            "phase": "6C.3",
            "preview": True,
            "reportable": False,
            "engine": "ssp_calc.calculate_ssp_draft",
        },
    }

    # --- Eligibility / structure gates ---
    if structure_type in BLOCKED_STRUCTURE_TYPES:
        return _fail(result, "unsupported", "unsupported_structure", f"Structure '{structure_type}' is deferred.")

    if structure_type and structure_type not in SUPPORTED_STRUCTURE_TYPES:
        return _fail(
            result,
            "unsupported",
            "unsupported_structure",
            f"Structure '{structure_type}' is not enabled for Phase 6C.3 preview calculate.",
        )

    if emissions_path not in ("lookthrough", "reported_pool"):
        return _fail(
            result,
            "incomplete",
            "missing_emissions_path",
            "Select look-through or reported-pool emissions path (mutually exclusive).",
        )

    from .ssp_calc_engine import (
        apply_tranche_attribution,
        build_loan_results,
        compute_pop_fe,
        validate_cross_pool_laf,
        _compute_pool_lookthrough,
        _compute_pool_reported,
    )

    collateral_rows = [c for c in (draft.get("collateral") or []) if isinstance(c, dict)]
    loan_rows = [ln for ln in (draft.get("loans") or []) if isinstance(ln, dict)]
    pool_rows = [p for p in (draft.get("pools") or []) if isinstance(p, dict)]
    tranche_rows = [t for t in (draft.get("tranches") or []) if isinstance(t, dict)]
    holding_rows = [h for h in (draft.get("holdings") or []) if isinstance(h, dict)]
    pop = draft.get("poolOfPools") or draft.get("pool_of_pools")
    if has_pop == "yes" and not (isinstance(pop, dict) and pop):
        return _fail(
            result,
            "incomplete",
            "missing_pool_of_pools",
            "hasPoolOfPools=yes requires a poolOfPools object with member pools.",
        )

    if not pool_rows:
        return _fail(result, "incomplete", "missing_pools", "Add at least one collateral pool.")

    membership = _loan_pool_membership(pool_rows)
    for lid, entries in membership.items():
        pool_ids = [e[0] for e in entries]
        if len(pool_ids) != len(set(pool_ids)):
            return _fail(result, "error", "duplicate_relationship", f"Duplicate loan↔pool link for {lid}.")

    collateral_results: List[Dict[str, Any]] = []
    loan_results: List[Dict[str, Any]] = []
    loan_fe_by_id: Dict[str, Dict[str, Any]] = {}
    pool_results: List[Dict[str, Any]] = []

    if emissions_path == "lookthrough":
        built = build_loan_results(
            collateral_rows=collateral_rows, loan_rows=loan_rows, result=result
        )
        if built.get("status") != "complete":
            return built
        collateral_results = built["collateral_results"]
        loan_results = built["loan_results"]
        loan_fe_by_id = built["loan_fe_by_id"]
        cross = validate_cross_pool_laf(
            membership,
            {lid: r.get("current_outstanding_amount") for lid, r in loan_fe_by_id.items()},
        )
        if cross:
            result["collateral"] = collateral_results
            result["loans"] = loan_results
            return _fail(result, cross["status"], cross["code"], cross["message"])
        for pool in pool_rows:
            reported_total = _num(_pick(pool, "reportedEmissionsTotal", "reported_emissions_total"))
            if reported_total is not None:
                warnings.append(
                    f"Pool {_text(_pick(pool, 'poolId', 'pool_id'))}: reportedEmissionsTotal ignored on look-through."
                )
            pool_res = _compute_pool_lookthrough(
                pool=pool, loan_fe_by_id=loan_fe_by_id, membership=membership, notes=notes
            )
            if pool_res.get("status") != "complete":
                result["collateral"] = collateral_results
                result["loans"] = loan_results
                result["pools"] = pool_results
                return _fail(
                    result,
                    pool_res.get("status") or "incomplete",
                    pool_res.get("code") or "pool_error",
                    pool_res.get("message") or "Pool calculation failed.",
                    extra={"pool": pool_res},
                )
            pool_results.append(pool_res)
    else:
        for pool in pool_rows:
            pool_res = _compute_pool_reported(pool)
            if pool_res.get("status") != "complete":
                result["pools"] = pool_results
                return _fail(
                    result,
                    pool_res.get("status") or "incomplete",
                    pool_res.get("code") or "pool_error",
                    pool_res.get("message") or "Reported pool incomplete.",
                )
            pool_results.append(pool_res)
        notes.append("Reported-pool path: issuer/servicer pool FE used; look-through not applied.")

    pop_result = None
    if isinstance(pop, dict) and pop and (has_pop == "yes" or _pick(pop, "poolIds", "pool_ids")):
        pop_result = compute_pop_fe(pop=pop, pool_results=pool_results, notes=notes, warnings=warnings)
        if pop_result.get("status") != "complete":
            result["collateral"] = collateral_results
            result["loans"] = loan_results
            result["pools"] = pool_results
            return _fail(
                result,
                pop_result.get("status") or "incomplete",
                pop_result.get("code") or "pop_error",
                pop_result.get("message") or "Pool-of-pools calculation failed.",
                extra={"pool_of_pools": pop_result},
            )
        deal_pool_fe = float(pop_result["financed_emissions_tco2e"])
        deal_scope = {
            "scope1": pop_result.get("scope1_tco2e"),
            "scope2": pop_result.get("scope2_tco2e"),
            "scope3": pop_result.get("scope3_tco2e"),
        }
        dq_deal = pop_result.get("data_quality_score")
    else:
        deal_pool_fe = sum(float(p["financed_emissions_tco2e"]) for p in pool_results)
        # Scope sum across pools
        s1 = s2 = s3 = 0.0
        has_s3 = False
        for p in pool_results:
            s1 += float(p.get("scope1_tco2e") or 0.0)
            s2 += float(p.get("scope2_tco2e") or 0.0)
            if p.get("scope3_tco2e") is not None:
                has_s3 = True
                s3 += float(p["scope3_tco2e"])
        deal_scope = {
            "scope1": _round(s1) if any(p.get("scope1_tco2e") is not None for p in pool_results) else None,
            "scope2": _round(s2) if any(p.get("scope2_tco2e") is not None for p in pool_results) else None,
            "scope3": _round(s3) if has_s3 else None,
        }
        dq_pairs = [
            (float(p.get("pool_coa") or 0) or 1.0, float(p["data_quality_score"]))
            for p in pool_results
            if p.get("data_quality_score") is not None
        ]
        dq_deal = _coa_weighted(dq_pairs)

    untranched = has_tranches == "no" or (has_tranches != "yes" and not tranche_rows)
    pools_linked_eff = pools_linked
    if untranched:
        hold_sum = sum(
            _num(_pick(h, "bankOutstandingInvestment", "bank_outstanding_investment")) or 0.0
            for h in holding_rows
        )
        if hold_sum > 0:
            tranche_rows = [
                {
                    "trancheId": "__untranched__",
                    "name": "Untranched",
                    "currentOutstandingAmount": hold_sum,
                    "linkedPoolIds": [p["pool_id"] for p in pool_results],
                }
            ]
            notes.append("Untranched: synthetic TAF=1 using Σ holding investment as Deal COA.")
            pools_linked_eff = "no"
            untranched_for_taf = False
        else:
            untranched_for_taf = True
    else:
        untranched_for_taf = False

    tranche_out = apply_tranche_attribution(
        pool_results=pool_results,
        deal_pool_fe=deal_pool_fe,
        deal_scope=deal_scope,
        tranche_rows=tranche_rows,
        pools_linked=pools_linked_eff,
        untranched=untranched_for_taf,
        result=result,
        notes=notes,
        warnings=warnings,
    )
    if tranche_out.get("status") != "complete":
        result["collateral"] = collateral_results
        result["loans"] = loan_results
        result["pools"] = pool_results
        if pop_result:
            result["pool_of_pools"] = pop_result
        return tranche_out

    tranche_results = tranche_out["tranche_results"]
    deal_coa = tranche_out["deal_coa"]
    tranche_by_id = {t["tranche_id"]: t for t in tranche_results}

    # --- Holdings / IAF ---
    if not holding_rows:
        result["collateral"] = collateral_results
        result["loans"] = loan_results
        result["pools"] = pool_results
        if pop_result:
            result["pool_of_pools"] = pop_result
        result["tranches"] = tranche_results
        return _fail(result, "incomplete", "missing_holding", "At least one bank holding is required.")

    holding_results = []
    target_holdings = holding_rows
    if holding_id:
        target_holdings = [
            h
            for h in holding_rows
            if _text(_pick(h, "holdingId", "holding_id")) == holding_id
            or _text(_pick(h, "financingInstanceId", "financing_instance_id")) == holding_id
        ]
        if not target_holdings:
            return _fail(result, "error", "holding_not_found", f"Holding '{holding_id}' not found in draft.")

    for holding in target_holdings:
        hid = _text(_pick(holding, "holdingId", "holding_id"))
        inv = _num(_pick(holding, "bankOutstandingInvestment", "bank_outstanding_investment"))
        if inv is None or inv < 0:
            return _fail(
                result,
                "incomplete",
                "missing_investment",
                f"Holding {hid} needs bankOutstandingInvestment >= 0.",
            )
        tid = _text(_pick(holding, "trancheId", "tranche_id"))
        if untranched or tid in ("", "__untranched__"):
            tid = tranche_results[0]["tranche_id"]
        tr = tranche_by_id.get(tid)
        if not tr:
            return _fail(result, "error", "unknown_association", f"Holding {hid} references missing tranche {tid}.")
        tcoa = float(tr["tranche_coa"])
        if tcoa <= 0:
            return _fail(result, "error", "zero_denominator", f"Tranche {tid} COA must be > 0 for IAF.")
        if inv - tcoa > 1e-9:
            warnings.append(f"Holding {hid} investment exceeds tranche COA — IAF will exceed 1.")
        iaf = inv / tcoa
        fe = iaf * float(tr["financed_emissions_tco2e"])
        holding_results.append(
            {
                "holding_id": hid,
                "tranche_id": tid,
                "status": "complete",
                "iaf": _round(iaf),
                "investment_coa": inv,
                "tranche_coa": tcoa,
                "financed_emissions_tco2e": _round(fe),
                "scope1_tco2e": _round(float(tr["scope1_tco2e"]) * iaf) if tr.get("scope1_tco2e") is not None else None,
                "scope2_tco2e": _round(float(tr["scope2_tco2e"]) * iaf) if tr.get("scope2_tco2e") is not None else None,
                "scope3_tco2e": _round(float(tr["scope3_tco2e"]) * iaf) if tr.get("scope3_tco2e") is not None else None,
            }
        )

    primary = holding_results[0]
    out = {
        "status": "complete",
        "code": None,
        "message": None,
        "financed_emissions": primary["financed_emissions_tco2e"],
        "scope_breakdown": {
            "scope1": primary.get("scope1_tco2e"),
            "scope2": primary.get("scope2_tco2e"),
            "scope3": primary.get("scope3_tco2e"),
        },
        "data_quality_score": dq_deal,
        "iaf": primary.get("iaf"),
        "taf": tranche_by_id[primary["tranche_id"]].get("taf"),
        "collateral": collateral_results,
        "loans": loan_results,
        "pools": pool_results,
        "tranches": tranche_results,
        "holdings": holding_results,
        "deal_coa": deal_coa,
        "pool_financed_emissions": _round(deal_pool_fe),
    }
    if pop_result:
        out["pool_of_pools"] = pop_result
    result.update(out)
    return result


def _coa_weighted(pairs: List[Tuple[float, float]]) -> Optional[float]:
    """COA-weighted DQ only — no equal-weight fallback."""
    total_w = sum(w for w, _ in pairs if w and w > 0)
    if total_w <= 0:
        return None
    return round(sum(w * score for w, score in pairs if w and w > 0) / total_w, 4)


def _fail(
    result: Dict[str, Any],
    status: str,
    code: str,
    message: str,
    *,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    result["status"] = status
    result["code"] = code
    result["message"] = message
    result["financed_emissions"] = None
    if extra:
        result["error_details"] = extra
    return result
