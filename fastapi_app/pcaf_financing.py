"""FI.1 PCAF binding to a financing facility and dated position.

Does not run PCAF formulas, copy register amounts into exposures, or rewrite
a saved calculation when a snapshot is later corrected.
"""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .financing_instance import (
    extract_financing_instance_id,
    extract_reporting_year,
    is_aggregate_formula,
    normalize_financing_instance_id,
)
from .financing_register import FEATURE_FLAG
from .financing_register.models import FinancingFacility, FinancingPositionSnapshot
from .financing_register.service import _register_table_exists
from .pcaf_instrument_mapping import instrument_supports_formula
from .portfolio_models import Counterparty
from .ssp_drafts import is_ssp_formula_id
from .uop_drafts import is_uop_formula_id

AMOUNT_BASIS = "outstanding_financing"
SUPPORTED_ASSET_CLASSES = (
    "corporate-bond",
    "business-loan",
    "project-finance",
    "mortgage",
    "sovereign-debt",
    "motor-vehicle-loan",
    "commercial-real-estate",
)
SUPPORTED_FORMULA_MARKERS = SUPPORTED_ASSET_CLASSES + (
    "listed-equity",
    "unlisted-equity",
    "motor-vehicle",
)
DEFERRED_CASES = (
    {
        "id": "use-of-proceeds",
        "reason": "Use-of-proceeds structures finance named assets and are not a single outstanding facility amount.",
    },
    {
        "id": "securitization",
        "reason": "Securitizations and structured products use tranche and pool structures.",
    },
    {
        "id": "facilitated",
        "reason": "Facilitated emissions use facilitated amounts, which the register position basis does not supply to PCAF.",
    },
    {
        "id": "aggregate",
        "reason": "Aggregate rows summarise a counterparty calculation and are not a financing facility.",
    },
    {
        "id": "missing-identity",
        "reason": "A calculation without financing_instance_id has no facility identity to bind.",
    },
    {
        "id": "historical-unbound",
        "reason": "Existing saved calculations stay unbound until an explicit later reconciliation.",
    },
)

BINDING_INPUT_KEYS = (
    "financing_facility_id",
    "financing_snapshot_id",
    "financing_amount_basis",
    "financing_currency",
    "financing_period_start",
    "financing_period_end",
)


def formula_supports_binding(formula_id: Optional[str], calc_kind: Optional[str]) -> bool:
    if (calc_kind or "").strip().lower() != "finance":
        return False
    key = (formula_id or "").strip().lower()
    if not key or is_aggregate_formula(key) or is_uop_formula_id(key) or is_ssp_formula_id(key):
        return False
    if "facilitated" in key:
        return False
    return any(marker in key for marker in SUPPORTED_FORMULA_MARKERS)


def supported_structures() -> Dict[str, Any]:
    return {
        "supported_asset_classes": list(SUPPORTED_ASSET_CLASSES),
        "supported_formula_markers": list(SUPPORTED_FORMULA_MARKERS),
        "amount_basis": AMOUNT_BASIS,
        "deferred": list(DEFERRED_CASES),
    }


def _uuid(value: Any) -> Optional[uuid.UUID]:
    if value is None or value == "":
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Financing facility and snapshot references must be UUIDs") from exc


def _date(value: Any) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Financing period dates must be ISO dates") from exc


def _decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Outstanding amount is not a valid number") from exc
    if not amount.is_finite():
        raise HTTPException(status_code=422, detail="Outstanding amount is not a valid number")
    return amount


