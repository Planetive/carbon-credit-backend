"""POST /api/v1/ssp/calculate — PCAF §5.8 preview + gated reportable Save."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..auth_org import OrgContext
from ..db import get_db
from .financed_emissions import _persist_financed_row
from ..ssp_calc import calculate_ssp_draft
from ..ssp_calc_schemas import SspCalculateRequest, SspCalculateResponse
from ..ssp_drafts import (
    _check_deal_lock,
    _check_holding_lock,
    _compose_draft,
    _commit,
    _load_graph,
    _now,
    find_holding_by_instance,
    get_org_deal,
    get_org_holding,
)
from ..ssp_models import SSP_METHODOLOGY_VERSION, SspCalculation
from ..ssp_reportable import (
    assert_reportable_gates,
    assert_reporting_year_not_overwrite,
    attach_fingerprint,
    parent_inputs,
    persist_fields,
)
from ..platform.access.gates import require_module
from .deps import require_org_context

router = APIRouter(
    prefix="/ssp",
    tags=["ssp-calculate"],
    dependencies=[Depends(require_module("pcaf_securitization"))],
)


def _merge_draft(stored: Dict[str, Any], overlay: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not overlay:
        return dict(stored or {})
    merged = dict(stored or {})
    for key, value in overlay.items():
        if key in (
            "eligibility",
            "deal",
            "collateral",
            "loans",
            "pools",
            "poolOfPools",
            "tranches",
            "holdings",
        ) and isinstance(value, (dict, list)):
            merged[key] = value
        else:
            merged[key] = value
    return merged


def _dec(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _persist_preview(
    db: Session,
    *,
    organization_id: uuid.UUID,
    deal_id: uuid.UUID,
    holding_id: uuid.UUID,
    reporting_year: Optional[str],
    result: Dict[str, Any],
) -> None:
    """Store non-reportable preview provenance only (0020 CHECK)."""
    calc = SspCalculation(
        id=uuid.uuid4(),
        organization_id=organization_id,
        deal_id=deal_id,
        holding_id=holding_id,
        collateral_row_id=None,
        reporting_year=reporting_year,
        methodology_version=result.get("methodology_version") or SSP_METHODOLOGY_VERSION,
        formula_id=result.get("formula_id"),
        status="draft",
        inputs={
            "emissions_path": result.get("emissions_path"),
            "structure_type": result.get("structure_type"),
            "preview": True,
            "calculation_fingerprint": result.get("calculation_fingerprint"),
        },
        results=result,
        financed_emissions=_dec(result.get("financed_emissions")),
        attribution_factor=_dec(result.get("iaf")),
        data_quality_score=_dec(result.get("data_quality_score")),
        financed_scope1_tco2e=_dec((result.get("scope_breakdown") or {}).get("scope1")),
        financed_scope2_tco2e=_dec((result.get("scope_breakdown") or {}).get("scope2")),
        financed_scope3_tco2e=_dec((result.get("scope_breakdown") or {}).get("scope3")),
        include_in_portfolio=False,
        is_reportable=False,
        provenance={
            "kind": "ssp_preview_calculation",
            "phase": "6D",
            "reportable": False,
            "include_in_portfolio": False,
            "calculated_at": _now().isoformat(),
        },
        created_at=_now(),
        updated_at=_now(),
    )
    db.add(calc)


def _holding_investment(draft: Dict[str, Any], holding_client_id: Optional[str]) -> Optional[float]:
    holdings = draft.get("holdings") or []
    if not holdings:
        return None
    chosen = None
    if holding_client_id:
        for row in holdings:
            if str(row.get("holdingId") or row.get("holding_id") or "") == holding_client_id:
                chosen = row
                break
    if chosen is None:
        chosen = holdings[0]
    value = chosen.get("bankOutstandingInvestment")
    if value is None:
        value = chosen.get("bank_outstanding_investment")
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@router.post("/calculate", response_model=SspCalculateResponse)
def calculate_ssp(
    body: SspCalculateRequest,
    ctx: OrgContext = Depends(require_org_context),
    db: Session = Depends(get_db),
) -> SspCalculateResponse:
    deal = None
    holding = None
    stored_draft: Dict[str, Any] = {}

    if body.financing_instance_id:
        holding = find_holding_by_instance(
            db,
            organization_id=ctx.organization_id,
            financing_instance_id=body.financing_instance_id,
            counterparty_id=body.counterparty_id,
        )
        if holding is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSP holding not found")
        deal = get_org_deal(db, ctx.organization_id, holding.deal_id)
        graph = _load_graph(db, ctx.organization_id, deal.id)
        stored_draft = _compose_draft(deal, holding, graph)
        if body.expected_holding_updated_at is not None:
            _check_holding_lock(holding, body.expected_holding_updated_at)
        if body.expected_deal_updated_at is not None:
            siblings = [row for row in graph.holdings if row.id != holding.id]
            _check_deal_lock(deal, body.expected_deal_updated_at, siblings=siblings)
    elif body.holding_id:
        holding = get_org_holding(db, ctx.organization_id, body.holding_id)
        if holding is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSP holding not found")
        deal = get_org_deal(db, ctx.organization_id, holding.deal_id)
        graph = _load_graph(db, ctx.organization_id, deal.id)
        stored_draft = _compose_draft(deal, holding, graph)
        if body.expected_holding_updated_at is not None:
            _check_holding_lock(holding, body.expected_holding_updated_at)
        if body.expected_deal_updated_at is not None:
            siblings = [row for row in graph.holdings if row.id != holding.id]
            _check_deal_lock(deal, body.expected_deal_updated_at, siblings=siblings)
    elif body.deal_id:
        deal = get_org_deal(db, ctx.organization_id, body.deal_id)
        if deal is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSP deal not found")
        if body.expected_deal_updated_at is not None:
            graph = _load_graph(db, ctx.organization_id, deal.id)
            _check_deal_lock(deal, body.expected_deal_updated_at, siblings=graph.holdings)

    draft = _merge_draft(stored_draft, body.draft)
    if not draft:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="draft is required when no stored SSP holding/deal is loaded",
        )

    calc = calculate_ssp_draft(draft, holding_id=body.holding_client_id)
    reporting_year = (
        getattr(deal, "reporting_year", None)
        if deal is not None
        else (draft.get("deal") or {}).get("reportingYear")
        or (draft.get("deal") or {}).get("reporting_year")
        or draft.get("reportingYear")
        or draft.get("reporting_year")
    )
    attach_fingerprint(
        calc,
        reporting_year=str(reporting_year) if reporting_year else None,
        deal_updated_at=getattr(deal, "updated_at", None) if deal else None,
        holding_updated_at=getattr(holding, "updated_at", None) if holding else None,
    )

    persisted = False
    if body.persist_preview and calc.get("status") == "complete" and holding is not None and deal is not None:
        _persist_preview(
            db,
            organization_id=ctx.organization_id,
            deal_id=deal.id,
            holding_id=holding.id,
            reporting_year=getattr(deal, "reporting_year", None),
            result=calc,
        )
        snap = dict(holding.draft_snapshot or {})
        snap["lastPreviewCalculation"] = {
            "status": calc.get("status"),
            "financed_emissions": calc.get("financed_emissions"),
            "calculation_fingerprint": calc.get("calculation_fingerprint"),
            "calculated_at": datetime.now(timezone.utc).isoformat(),
            "is_reportable": False,
            "include_in_portfolio": False,
        }
        holding.draft_snapshot = snap
        holding.is_reportable = False
        holding.include_in_portfolio = False
        holding.updated_at = _now()
        db.add(holding)
        _commit(db)
        persisted = True
    elif body.persist_preview and holding is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="persist_preview requires a stored financing_instance_id or holding_id",
        )

    persisted_reportable = False
    reportable_record_id = None
    double_count_guard = None
    if body.persist_reportable:
        if holding is None or deal is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "SSP_DRAFT_REQUIRED",
                    "message": "Reportable Save requires an existing SSP draft holding.",
                },
            )
        instance_id = holding.financing_instance_id
        assert_reportable_gates(
            calc,
            expected_fingerprint=body.expected_fingerprint,
            financing_instance_id=instance_id,
            reporting_year=reporting_year,
        )
        assert_reporting_year_not_overwrite(
            db,
            organization_id=ctx.organization_id,
            counterparty_id=holding.counterparty_id,
            financing_instance_id=instance_id,
            reporting_year=str(reporting_year),
        )
        inputs = parent_inputs(
            calc,
            financing_instance_id=instance_id,
            reporting_year=str(reporting_year),
            deal_id=str(deal.id),
            holding_id=str(holding.id),
            deal_name=getattr(deal, "deal_name", None),
            structure_type=getattr(deal, "structure_type", None) or calc.get("structure_type"),
            counterparty_id=holding.counterparty_id,
            outstanding_amount=_holding_investment(draft, body.holding_client_id),
        )
        fields = persist_fields(calc, inputs)
        record = _persist_financed_row(
            db,
            organization_id=ctx.organization_id,
            user_id=ctx.user.id,
            calc_kind="finance",
            formula_id=calc.get("formula_id"),
            fields=fields,
        )
        # Draft tables remain CHECK-forced non-reportable; only pointer metadata.
        snap = dict(holding.draft_snapshot or {})
        snap["lastReportableSave"] = {
            "reportable_record_id": str(record.id),
            "financed_emissions": calc.get("financed_emissions"),
            "calculation_fingerprint": calc.get("calculation_fingerprint"),
            "reporting_year": str(reporting_year),
            "saved_at": datetime.now(timezone.utc).isoformat(),
        }
        holding.draft_snapshot = snap
        holding.is_reportable = False
        holding.include_in_portfolio = False
        holding.updated_at = _now()
        db.add(holding)
        _commit(db)
        persisted_reportable = True
        reportable_record_id = str(record.id)
        double_count_guard = (record.results or {}).get("double_count_guard")

    return SspCalculateResponse(
        status=calc.get("status") or "error",
        code=calc.get("code"),
        message=calc.get("message"),
        methodology_version=calc.get("methodology_version") or SSP_METHODOLOGY_VERSION,
        pcaf_ref=calc.get("pcaf_ref"),
        formula_id=calc.get("formula_id"),
        formula_name=calc.get("formula_name"),
        emissions_path=calc.get("emissions_path"),
        structure_type=calc.get("structure_type"),
        emissions_unit=calc.get("emissions_unit") or "tCO2e",
        is_reportable=bool(persisted_reportable),
        include_in_portfolio=bool(persisted_reportable),
        financed_emissions=calc.get("financed_emissions"),
        scope_breakdown=calc.get("scope_breakdown"),
        data_quality_score=calc.get("data_quality_score"),
        iaf=calc.get("iaf"),
        taf=calc.get("taf"),
        deal_coa=calc.get("deal_coa"),
        pool_financed_emissions=calc.get("pool_financed_emissions"),
        collateral=calc.get("collateral") or [],
        loans=calc.get("loans") or [],
        pools=calc.get("pools") or [],
        tranches=calc.get("tranches") or [],
        holdings=calc.get("holdings") or [],
        pool_of_pools=calc.get("pool_of_pools"),
        notes=calc.get("notes") or [],
        warnings=calc.get("warnings") or [],
        provenance=calc.get("provenance") or {},
        error_details=calc.get("error_details"),
        persisted_preview=persisted,
        persisted_reportable=persisted_reportable,
        reportable_record_id=reportable_record_id,
        calculation_fingerprint=calc.get("calculation_fingerprint"),
        reporting_year=str(reporting_year) if reporting_year else None,
        financing_instance_id=getattr(holding, "financing_instance_id", None) if holding else None,
        deal_id=str(deal.id) if deal else None,
        holding_db_id=str(holding.id) if holding else None,
        deal_updated_at=deal.updated_at.isoformat() if deal and deal.updated_at else None,
        holding_updated_at=holding.updated_at.isoformat() if holding and holding.updated_at else None,
        double_count_guard=double_count_guard,
    )
