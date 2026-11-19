"""Phase 6C.3 — multi-pool, tranche-specific pools, PoP (literal Table 5.8-3).

Independent fixture algebra only — not PCAF published worked-example claims.
"""

from __future__ import annotations

from fastapi_app.ssp_calc import calculate_ssp_draft


def _mortgage(cid: str, avo: float, scope2: float, dq: float = 2):
    return {
        "collateralId": cid,
        "name": cid,
        "collateralType": "mortgage",
        "attributionDenominator": avo,
        "assetValueAtOrigination": avo,
        "emissionsPath": "reported",
        "scope1Emissions": 0,
        "scope2Emissions": scope2,
        "dataQualityScore": dq,
    }


def _loan(lid: str, cols, coa: float):
    return {
        "loanId": lid,
        "name": lid,
        "collateralIds": cols,
        "currentOutstandingAmount": coa,
    }


def _pool(pid: str, allocations):
    return {
        "poolId": pid,
        "name": pid,
        "loanIds": [a["loanId"] for a in allocations],
        "loanAllocations": allocations,
    }


def _base(**overrides):
    draft = {
        "eligibility": {
            "isStructuredProduct": "yes",
            "underlyingIdentifiable": "yes",
            "structureFamily": "true-sale",
            "collateralFamily": "residential-real-estate",
            "hasTranches": "yes",
            "hasPoolOfPools": "no",
            "poolsLinkedToSpecificTranches": "no",
        },
        "deal": {
            "dealName": "6C.3 Fixture",
            "structureType": "rmbs",
            "reportingYear": "2024",
            "hasTranches": "yes",
            "hasPoolOfPools": "no",
            "poolsLinkedToSpecificTranches": "no",
        },
        "emissionsPath": "lookthrough",
        "collateral": [_mortgage("c1", 100, 10)],
        "loans": [_loan("l1", ["c1"], 40)],
        "pools": [_pool("p1", [{"loanId": "l1", "amountInPool": 40}])],
        "poolOfPools": None,
        "tranches": [
            {"trancheId": "t1", "name": "Senior", "currentOutstandingAmount": 40, "linkedPoolIds": []}
        ],
        "holdings": [
            {"holdingId": "h1", "name": "Bank", "trancheId": "t1", "bankOutstandingInvestment": 10}
        ],
    }
    draft.update(overrides)
    return draft


