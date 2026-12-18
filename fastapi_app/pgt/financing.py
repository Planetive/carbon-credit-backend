"""Explicit PGT financial context; no PCAF balances or register allocations."""

from __future__ import annotations

import os

from fastapi import HTTPException
from sqlalchemy.orm import Session, load_only

from ..financing_register import FEATURE_FLAG
from ..financing_register.models import FinancingFacility, FinancingPositionSnapshot
from ..financing_register.service import _register_table_exists

AMOUNT_FIELDS = {
    "outstanding_financing": "outstanding_amount",
    "committed_financing": "committed_amount",
}


def _snapshots(db, organization_id, facility_id):
    return db.query(FinancingPositionSnapshot).filter(
        FinancingPositionSnapshot.organization_id == organization_id,
        FinancingPositionSnapshot.facility_id == facility_id,
    )


def _matches(query, year, period_start, period_end, currency):
    return query.filter(
        FinancingPositionSnapshot.reporting_year == year,
        FinancingPositionSnapshot.period_start == period_start,
        FinancingPositionSnapshot.period_end == period_end,
        FinancingPositionSnapshot.currency == currency,
    )


def _facility(db, organization_id, counterparty_id, instance_id, *, lock=False):
    if os.environ.get(FEATURE_FLAG) != "1" or not _register_table_exists(db):
        return None
    query = db.query(FinancingFacility).filter(
        FinancingFacility.organization_id == organization_id,
        FinancingFacility.counterparty_id == counterparty_id,
        FinancingFacility.instance_key == instance_id,
    )
    if isinstance(db, Session):
        query = query.options(load_only(FinancingFacility.id))
        if lock:
            # Same order as position correction: facility, then snapshot.
            query = query.with_for_update(read=True, key_share=True)
    return query.first()


def _amount(snapshot, basis):
    field = AMOUNT_FIELDS.get(basis)
    value = getattr(snapshot, field) if snapshot is not None and field else None
    return value if value is not None and value.is_finite() and value >= 0 else None


def _string(amount):
    return None if amount is None else format(amount, "f")


def options(db, organization_id, counterparty_id, instance_id, year, start, end, currency, basis):
    if basis not in AMOUNT_FIELDS:
        return {"items": [], "total": 0}
    facility = _facility(db, organization_id, counterparty_id, instance_id.strip())
    if facility is None:
        return {"items": [], "total": 0}
    query = _matches(_snapshots(db, organization_id, facility.id), year, start, end, currency).filter_by(
        is_effective=True, superseded_by_id=None,
    )
    rows = sorted(query.all(), key=lambda row: (row.as_of_date, str(row.id)), reverse=True)
    return {
        "items": [
            {
                "id": str(row.id),
                "as_of_date": row.as_of_date.isoformat(),
                "reporting_year": row.reporting_year,
                "period_start": row.period_start.isoformat(),
                "period_end": row.period_end.isoformat(),
                "currency": row.currency,
                **{field: _string(_amount(row, basis)) for basis, field in AMOUNT_FIELDS.items()},
            }
            for row in rows
        ],
        "total": len(rows),
    }


def resolve(db, organization_id, counterparty_id, instance_id, year, start, end, currency, basis, snapshot_id):
    if basis not in AMOUNT_FIELDS:
        raise HTTPException(422, "This amount basis does not support a financing position")
    facility = _facility(db, organization_id, counterparty_id, instance_id, lock=True)
    if facility is None:
        raise HTTPException(422, "Financing position is not available for this facility")
    query = _snapshots(db, organization_id, facility.id).filter(FinancingPositionSnapshot.id == snapshot_id)
    # Protect the selection against concurrent correction until revision and audit
    # commit. FOR SHARE conflicts with the correction's snapshot update.
    if isinstance(db, Session):
        query = query.with_for_update(read=True).populate_existing()
    snapshot = query.first()
    if snapshot is None:
        raise HTTPException(422, "Financing position is not available for this facility")
    if not snapshot.is_effective or snapshot.superseded_by_id is not None:
        raise HTTPException(409, "Financing position was superseded; choose an effective position")
    if (snapshot.reporting_year, snapshot.period_start, snapshot.period_end, snapshot.currency) != (year, start, end, currency):
        raise HTTPException(422, "Financing position must match the assessment year, period and currency")
    return snapshot


def bound_snapshot(db, assessment):
    if assessment.financing_snapshot_id is None:
        return None
    # Saved bindings remain readable with the financing-register flag disabled.
    return _snapshots(db, assessment.organization_id, assessment.financing_facility_id).filter(
        FinancingPositionSnapshot.id == assessment.financing_snapshot_id
    ).first()


def bound_amount(snapshot, basis):
    # A superseded balance is not financially complete. It remains the cap for
    # any edits while the assessment explicitly retains that historical binding.
    return _amount(snapshot, basis)


def context(db, assessment):
    snapshot = bound_snapshot(db, assessment)
    amount = _amount(snapshot, assessment.amount_basis)
    if assessment.amount_basis not in AMOUNT_FIELDS:
        state = "unsupported_basis"
    elif snapshot is None:
        state = "unbound"
    elif not snapshot.is_effective or snapshot.superseded_by_id is not None:
        state = "superseded"
    elif amount is None:
        state = "missing_amount"
    else:
        state = "verified"
    return {
        "snapshot_id": str(assessment.financing_snapshot_id) if assessment.financing_snapshot_id else None,
        "facility_id": str(assessment.financing_facility_id) if assessment.financing_facility_id else None,
        "as_of_date": snapshot.as_of_date.isoformat() if snapshot is not None else None,
        "amount_basis": assessment.amount_basis,
        "amount": _string(amount),
        "currency": assessment.currency,
        "status": state,
        "is_complete": state == "verified",
    }


def superseded_ids(db, organization_id, snapshot_ids):
    if not snapshot_ids:
        return set()
    query = db.query(FinancingPositionSnapshot).filter(
        FinancingPositionSnapshot.organization_id == organization_id,
        FinancingPositionSnapshot.id.in_(snapshot_ids),
    )
    return {
        str(row.id) for row in query.all()
        if row.id in snapshot_ids and (not row.is_effective or row.superseded_by_id is not None)
    }
