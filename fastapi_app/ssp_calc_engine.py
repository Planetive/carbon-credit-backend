"""
Phase 6C.3 — multi-pool / tranche-specific / PoP layers for SSP preview.

Used by ssp_calc.calculate_ssp_draft. Preview only — never reportable.
PoP uses literal PCAF Table 5.8-3 composition weights (6C.0B lock).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .ssp_calc import (
    _coa_weighted,
    _company_denoms,
    _fail,
    _loan_pool_membership,
    _num,
    _pick,
    _round,
    _text,
    compute_caf,
    resolve_laf,
)
from .ssp_underlying import absolute_emissions_for_collateral


def validate_cross_pool_laf(
    membership: Dict[str, List[Tuple[str, Optional[float]]]],
    loan_coa_by_id: Dict[str, Optional[float]],
) -> Optional[Dict[str, Any]]:
    """Σ amount_in_pool across pools must not exceed loan COA."""
    for lid, entries in membership.items():
        loan_coa = loan_coa_by_id.get(lid)
        if loan_coa is None:
            continue
        total = 0.0
        for _pid, amt in entries:
            if amt is None:
                if len(entries) == 1:
                    total += float(loan_coa)
                else:
                    return {
                        "status": "incomplete",
                        "code": "missing_laf_amount",
                        "message": (
                            f"Loan {lid}: amountInPool is required when the loan is in multiple pools."
                        ),
                    }
            else:
                total += float(amt)
        if total - float(loan_coa) > 1e-9:
            return {
                "status": "error",
                "code": "laf_sum_exceeds_loan",
                "message": (
                    f"Loan {lid}: sum of amountInPool across pools ({total}) exceeds loan COA ({loan_coa})."
                ),
            }
    return None


def _pool_coa_estimate(pool: Dict[str, Any], loan_fe_by_id: Dict[str, Dict[str, Any]], membership) -> Optional[float]:
    explicit = _num(_pick(pool, "poolCurrentOutstandingAmount", "pool_current_outstanding_amount"))
    if explicit is not None and explicit > 0:
        return explicit
    pid = _text(_pick(pool, "poolId", "pool_id"))
    total = 0.0
    found = False
    for lid, entries in membership.items():
        for ep, amt in entries:
            if ep != pid:
                continue
            found = True
            if amt is not None:
                total += float(amt)
            else:
                coa = loan_fe_by_id.get(lid, {}).get("current_outstanding_amount")
                if coa:
                    total += float(coa)
    return total if found and total > 0 else None


def _compute_pool_lookthrough(
    *,
    pool: Dict[str, Any],
    loan_fe_by_id: Dict[str, Dict[str, Any]],
    membership: Dict[str, List[Tuple[str, Optional[float]]]],
    notes: List[str],
) -> Dict[str, Any]:
    pool_id = _text(_pick(pool, "poolId", "pool_id"))
    linked = list(
        dict.fromkeys(
            [_text(x) for x in (_pick(pool, "loanIds", "loan_ids", default=[]) or [])]
            + [lid for lid, entries in membership.items() if any(e[0] == pool_id for e in entries)]
        )
    )
    if not linked:
        return {
            "status": "incomplete",
            "code": "pool_missing_loans",
            "message": f"Pool {pool_id} has no linked loans.",
            "pool_id": pool_id,
        }
    pool_fe = pool_s1 = pool_s2 = pool_s3 = 0.0
    pool_has_s3 = False
    laf_rows: List[Dict[str, Any]] = []
    dq_weights: List[Tuple[float, float]] = []
    for lid in linked:
        loan_res = loan_fe_by_id.get(lid)
        if not loan_res:
            return {
                "status": "error",
                "code": "unknown_association",
                "message": f"Pool {pool_id} references missing loan {lid}.",
                "pool_id": pool_id,
            }
        laf_res = resolve_laf(
            loan_id=lid,
            loan_coa=loan_res.get("current_outstanding_amount"),
            pool_id=pool_id,
            membership=membership,
        )
        if laf_res["status"] != "complete":
            return {
                "status": laf_res["status"],
                "code": laf_res.get("code") or "laf_error",
                "message": laf_res.get("message") or "LAF failed.",
                "pool_id": pool_id,
                "laf": laf_res,
            }
        if laf_res.get("inferred_full_allocation"):
            notes.append(f"LAF for {lid} in {pool_id}: full allocation inferred from exclusive membership.")
        laf = float(laf_res["laf"])
        contrib = float(loan_res["financed_emissions_tco2e"]) * laf
        pool_fe += contrib
        pool_s1 += float(loan_res.get("scope1_tco2e") or 0.0) * laf
        pool_s2 += float(loan_res.get("scope2_tco2e") or 0.0) * laf
        if loan_res.get("scope3_tco2e") is not None:
            pool_has_s3 = True
            pool_s3 += float(loan_res["scope3_tco2e"]) * laf
        laf_rows.append(
            {
                "loan_id": lid,
                "laf": _round(laf),
                "amount_in_pool": laf_res.get("amount_in_pool"),
                "contribution_tco2e": _round(contrib),
            }
        )
        dq = loan_res.get("data_quality_score")
        coa = loan_res.get("current_outstanding_amount")
        if dq is not None and coa:
            dq_weights.append((float(coa) * laf, float(dq)))
    return {
        "status": "complete",
        "pool_id": pool_id,
        "name": _text(_pick(pool, "name")),
        "path": "lookthrough",
        "financed_emissions_tco2e": _round(pool_fe),
        "scope1_tco2e": _round(pool_s1),
        "scope2_tco2e": _round(pool_s2),
        "scope3_tco2e": _round(pool_s3) if pool_has_s3 else None,
        "laf_rows": laf_rows,
        "data_quality_score": _coa_weighted(dq_weights),
        "pool_coa": _pool_coa_estimate(pool, loan_fe_by_id, membership),
    }


def _compute_pool_reported(pool: Dict[str, Any]) -> Dict[str, Any]:
    pool_id = _text(_pick(pool, "poolId", "pool_id"))
    reported_total = _num(_pick(pool, "reportedEmissionsTotal", "reported_emissions_total"))
    if reported_total is None:
        return {
            "status": "incomplete",
            "code": "missing_reported_pool_emissions",
            "message": f"Pool {pool_id}: reportedEmissionsTotal required on reported-pool path.",
            "pool_id": pool_id,
        }
    if not _text(_pick(pool, "reportedSource", "reported_source")):
        return {
            "status": "incomplete",
            "code": "missing_reported_source",
            "message": f"Pool {pool_id}: reportedSource required on reported-pool path.",
            "pool_id": pool_id,
        }
    return {
        "status": "complete",
        "pool_id": pool_id,
        "name": _text(_pick(pool, "name")),
        "path": "reported_pool",
        "financed_emissions_tco2e": _round(float(reported_total)),
        "scope1_tco2e": None,
        "scope2_tco2e": None,
        "scope3_tco2e": None,
        "reported_emissions_total": reported_total,
        "reported_source": _text(_pick(pool, "reportedSource", "reported_source")),
        "reported_period": _text(_pick(pool, "reportedEmissionsPeriod", "reported_emissions_period")),
        "data_quality_score": 2.0,
        "laf_rows": [],
        "pool_coa": _num(_pick(pool, "poolCurrentOutstandingAmount", "pool_current_outstanding_amount")),
    }


def _pop_amount_map(pop: Dict[str, Any]) -> Dict[str, Optional[float]]:
    out: Dict[str, Optional[float]] = {}
    allocations = _pick(pop, "poolAllocations", "pool_allocations", default=None)
    if isinstance(allocations, list):
        for row in allocations:
            if not isinstance(row, dict):
                continue
            pid = _text(_pick(row, "poolId", "pool_id"))
            if pid:
                out[pid] = _num(_pick(row, "amountInPop", "amount_in_pop"))
    for pid in _pick(pop, "poolIds", "pool_ids", default=[]) or []:
        out.setdefault(_text(pid), None)
    return out


def compute_pop_fe(
    *,
    pop: Dict[str, Any],
    pool_results: Sequence[Dict[str, Any]],
    notes: List[str],
    warnings: List[str],
) -> Dict[str, Any]:
    """Literal Table 5.8-3: FE_PoP = Σ (pool_COA_in_PoP / PoP_deal_COA × FE_pool)."""
    pop_coa = _num(_pick(pop, "currentOutstandingAmount", "current_outstanding_amount"))
    if pop_coa is None or pop_coa <= 0:
        return {
            "status": "incomplete",
            "code": "missing_pop_coa",
            "message": "Pool-of-pools needs currentOutstandingAmount > 0 (PoP deal COA).",
        }
    by_id = {r["pool_id"]: r for r in pool_results if r.get("status") == "complete"}
    amount_map = _pop_amount_map(pop)
    if not amount_map:
        return {
            "status": "incomplete",
            "code": "missing_pop_members",
            "message": "Pool-of-pools must list member poolIds.",
        }
    rows = []
    fe_pop = 0.0
    s1 = s2 = s3 = 0.0
    has_s3 = False
    dq_weights: List[Tuple[float, float]] = []
    for pid, amt in amount_map.items():
        pool_res = by_id.get(pid)
        if not pool_res:
            return {
                "status": "error",
                "code": "unknown_association",
                "message": f"PoP references missing or incomplete pool {pid}.",
            }
        if amt is None:
            if len(amount_map) == 1 and pool_res.get("pool_coa"):
                amt = float(pool_res["pool_coa"])
                notes.append(f"PoP amount for {pid}: inferred from exclusive member pool COA.")
            else:
                return {
                    "status": "incomplete",
                    "code": "missing_pop_amount",
                    "message": (
                        f"PoP member {pid}: amountInPop is required when multiple pools "
                        "are included or pool COA is unknown."
                    ),
                }
        if amt < 0:
            return {
                "status": "error",
                "code": "negative_pop_amount",
                "message": f"PoP member {pid}: amountInPop cannot be negative.",
            }
        weight = float(amt) / float(pop_coa)
        pool_fe = float(pool_res["financed_emissions_tco2e"])
        contrib = weight * pool_fe
        fe_pop += contrib
        if pool_res.get("scope1_tco2e") is not None:
            s1 += float(pool_res["scope1_tco2e"]) * weight
        if pool_res.get("scope2_tco2e") is not None:
            s2 += float(pool_res["scope2_tco2e"]) * weight
        if pool_res.get("scope3_tco2e") is not None:
            has_s3 = True
            s3 += float(pool_res["scope3_tco2e"]) * weight
        dq = pool_res.get("data_quality_score")
        if dq is not None and amt:
            dq_weights.append((float(amt), float(dq)))
        rows.append(
            {
                "pool_id": pid,
                "amount_in_pop": _round(float(amt)),
                "weight": _round(weight),
                "contribution_tco2e": _round(contrib),
            }
        )
    weight_sum = sum(float(r["weight"] or 0) for r in rows)
    if abs(weight_sum - 1.0) > 1e-6:
        warnings.append(
            f"PoP composition weights sum to {weight_sum:.6f} (not 1). "
            "TAF conservation uses FE_PoP (literal Table 5.8-3), not Σ absolute pool FE."
        )
    notes.append(
        "PoP equation verified from PCAF Part A 2025 Table 5.8-3 (p.124): "
        "FE_PoP = Σ (Pool COA in PoPDeal_i / PoP COA_Deal × FE_pool_i). "
        "This is a composition-weight blend (PoP deal COA denominator), not LAF-symmetric "
        "ownership share. Preview-only — not methodology-final for reportable Save "
        "(absolute multi-pool conservation intent still needs owner confirmation)."
    )
    warnings.append(
        "Pool-of-pools preview is experimental / non-reportable. "
        "Do not treat these emissions as methodology-verified for Category 15."
    )
    return {
        "status": "complete",
        "pool_of_pools_id": _text(_pick(pop, "poolOfPoolsId", "pool_of_pools_id")),
        "financed_emissions_tco2e": _round(fe_pop),
        "scope1_tco2e": _round(s1),
        "scope2_tco2e": _round(s2),
        "scope3_tco2e": _round(s3) if has_s3 else None,
        "pop_deal_coa": pop_coa,
        "member_rows": rows,
        "data_quality_score": _coa_weighted(dq_weights),
        "path": "pool_of_pools",
        "methodology_status": "experimental_equation_faithful",
        "is_methodology_verified": False,
    }


def apply_tranche_attribution(
    *,
    pool_results: Sequence[Dict[str, Any]],
    deal_pool_fe: float,
    deal_scope: Dict[str, Optional[float]],
    tranche_rows: Sequence[Dict[str, Any]],
    pools_linked: str,
    untranched: bool,
    result: Dict[str, Any],
    notes: List[str],
    warnings: List[str],
) -> Dict[str, Any]:
    """Returns dict with tranche_results, deal_coa, or a failed result via _fail."""
    pool_by_id = {r["pool_id"]: r for r in pool_results}
    usable: List[Dict[str, Any]] = []

    if untranched:
        synth_coa = deal_pool_fe  # placeholder; replaced below if holdings provide COA later
        # Prefer sum of pool COAs
        synth = 0.0
        for p in pool_results:
            if p.get("pool_coa"):
                synth += float(p["pool_coa"])
        if synth <= 0:
            synth = abs(deal_pool_fe) if deal_pool_fe else 0.0
        if synth <= 0:
            return _fail(
                result,
                "incomplete",
                "missing_untranched_deal_coa",
                "Untranched structure needs pool/holding COA to form Deal COA for TAF.",
            )
        tranche_rows = [
            {
                "trancheId": "__untranched__",
                "name": "Untranched",
                "currentOutstandingAmount": synth,
                "linkedPoolIds": [p["pool_id"] for p in pool_results],
            }
        ]
        notes.append("Untranched: synthetic TAF=1.")

    if pools_linked == "yes":
        # Per-pool attribution graphs
        tranche_fe: Dict[str, float] = {}
        tranche_s1: Dict[str, float] = {}
        tranche_s2: Dict[str, float] = {}
        tranche_s3: Dict[str, float] = {}
        tranche_has_s3: Dict[str, bool] = {}
        tranche_meta: Dict[str, Dict[str, Any]] = {}
        for tr in tranche_rows:
            tid = _text(_pick(tr, "trancheId", "tranche_id"))
            tcoa = _num(_pick(tr, "currentOutstandingAmount", "current_outstanding_amount"))
            linked = [_text(x) for x in (_pick(tr, "linkedPoolIds", "linked_pool_ids", default=[]) or [])]
            if not linked:
                return _fail(
                    result,
                    "incomplete",
                    "tranche_missing_pool_links",
                    f"Tranche {tid}: linkedPoolIds required when pools are tranche-specific.",
                )
            if tcoa is None or tcoa < 0:
                return _fail(result, "incomplete", "missing_tranche_coa", f"Tranche {tid} needs COA >= 0.")
            tranche_meta[tid] = {"coa": float(tcoa), "linked": linked}
            tranche_fe[tid] = 0.0
            tranche_s1[tid] = 0.0
            tranche_s2[tid] = 0.0
            tranche_s3[tid] = 0.0
            tranche_has_s3[tid] = False

        for pid, pool_res in pool_by_id.items():
            linked_tranches = [tid for tid, meta in tranche_meta.items() if pid in meta["linked"]]
            if not linked_tranches:
                return _fail(
                    result,
                    "incomplete",
                    "pool_unlinked_to_tranche",
                    f"Pool {pid} is not linked to any tranche while poolsLinkedToSpecificTranches=yes.",
                )
            deal_coa_p = sum(tranche_meta[tid]["coa"] for tid in linked_tranches)
            if deal_coa_p <= 0:
                return _fail(result, "error", "zero_denominator", f"Deal COA for pool {pid} graph must be > 0.")
            pool_fe = float(pool_res["financed_emissions_tco2e"])
            sum_contrib = 0.0
            for tid in linked_tranches:
                taf = tranche_meta[tid]["coa"] / deal_coa_p
                contrib = taf * pool_fe
                sum_contrib += contrib
                tranche_fe[tid] += contrib
                if pool_res.get("scope1_tco2e") is not None:
                    tranche_s1[tid] += float(pool_res["scope1_tco2e"]) * taf
                if pool_res.get("scope2_tco2e") is not None:
                    tranche_s2[tid] += float(pool_res["scope2_tco2e"]) * taf
                if pool_res.get("scope3_tco2e") is not None:
                    tranche_has_s3[tid] = True
                    tranche_s3[tid] += float(pool_res["scope3_tco2e"]) * taf
            if abs(sum_contrib - pool_fe) > max(1e-6, abs(pool_fe) * 1e-9):
                return _fail(
                    result,
                    "error",
                    "taf_conservation_failed",
                    f"Pool {pid}: Σ tranche contributions ({sum_contrib}) != pool FE ({pool_fe}).",
                )

        tranche_results = []
        for tid, meta in tranche_meta.items():
            linked = meta["linked"]
            # TAF display: share of first linked pool graph (informational when multi-pool)
            first_pid = linked[0]
            first_linked = [t for t, m in tranche_meta.items() if first_pid in m["linked"]]
            deal_coa_disp = sum(tranche_meta[t]["coa"] for t in first_linked) or meta["coa"]
            taf_disp = meta["coa"] / deal_coa_disp if deal_coa_disp else None
            tranche_results.append(
                {
                    "tranche_id": tid,
                    "status": "complete",
                    "taf": _round(taf_disp),
                    "tranche_coa": meta["coa"],
                    "deal_coa": deal_coa_disp,
                    "linked_pool_ids": linked,
                    "financed_emissions_tco2e": _round(tranche_fe[tid]),
                    "scope1_tco2e": _round(tranche_s1[tid]),
                    "scope2_tco2e": _round(tranche_s2[tid]),
                    "scope3_tco2e": _round(tranche_s3[tid]) if tranche_has_s3[tid] else None,
                }
            )
        return {
            "status": "complete",
            "tranche_results": tranche_results,
            "deal_coa": sum(m["coa"] for m in tranche_meta.values()),
        }

    # Shared capital structure across all pools / PoP FE
    deal_coa = 0.0
    for tr in tranche_rows:
        tid = _text(_pick(tr, "trancheId", "tranche_id"))
        tcoa = _num(_pick(tr, "currentOutstandingAmount", "current_outstanding_amount"))
        if tcoa is None or tcoa < 0:
            return _fail(result, "incomplete", "missing_tranche_coa", f"Tranche {tid} needs COA >= 0.")
        if tcoa == 0:
            warnings.append(f"Tranche {tid} has zero COA — TAF share will be 0.")
        deal_coa += float(tcoa)
        usable.append({"tranche_id": tid, "coa": float(tcoa)})
    if deal_coa <= 0:
        return _fail(result, "error", "zero_denominator", "Applicable deal COA (Σ tranche COA) must be > 0.")

    tranche_results = []
    sum_tranche_fe = 0.0
    for tr in usable:
        taf = tr["coa"] / deal_coa
        fe = taf * deal_pool_fe
        sum_tranche_fe += fe
        tranche_results.append(
            {
                "tranche_id": tr["tranche_id"],
                "status": "complete",
                "taf": _round(taf),
                "tranche_coa": tr["coa"],
                "deal_coa": deal_coa,
                "financed_emissions_tco2e": _round(fe),
                "scope1_tco2e": _round(float(deal_scope["scope1"]) * taf)
                if deal_scope.get("scope1") is not None
                else None,
                "scope2_tco2e": _round(float(deal_scope["scope2"]) * taf)
                if deal_scope.get("scope2") is not None
                else None,
                "scope3_tco2e": _round(float(deal_scope["scope3"]) * taf)
                if deal_scope.get("scope3") is not None
                else None,
            }
        )
    if abs(sum_tranche_fe - deal_pool_fe) > max(1e-6, abs(deal_pool_fe) * 1e-9):
        return _fail(
            result,
            "error",
            "taf_conservation_failed",
            f"Σ tranche FE ({sum_tranche_fe}) != deal pool/PoP FE ({deal_pool_fe}).",
        )
    return {"status": "complete", "tranche_results": tranche_results, "deal_coa": deal_coa}


def build_loan_results(
    *,
    collateral_rows: Sequence[Dict[str, Any]],
    loan_rows: Sequence[Dict[str, Any]],
    result: Dict[str, Any],
) -> Dict[str, Any]:
    """Absolute × CAF per loan. Mutates nothing on result except via _fail return."""
    col_by_id = {_text(_pick(c, "collateralId", "collateral_id")): c for c in collateral_rows}
    collateral_results: List[Dict[str, Any]] = []
    abs_by_col: Dict[str, Dict[str, Any]] = {}
    for col in collateral_rows:
        abs_res = absolute_emissions_for_collateral(col)
        collateral_results.append(abs_res)
        abs_by_col[_text(_pick(col, "collateralId", "collateral_id"))] = abs_res
        if abs_res["status"] == "unsupported":
            return _fail(result, "unsupported", abs_res.get("code") or "unsupported", abs_res.get("message") or "")
        if abs_res["status"] != "complete":
            result["collateral"] = collateral_results
            return _fail(
                result,
                "incomplete",
                abs_res.get("code") or "incomplete_underlying",
                abs_res.get("message") or "Underlying absolute emissions incomplete.",
            )

    loan_results: List[Dict[str, Any]] = []
    for loan in loan_rows:
        lid = _text(_pick(loan, "loanId", "loan_id"))
        loan_coa = _num(_pick(loan, "currentOutstandingAmount", "current_outstanding_amount"))
        loan_ooa = _num(_pick(loan, "originalOutstandingAmount", "original_outstanding_amount"))
        col_ids = [_text(x) for x in (_pick(loan, "collateralIds", "collateral_ids", default=[]) or [])]
        if not col_ids:
            return _fail(result, "incomplete", "loan_missing_collateral", f"Loan {lid} has no collateralIds.")
        parts = []
        s1 = s2 = s3 = 0.0
        has_s3 = False
        dq_weights: List[Tuple[float, float]] = []
        for cid in col_ids:
            col = col_by_id.get(cid)
            if not col:
                return _fail(result, "error", "unknown_association", f"Loan {lid} references missing collateral {cid}.")
            abs_res = abs_by_col[cid]
            ctype = _text(_pick(col, "collateralType", "collateral_type"))
            class_inputs = _pick(col, "classInputs", "class_inputs", default={}) or {}
            if not isinstance(class_inputs, dict):
                class_inputs = {}
            equity_debt, evic = _company_denoms(class_inputs)
            avo = _num(_pick(col, "assetValueAtOrigination", "asset_value_at_origination", "attributionDenominator"))
            uav = _num(_pick(col, "updatedAssetValue", "updated_asset_value"))
            caf_res = compute_caf(
                collateral_type=ctype,
                loan_coa=loan_coa,
                loan_ooa=loan_ooa,
                avo=avo,
                uav=uav,
                equity_plus_debt=equity_debt,
                evic=evic,
            )
            if caf_res["status"] != "complete":
                result["collateral"] = collateral_results
                return _fail(
                    result,
                    caf_res["status"],
                    caf_res.get("code") or "caf_error",
                    caf_res.get("message") or "CAF failed.",
                    extra={"loan_id": lid, "collateral_id": cid, "caf": caf_res},
                )
            caf = float(caf_res["caf"])
            abs_total = float(abs_res["absolute_total_tco2e"])
            fe = abs_total * caf
            parts.append(
                {
                    "collateral_id": cid,
                    "collateral_type": ctype,
                    "absolute_total_tco2e": _round(abs_total),
                    "caf": _round(caf),
                    "caf_basis": caf_res.get("caf_basis"),
                    "caf_capped": caf_res.get("caf_capped"),
                    "financed_emissions_tco2e": _round(fe),
                }
            )
            s1 += float(abs_res.get("absolute_scope1_tco2e") or 0.0) * caf
            s2 += float(abs_res.get("absolute_scope2_tco2e") or 0.0) * caf
            if abs_res.get("absolute_scope3_tco2e") is not None:
                has_s3 = True
                s3 += float(abs_res["absolute_scope3_tco2e"]) * caf
            dq = abs_res.get("data_quality_score")
            if dq is not None and loan_coa:
                dq_weights.append((loan_coa, float(dq)))
        loan_fe = sum(float(p["financed_emissions_tco2e"]) for p in parts)
        loan_results.append(
            {
                "loan_id": lid,
                "status": "complete",
                "financed_emissions_tco2e": _round(loan_fe),
                "scope1_tco2e": _round(s1),
                "scope2_tco2e": _round(s2),
                "scope3_tco2e": _round(s3) if has_s3 else None,
                "current_outstanding_amount": loan_coa,
                "collateral_parts": parts,
                "data_quality_score": _coa_weighted(dq_weights),
            }
        )
    return {
        "status": "complete",
        "collateral_results": collateral_results,
        "loan_results": loan_results,
        "loan_fe_by_id": {r["loan_id"]: r for r in loan_results},
    }