def test_two_independent_pools_shared_capital():
    # Pool A: abs 10, CAF 40/100=0.4 → loan FE 4, LAF1 → pool 4
    # Pool B: abs 20, CAF 50/200=0.25 → loan FE 5, LAF1 → pool 5
    # Deal pool FE = 9; TAF=1; IAF=45/90=0.5 → holding 4.5
    draft = _base(
        collateral=[_mortgage("c1", 100, 10), _mortgage("c2", 200, 20)],
        loans=[_loan("l1", ["c1"], 40), _loan("l2", ["c2"], 50)],
        pools=[
            _pool("p1", [{"loanId": "l1", "amountInPool": 40}]),
            _pool("p2", [{"loanId": "l2", "amountInPool": 50}]),
        ],
        tranches=[{"trancheId": "t1", "currentOutstandingAmount": 90, "linkedPoolIds": []}],
        holdings=[{"holdingId": "h1", "trancheId": "t1", "bankOutstandingInvestment": 45}],
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "complete", result
    by_p = {p["pool_id"]: p for p in result["pools"]}
    assert by_p["p1"]["financed_emissions_tco2e"] == 4.0
    assert by_p["p2"]["financed_emissions_tco2e"] == 5.0
    assert result["pool_financed_emissions"] == 9.0
    assert result["financed_emissions"] == 4.5


def test_shared_loan_partial_laf_across_pools():
    # Loan FE = 10 * (40/100) = 4
    # p1 amount 25 → LAF 0.625 → contrib 2.5
    # p2 amount 15 → LAF 0.375 → contrib 1.5
    # Σ pools = 4; TAF1; IAF 10/40 → holding 1.0
    draft = _base(
        pools=[
            _pool("p1", [{"loanId": "l1", "amountInPool": 25}]),
            _pool("p2", [{"loanId": "l1", "amountInPool": 15}]),
        ],
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "complete", result
    by_p = {p["pool_id"]: p for p in result["pools"]}
    assert by_p["p1"]["financed_emissions_tco2e"] == 2.5
    assert by_p["p2"]["financed_emissions_tco2e"] == 1.5
    assert result["pool_financed_emissions"] == 4.0
    assert result["financed_emissions"] == 1.0


def test_laf_overallocation_rejected():
    draft = _base(
        pools=[
            _pool("p1", [{"loanId": "l1", "amountInPool": 30}]),
            _pool("p2", [{"loanId": "l1", "amountInPool": 20}]),
        ]
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "error"
    assert result["code"] == "laf_sum_exceeds_loan"


def test_tranche_specific_pools_separate_graphs():
    # p1 FE=4 linked only to t1; p2 FE=5 linked only to t2
    # Each local deal COA = that tranche alone → TAF=1 per graph
    # h1 IAF=10/40 on t1 FE=4 → 1.0; h2 IAF=20/50 on t2 FE=5 → 2.0
    draft = _base(
        eligibility={
            **_base()["eligibility"],
            "poolsLinkedToSpecificTranches": "yes",
        },
        deal={**_base()["deal"], "poolsLinkedToSpecificTranches": "yes"},
        collateral=[_mortgage("c1", 100, 10), _mortgage("c2", 200, 20)],
        loans=[_loan("l1", ["c1"], 40), _loan("l2", ["c2"], 50)],
        pools=[
            _pool("p1", [{"loanId": "l1", "amountInPool": 40}]),
            _pool("p2", [{"loanId": "l2", "amountInPool": 50}]),
        ],
        tranches=[
            {"trancheId": "t1", "currentOutstandingAmount": 40, "linkedPoolIds": ["p1"]},
            {"trancheId": "t2", "currentOutstandingAmount": 50, "linkedPoolIds": ["p2"]},
        ],
        holdings=[
            {"holdingId": "h1", "trancheId": "t1", "bankOutstandingInvestment": 10},
            {"holdingId": "h2", "trancheId": "t2", "bankOutstandingInvestment": 20},
        ],
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "complete", result
    by_t = {t["tranche_id"]: t for t in result["tranches"]}
    assert by_t["t1"]["financed_emissions_tco2e"] == 4.0
    assert by_t["t2"]["financed_emissions_tco2e"] == 5.0
    by_h = {h["holding_id"]: h for h in result["holdings"]}
    assert by_h["h1"]["financed_emissions_tco2e"] == 1.0
    assert by_h["h2"]["financed_emissions_tco2e"] == 2.0


def test_pop_full_inclusion_literal_table():
    # pools FE 4 and 5; amounts 40 and 50; PoP COA 90
    # weights 40/90 and 50/90; FE_PoP = 4*(40/90)+5*(50/90) = (160+250)/90 = 4.555...
    # With full inclusion matching pool COAs and PoP COA = Σ amounts, weights sum to 1:
    # FE_PoP = 4+5 = 9 when amounts equal pool FE bases... wait: weights * FE_pool:
    # 40/90*4 + 50/90*5 = 160/90 + 250/90 = 410/90 ≈ 4.5556 — NOT 9.
    # Literal table is a blend of FE by COA share of PoP, not Σ FE.
    # For Σ FE conservation under literal table, need each weight=1 which requires
    # single-pool PoP or PoP_COA == each amount (impossible for multi). Documented Q1.
    # Full inclusion fixture: amounts = pool COAs, PoP COA = sum → blend.
    draft = _base(
        deal={**_base()["deal"], "hasPoolOfPools": "yes"},
        eligibility={**_base()["eligibility"], "hasPoolOfPools": "yes"},
        collateral=[_mortgage("c1", 100, 10), _mortgage("c2", 200, 20)],
        loans=[_loan("l1", ["c1"], 40), _loan("l2", ["c2"], 50)],
        pools=[
            {
                **_pool("p1", [{"loanId": "l1", "amountInPool": 40}]),
                "poolCurrentOutstandingAmount": 40,
            },
            {
                **_pool("p2", [{"loanId": "l2", "amountInPool": 50}]),
                "poolCurrentOutstandingAmount": 50,
            },
        ],
        poolOfPools={
            "poolOfPoolsId": "pop1",
            "name": "PoP",
            "poolIds": ["p1", "p2"],
            "currentOutstandingAmount": 90,
            "poolAllocations": [
                {"poolId": "p1", "amountInPop": 40},
                {"poolId": "p2", "amountInPop": 50},
            ],
        },
        tranches=[{"trancheId": "t1", "currentOutstandingAmount": 90, "linkedPoolIds": []}],
        holdings=[{"holdingId": "h1", "trancheId": "t1", "bankOutstandingInvestment": 45}],
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "complete", result
    pop = result["pool_of_pools"]
    expected = round(4.0 * (40 / 90) + 5.0 * (50 / 90), 6)
    assert abs(pop["financed_emissions_tco2e"] - expected) < 1e-6
    assert abs(sum(r["weight"] for r in pop["member_rows"]) - 1.0) < 1e-9
    # IAF 0.5 × FE_PoP
    assert abs(result["financed_emissions"] - expected * 0.5) < 1e-6


def test_pop_partial_weight_warning():
    # Only p1 included with amount 40 into PoP COA 100 → weight 0.4; FE_PoP = 0.4*4 = 1.6
    draft = _base(
        deal={**_base()["deal"], "hasPoolOfPools": "yes"},
        eligibility={**_base()["eligibility"], "hasPoolOfPools": "yes"},
        pools=[
            {
                **_pool("p1", [{"loanId": "l1", "amountInPool": 40}]),
                "poolCurrentOutstandingAmount": 40,
            }
        ],
        poolOfPools={
            "poolOfPoolsId": "pop1",
            "poolIds": ["p1"],
            "currentOutstandingAmount": 100,
            "poolAllocations": [{"poolId": "p1", "amountInPop": 40}],
        },
        tranches=[{"trancheId": "t1", "currentOutstandingAmount": 100, "linkedPoolIds": []}],
        holdings=[{"holdingId": "h1", "trancheId": "t1", "bankOutstandingInvestment": 50}],
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "complete", result
    assert result["pool_of_pools"]["financed_emissions_tco2e"] == 1.6
    assert any("weights sum" in w.lower() or "composition weights" in w.lower() for w in result["warnings"])


def test_reported_multi_pool_path():
    draft = _base(
        emissionsPath="reported_pool",
        collateral=[],
        loans=[],
        pools=[
            {
                "poolId": "p1",
                "loanIds": [],
                "loanAllocations": [],
                "reportedEmissionsTotal": 8,
                "reportedSource": "Trustee A",
                "poolCurrentOutstandingAmount": 40,
            },
            {
                "poolId": "p2",
                "loanIds": [],
                "loanAllocations": [],
                "reportedEmissionsTotal": 4,
                "reportedSource": "Trustee B",
                "poolCurrentOutstandingAmount": 20,
            },
        ],
        tranches=[{"trancheId": "t1", "currentOutstandingAmount": 60, "linkedPoolIds": []}],
        holdings=[{"holdingId": "h1", "trancheId": "t1", "bankOutstandingInvestment": 30}],
    )
    result = calculate_ssp_draft(draft)
    assert result["status"] == "complete", result
    assert result["pool_financed_emissions"] == 12.0
    assert result["financed_emissions"] == 6.0


def test_single_pool_regression_still_one():
    result = calculate_ssp_draft(_base())
    assert result["status"] == "complete", result
    assert result["financed_emissions"] == 1.0