def _currency(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    text = str(value).strip().upper()
    if len(text) != 3 or not text.isalpha():
        raise HTTPException(status_code=422, detail="Financing currency must be a three-letter ISO code")
    return text


def extract_binding_request(
    *,
    inputs: Optional[Dict[str, Any]] = None,
    financing_facility_id: Any = None,
    financing_snapshot_id: Any = None,
    financing_amount_basis: Any = None,
    financing_currency: Any = None,
    financing_period_start: Any = None,
    financing_period_end: Any = None,
) -> Dict[str, Any]:
    source = dict(inputs or {})
    return {
        "financing_facility_id": financing_facility_id if financing_facility_id is not None else source.get("financing_facility_id"),
        "financing_snapshot_id": financing_snapshot_id if financing_snapshot_id is not None else source.get("financing_snapshot_id"),
        "financing_amount_basis": financing_amount_basis if financing_amount_basis is not None else source.get("financing_amount_basis"),
        "financing_currency": financing_currency if financing_currency is not None else source.get("financing_currency") or source.get("currency"),
        "financing_period_start": financing_period_start if financing_period_start is not None else source.get("financing_period_start") or source.get("period_start"),
        "financing_period_end": financing_period_end if financing_period_end is not None else source.get("financing_period_end") or source.get("period_end"),
    }


def binding_requested(request: Dict[str, Any]) -> bool:
    return any(request.get(key) not in (None, "") for key in ("financing_facility_id", "financing_snapshot_id"))


def clear_binding_fields() -> Dict[str, Any]:
    return {
        "financing_facility_id": None,
        "financing_snapshot_id": None,
        "financing_amount_basis": None,
        "financing_currency": None,
        "financing_period_start": None,
        "financing_period_end": None,
        "financing_outstanding_amount": None,
    }


def _register_ready(db: Session) -> bool:
    return os.environ.get(FEATURE_FLAG) == "1" and _register_table_exists(db)


def list_facilities_for_counterparty(db: Session, organization_id: uuid.UUID, counterparty_id: uuid.UUID) -> Dict[str, Any]:
    if not _register_ready(db):
        return {"items": [], "total": 0, "supported": supported_structures()}
    rows = (
        db.query(FinancingFacility)
        .filter(
            FinancingFacility.organization_id == organization_id,
            FinancingFacility.counterparty_id == counterparty_id,
        )
        .all()
    )
    items = [
        {
            "id": str(row.id),
            "instance_key": row.instance_key,
            "facility_reference": row.facility_reference,
            "instrument_type": row.instrument_type,
            "currency": row.currency,
            "status": row.status,
            "counterparty_id": str(row.counterparty_id),
        }
        for row in sorted(rows, key=lambda item: (item.facility_reference, str(item.id)))
    ]
    return {"items": items, "total": len(items), "supported": supported_structures()}


def list_positions(
    db: Session,
    organization_id: uuid.UUID,
    counterparty_id: uuid.UUID,
    instance_id: str,
    reporting_year: int,
    period_start: date,
    period_end: date,
    currency: str,
) -> Dict[str, Any]:
    from .pgt import financing as pgt_financing

    # Same matching rules as PGT, restricted to outstanding financing for PCAF.
    payload = pgt_financing.options(
        db,
        organization_id,
        counterparty_id,
        instance_id,
        reporting_year,
        period_start,
        period_end,
        currency,
        AMOUNT_BASIS,
    )
    payload["amount_basis"] = AMOUNT_BASIS
    return payload


def resolve_binding(
    db: Session,
    *,
    organization_id: uuid.UUID,
    counterparty_id: Optional[uuid.UUID],
    formula_id: Optional[str],
    calc_kind: str,
    inputs: Dict[str, Any],
    request: Dict[str, Any],
) -> Dict[str, Any]:
    """Validate an optional binding and return frozen calculation fields.

    Unbound requests return cleared binding columns and leave inputs unchanged
    except for removing stale binding keys.
    """
    cleaned_inputs = dict(inputs or {})
    if not binding_requested(request):
        for key in BINDING_INPUT_KEYS:
            cleaned_inputs.pop(key, None)
        return {"inputs": cleaned_inputs, **clear_binding_fields(), "bound": False}

    if not _register_ready(db):
        raise HTTPException(status_code=422, detail="Financing register positions are not available")
    if not formula_supports_binding(formula_id, calc_kind):
        raise HTTPException(status_code=422, detail="This PCAF calculation cannot bind a financing facility")
    if counterparty_id is None:
        raise HTTPException(status_code=422, detail="A counterparty is required to bind a financing facility")

    facility_id = _uuid(request.get("financing_facility_id"))
    snapshot_id = _uuid(request.get("financing_snapshot_id"))
    if facility_id is None or snapshot_id is None:
        raise HTTPException(status_code=422, detail="PCAF financing binding requires both facility and snapshot")

    basis = str(request.get("financing_amount_basis") or AMOUNT_BASIS).strip()
    if basis != AMOUNT_BASIS:
        raise HTTPException(status_code=422, detail="PCAF financing binding uses outstanding financing only")

    currency = _currency(request.get("financing_currency"))
    period_start = _date(request.get("financing_period_start"))
    period_end = _date(request.get("financing_period_end"))
    if currency is None or period_start is None or period_end is None:
        raise HTTPException(status_code=422, detail="PCAF financing binding requires currency and reporting period")
    if period_end < period_start:
        raise HTTPException(status_code=422, detail="Reporting period end must be on or after the start date")

    instance_id = extract_financing_instance_id(cleaned_inputs)
    if not instance_id:
        raise HTTPException(status_code=422, detail="PCAF financing binding requires financing_instance_id")
    year_text = extract_reporting_year(cleaned_inputs)
    if not year_text or not str(year_text).isdigit() or len(str(year_text)) != 4:
        raise HTTPException(status_code=422, detail="PCAF financing binding requires a four-digit reporting year")
    reporting_year = int(year_text)

    facility = (
        db.query(FinancingFacility)
        .filter(
            FinancingFacility.id == facility_id,
            FinancingFacility.organization_id == organization_id,
        )
        .first()
    )
    if facility is None:
        raise HTTPException(status_code=422, detail="Financing facility is not available for this calculation")
    if facility.counterparty_id != counterparty_id:
        raise HTTPException(status_code=422, detail="Financing facility counterparty does not match the calculation")
    if facility.instance_key != instance_id:
        raise HTTPException(status_code=422, detail="Financing facility identity does not match financing_instance_id")
    if facility.currency != currency:
        raise HTTPException(status_code=422, detail="Financing facility currency does not match the calculation")
    counterparty = (
        db.query(Counterparty)
        .filter(
            Counterparty.id == counterparty_id,
            Counterparty.organization_id == organization_id,
        )
        .first()
    )
    if not instrument_supports_formula(
        facility.instrument_type,
        formula_id,
        getattr(counterparty, "counterparty_type", None),
    ):
        raise HTTPException(
            status_code=422,
            detail="This financing instrument cannot be bound to the selected PCAF asset class",
        )

    snapshot_query = db.query(FinancingPositionSnapshot).filter(
        FinancingPositionSnapshot.id == snapshot_id,
        FinancingPositionSnapshot.organization_id == organization_id,
        FinancingPositionSnapshot.facility_id == facility.id,
    )
    if isinstance(db, Session):
        snapshot_query = snapshot_query.with_for_update(read=True).populate_existing()
    snapshot = snapshot_query.first()
    if snapshot is None:
        raise HTTPException(status_code=422, detail="Financing position is not available for this facility")
    if not snapshot.is_effective or snapshot.superseded_by_id is not None:
        raise HTTPException(status_code=409, detail="Financing position was superseded; choose an effective position")
    if (
        snapshot.reporting_year,
        snapshot.period_start,
        snapshot.period_end,
        snapshot.currency,
    ) != (reporting_year, period_start, period_end, currency):
        raise HTTPException(status_code=422, detail="Financing position must match the calculation year, period and currency")
    if snapshot.outstanding_amount is None or not snapshot.outstanding_amount.is_finite():
        raise HTTPException(status_code=422, detail="Bound financing position has no outstanding amount")

    submitted = _decimal(cleaned_inputs.get("outstanding_amount"))
    if submitted is None or submitted != snapshot.outstanding_amount:
        raise HTTPException(
            status_code=422,
            detail="PCAF outstanding amount must match the bound financing snapshot",
        )

    # Keep the submitted outstanding value so the existing PCAF engine still
    # receives the same numeric input. The frozen register amount is stored on
    # the calculation row and is not rewritten by a later snapshot correction.
    cleaned_inputs["outstanding_amount"] = cleaned_inputs.get("outstanding_amount")
    cleaned_inputs["financing_facility_id"] = str(facility.id)
    cleaned_inputs["financing_snapshot_id"] = str(snapshot.id)
    cleaned_inputs["financing_amount_basis"] = AMOUNT_BASIS
    cleaned_inputs["financing_currency"] = currency
    cleaned_inputs["financing_period_start"] = period_start.isoformat()
    cleaned_inputs["financing_period_end"] = period_end.isoformat()
    cleaned_inputs["financing_instance_id"] = instance_id
    cleaned_inputs["reporting_year"] = str(reporting_year)

    return {
        "inputs": cleaned_inputs,
        "financing_facility_id": facility.id,
        "financing_snapshot_id": snapshot.id,
        "financing_amount_basis": AMOUNT_BASIS,
        "financing_currency": currency,
        "financing_period_start": period_start,
        "financing_period_end": period_end,
        "financing_outstanding_amount": snapshot.outstanding_amount,
        "bound": True,
        "as_of_date": snapshot.as_of_date.isoformat(),
    }


def context_for_row(db: Session, row: Any) -> Dict[str, Any]:
    snapshot_id = getattr(row, "financing_snapshot_id", None)
    facility_id = getattr(row, "financing_facility_id", None)
    frozen = getattr(row, "financing_outstanding_amount", None)
    if snapshot_id is None or facility_id is None:
        return {
            "status": "unbound",
            "facility_id": None,
            "snapshot_id": None,
            "amount_basis": None,
            "amount": None,
            "currency": None,
            "is_complete": False,
        }
    snapshot = None
    if _register_table_exists(db):
        snapshot = (
            db.query(FinancingPositionSnapshot)
            .filter(
                FinancingPositionSnapshot.id == snapshot_id,
                FinancingPositionSnapshot.organization_id == row.organization_id,
                FinancingPositionSnapshot.facility_id == facility_id,
            )
            .first()
        )
    if snapshot is None:
        state = "missing_snapshot"
    elif not snapshot.is_effective or snapshot.superseded_by_id is not None:
        state = "superseded"
    else:
        state = "verified"
    return {
        "status": state,
        "facility_id": str(facility_id),
        "snapshot_id": str(snapshot_id),
        "amount_basis": getattr(row, "financing_amount_basis", None),
        "amount": None if frozen is None else format(frozen, "f"),
        "currency": getattr(row, "financing_currency", None),
        "period_start": row.financing_period_start.isoformat() if getattr(row, "financing_period_start", None) else None,
        "period_end": row.financing_period_end.isoformat() if getattr(row, "financing_period_end", None) else None,
        "as_of_date": snapshot.as_of_date.isoformat() if snapshot is not None else None,
        "is_complete": state == "verified",
        "historical_amount_preserved": True,
    }


def normalize_instance(value: Any) -> Optional[str]:
    return normalize_financing_instance_id(value)
