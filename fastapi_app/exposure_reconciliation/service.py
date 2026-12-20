"""Reconcile registered financing, legacy exposures and historical assessments.

Registered facilities are counted once from the effective position snapshot.
Legacy exposures are added only when no financing register exists, or when they
remain unmatched. Confirmed links never add the legacy balance a second time.
PCAF inputs and PGT assessments do not create a second financing total.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from ..financing_instance import is_aggregate_formula
from ..financing_register.models import FinancingFacility, FinancingPositionSnapshot
from ..financing_register.service import _register_table_exists
from ..ghg_models import FinancedEmission
from ..pgt.models import PgtAssessment
from ..portfolio_models import Counterparty, Exposure
from .models import ExposureFacilityReconciliation

ZERO = Decimal("0")


def _money(value: Optional[Decimal]) -> Optional[str]:
    if value is None:
        return None
    return format(value.quantize(Decimal("0.01")), "f")


def _decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None
    if not amount.is_finite():
        return None
    return amount


def _table_exists(db: Session, schema: str, name: str) -> bool:
    getter = getattr(db, "get_bind", None)
    if getter is None:
        return False
    try:
        bind = getter()
    except Exception:  # noqa: BLE001
        return False
    if bind is None:
        return False
    try:
        return inspect(bind).has_table(name, schema=schema)
    except Exception:  # noqa: BLE001
        return False


def _amount_field(amount_basis: str) -> str:
    if amount_basis == "committed_financing":
        return "committed_amount"
    if amount_basis == "outstanding_financing":
        return "outstanding_amount"
    raise HTTPException(status_code=422, detail="amount_basis must be outstanding_financing or committed_financing")


def reconcile_records(
    *,
    organization_id: uuid.UUID,
    reporting_year: int,
    currency: str,
    amount_basis: str,
    facilities: Sequence[Any],
    snapshots: Sequence[Any],
    exposures: Sequence[Any],
    counterparties: Sequence[Any],
    confirmations: Sequence[Any],
    pcaf_rows: Sequence[Any],
    pgt_rows: Sequence[Any],
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
) -> Dict[str, Any]:
    """Pure reconciliation over already tenant-filtered records."""
    currency = currency.upper()
    amount_attr = _amount_field(amount_basis)
    parties = {row.id: row for row in counterparties}
    facility_by_id = {row.id: row for row in facilities}

    effective: Dict[uuid.UUID, Any] = {}
    conflicted_facilities = set()
    conflicts: List[Dict[str, Any]] = []
    excluded_currency: List[Dict[str, Any]] = []
    excluded_period: List[Dict[str, Any]] = []
    incomplete: List[Dict[str, Any]] = []

    for snap in snapshots:
        if not getattr(snap, "is_effective", False) or getattr(snap, "superseded_by_id", None) is not None:
            continue
        facility = facility_by_id.get(snap.facility_id)
        if facility is None:
            continue
        if snap.reporting_year != reporting_year:
            excluded_period.append(
                {
                    "facility_id": str(facility.id),
                    "snapshot_id": str(snap.id),
                    "reporting_year": snap.reporting_year,
                    "reason": "reporting_year_differs",
                }
            )
            continue
        if period_start and snap.period_end < period_start:
            continue
        if period_end and snap.period_start > period_end:
            continue
        snap_currency = str(snap.currency or facility.currency or "").upper()
        if snap_currency != currency or str(facility.currency or "").upper() != currency:
            excluded_currency.append(
                {
                    "facility_id": str(facility.id),
                    "facility_reference": facility.facility_reference,
                    "currency": snap_currency or facility.currency,
                    "reason": "currency_not_aggregated",
                }
            )
            continue
        prior = effective.get(facility.id)
        if prior is not None or facility.id in conflicted_facilities:
            snapshot_ids = [str(snap.id)]
            if prior is not None:
                snapshot_ids.insert(0, str(prior.id))
            conflicts.append(
                {
                    "kind": "multiple_effective_snapshots",
                    "facility_id": str(facility.id),
                    "snapshot_ids": snapshot_ids,
                    "reason": "more_than_one_effective_snapshot",
                }
            )
            conflicted_facilities.add(facility.id)
            effective.pop(facility.id, None)
            continue
        effective[facility.id] = snap

    registered: List[Dict[str, Any]] = []
    registered_total = ZERO
    registered_known = 0
    facilities_in_currency = [
        row for row in facilities if str(row.currency or "").upper() == currency
    ]
    excluded_ids = {item["facility_id"] for item in excluded_currency}
    for row in facilities:
        if str(row.currency or "").upper() == currency or str(row.id) in excluded_ids:
            continue
        excluded_currency.append(
            {
                "facility_id": str(row.id),
                "facility_reference": row.facility_reference,
                "currency": row.currency,
                "reason": "currency_not_aggregated",
            }
        )
    for facility in facilities_in_currency:
        snap = None if facility.id in conflicted_facilities else effective.get(facility.id)
        amount = _decimal(getattr(snap, amount_attr, None)) if snap is not None else None
        party = parties.get(facility.counterparty_id)
        if facility.id in conflicted_facilities:
            incomplete.append(
                {
                    "kind": "facility_with_conflicting_positions",
                    "facility_id": str(facility.id),
                    "facility_reference": facility.facility_reference,
                    "reason": "current_balance_not_counted_until_one_effective_snapshot_remains",
                }
            )
        elif snap is None:
            incomplete.append(
                {
                    "kind": "facility_without_effective_position",
                    "facility_id": str(facility.id),
                    "facility_reference": facility.facility_reference,
                    "reason": "no_effective_snapshot_for_reporting_position",
                }
            )
        elif amount is None:
            incomplete.append(
                {
                    "kind": "missing_position_amount",
                    "facility_id": str(facility.id),
                    "snapshot_id": str(snap.id),
                    "reason": "amount_missing_not_zero",
                }
            )
        else:
            registered_total += amount
            registered_known += 1
        registered.append(
            {
                "facility_id": str(facility.id),
                "facility_reference": facility.facility_reference,
                "counterparty_id": str(facility.counterparty_id),
                "counterparty_name": getattr(party, "name", None),
                "sector": getattr(party, "sector", None),
                "currency": facility.currency,
                "snapshot_id": str(snap.id) if snap is not None else None,
                "reporting_year": snap.reporting_year if snap is not None else None,
                "amount": _money(amount),
                "amount_basis": amount_basis,
                "category": "confirmed_registered_facility",
            }
        )

    confirmation_by_exposure = {row.exposure_id: row for row in confirmations}
    confirmed_for_facility: Dict[str, List[str]] = {}
    reconciled_legacy: List[Dict[str, Any]] = []
    unmatched_legacy: List[Dict[str, Any]] = []
    legacy_total = ZERO
    unmatched_total = ZERO
    reconciled_legacy_total = ZERO

    for exposure in exposures:
        amount = _decimal(exposure.amount_pkr) or ZERO
        legacy_total += amount
        party = parties.get(exposure.counterparty_id)
        link = confirmation_by_exposure.get(exposure.id)
        item = {
            "exposure_id": str(exposure.id),
            "counterparty_id": str(exposure.counterparty_id),
            "counterparty_name": getattr(party, "name", None),
            "sector": getattr(party, "sector", None),
            "amount_pkr": _money(amount),
            "currency": "PKR",
        }
        if link is None:
            item["category"] = "unmatched_legacy_exposure"
            unmatched_legacy.append(item)
            unmatched_total += amount
            continue
        facility = facility_by_id.get(link.financing_facility_id)
        item["category"] = "explicitly_reconciled_legacy_exposure"
        item["financing_facility_id"] = str(link.financing_facility_id)
        item["facility_reference"] = getattr(facility, "facility_reference", None)
        reconciled_legacy.append(item)
        reconciled_legacy_total += amount
        confirmed_for_facility.setdefault(str(link.financing_facility_id), []).append(str(exposure.id))
        if facility is None:
            conflicts.append(
                {
                    "kind": "confirmation_missing_facility",
                    "exposure_id": str(exposure.id),
                    "financing_facility_id": str(link.financing_facility_id),
                    "reason": "confirmed_facility_not_in_organization",
                }
            )
            continue
        if facility.counterparty_id != exposure.counterparty_id:
            conflicts.append(
                {
                    "kind": "confirmation_counterparty_mismatch",
                    "exposure_id": str(exposure.id),
                    "financing_facility_id": str(facility.id),
                    "reason": "confirmed_records_do_not_share_counterparty",
                }
            )
        snap = effective.get(facility.id)
        facility_amount = _decimal(getattr(snap, amount_attr, None)) if snap is not None else None
        if (
            currency == "PKR"
            and facility_amount is not None
            and amount != facility_amount
        ):
            conflicts.append(
                {
                    "kind": "confirmed_amount_difference",
                    "exposure_id": str(exposure.id),
                    "financing_facility_id": str(facility.id),
                    "legacy_amount_pkr": _money(amount),
                    "registered_amount": _money(facility_amount),
                    "reason": "confirmed_relationship_amounts_differ",
                }
            )

    for facility_id, exposure_ids in confirmed_for_facility.items():
        if len(exposure_ids) > 1:
            conflicts.append(
                {
                    "kind": "multiple_exposures_confirmed_to_one_facility",
                    "financing_facility_id": facility_id,
                    "exposure_ids": exposure_ids,
                    "reason": "one_facility_cannot_absorb_several_legacy_balances_without_review",
                }
            )

    historical_pcaf = []
    for row in pcaf_rows:
        if is_aggregate_formula(getattr(row, "formula_id", None)):
            continue
        if getattr(row, "financing_facility_id", None):
            continue
        historical_pcaf.append(
            {
                "calculation_id": str(row.id),
                "counterparty_id": str(row.counterparty_id) if row.counterparty_id else None,
                "formula_id": row.formula_id,
                "category": "historical_assessment_without_facility_binding",
                "source": "pcaf",
            }
        )

    historical_pgt = []
    for row in pgt_rows:
        if getattr(row, "financing_facility_id", None) and getattr(row, "financing_snapshot_id", None):
            continue
        historical_pgt.append(
            {
                "assessment_id": str(row.id),
                "counterparty_id": str(row.counterparty_id),
                "financing_instance_id": row.financing_instance_id,
                "reporting_year": row.reporting_year,
                "category": "historical_assessment_without_facility_binding",
                "source": "pgt",
            }
        )

    register_present = len(facilities) > 0
    pending = unmatched_total if register_present else ZERO
    consolidated: Optional[Decimal]
    status: str
    if not register_present:
        consolidated = legacy_total if exposures else None
        status = "legacy_only" if exposures else "empty"
    elif unmatched_legacy or conflicts or incomplete or excluded_currency:
        consolidated = None
        status = "unreconciled"
    elif currency != "PKR" and unmatched_legacy:
        consolidated = None
        status = "unreconciled"
    else:
        consolidated = registered_total
        status = "reconciled"

    # Legacy-only organizations keep their current exposure total.
    # Registered organizations never add unmatched legacy balances into the consolidated total.
    display_total = consolidated
    if status == "legacy_only":
        display_total = legacy_total

    counterparty_amounts: Dict[str, Decimal] = {}
    sector_amounts: Dict[str, Decimal] = {}
    if status == "legacy_only":
        for exposure in exposures:
            amount = _decimal(exposure.amount_pkr) or ZERO
            key = str(exposure.counterparty_id)
            counterparty_amounts[key] = counterparty_amounts.get(key, ZERO) + amount
    elif status == "reconciled":
        for row in registered:
            if row["amount"] is None:
                continue
            key = row["counterparty_id"]
            counterparty_amounts[key] = counterparty_amounts.get(key, ZERO) + Decimal(row["amount"])
    for counterparty_id, amount in counterparty_amounts.items():
        party = parties.get(uuid.UUID(counterparty_id))
        sector = (getattr(party, "sector", None) or "Unspecified").strip() or "Unspecified"
        sector_amounts[sector] = sector_amounts.get(sector, ZERO) + amount

    return {
        "organization_id": str(organization_id),
        "reporting_year": reporting_year,
        "currency": currency,
        "amount_basis": amount_basis,
        "status": status,
        "consolidated_available": consolidated is not None or status == "legacy_only",
        "totals": {
            "registered_outstanding_financing": _money(registered_total) if register_present else None,
            "legacy_financing_exposure": _money(legacy_total) if exposures else None,
            "reconciled_portfolio_exposure": _money(display_total) if display_total is not None else None,
            "exposure_pending_reconciliation": _money(pending) if register_present else None,
            "explicitly_reconciled_legacy_exposure": _money(reconciled_legacy_total) if reconciled_legacy else None,
        },
        "counts": {
            "registered_facilities": len(registered),
            "registered_facilities_with_amount": registered_known,
            "explicitly_reconciled_legacy_exposures": len(reconciled_legacy),
            "unmatched_legacy_exposures": len(unmatched_legacy),
            "conflicts": len(conflicts),
            "incomplete_records": len(incomplete),
            "historical_pcaf_without_binding": len(historical_pcaf),
            "historical_pgt_without_binding": len(historical_pgt),
            "excluded_other_currency": len(excluded_currency),
        },
        "registered_facilities": registered,
        "explicitly_reconciled_legacy_exposures": reconciled_legacy,
        "unmatched_legacy_exposures": unmatched_legacy,
        "conflicts": conflicts,
        "incomplete_records": incomplete,
        "excluded_currency": excluded_currency,
        "excluded_period": excluded_period,
        "historical_assessments_without_facility_binding": historical_pcaf + historical_pgt,
        "counterparty_exposure": [
            {"counterparty_id": key, "amount": _money(amount)}
            for key, amount in sorted(counterparty_amounts.items())
        ],
        "sector_exposure": [
            {"sector": key, "amount": _money(amount)}
            for key, amount in sorted(sector_amounts.items())
        ],
        "notes": [
            "Each registered facility is counted once from its effective position snapshot.",
            "Superseded snapshots are excluded from the current balance.",
            "PCAF calculation amounts and PGT allocations are not added to financing exposure.",
            "Legacy exposures are not matched by counterparty name or amount.",
            "A consolidated total is shown only when registered and legacy records are reconciled or the organization has no financing register.",
            "Different currencies are not added together.",
        ],
    }


def _load_confirmations(db: Session, organization_id: uuid.UUID) -> List[Any]:
    if not _table_exists(db, "public", "exposure_facility_reconciliation"):
        return []
    return (
        db.query(ExposureFacilityReconciliation)
        .filter(ExposureFacilityReconciliation.organization_id == organization_id)
        .all()
    )


def portfolio_reconciliation(
    db: Session,
    organization_id: uuid.UUID,
    *,
    reporting_year: int,
    currency: str,
    amount_basis: str = "outstanding_financing",
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
) -> Dict[str, Any]:
    facilities: List[Any] = []
    snapshots: List[Any] = []
    if _register_table_exists(db):
        facilities = (
            db.query(FinancingFacility)
            .filter(FinancingFacility.organization_id == organization_id)
            .all()
        )
        facility_ids = [row.id for row in facilities]
        if facility_ids:
            snapshots = (
                db.query(FinancingPositionSnapshot)
                .filter(
                    FinancingPositionSnapshot.organization_id == organization_id,
                    FinancingPositionSnapshot.facility_id.in_(facility_ids),
                )
                .all()
            )
    exposures = db.query(Exposure).filter(Exposure.organization_id == organization_id).all()
    counterparties = db.query(Counterparty).filter(Counterparty.organization_id == organization_id).all()
    pcaf_rows = (
        db.query(FinancedEmission).filter(FinancedEmission.organization_id == organization_id).all()
        if _table_exists(db, "app", "financed_emissions")
        else []
    )
    pgt_rows = []
    if _table_exists(db, "public", "pgt_assessment"):
        pgt_rows = db.query(PgtAssessment).filter(PgtAssessment.organization_id == organization_id).all()
    return reconcile_records(
        organization_id=organization_id,
        reporting_year=reporting_year,
        currency=currency,
        amount_basis=amount_basis,
        facilities=facilities,
        snapshots=snapshots,
        exposures=exposures,
        counterparties=counterparties,
        confirmations=_load_confirmations(db, organization_id),
        pcaf_rows=pcaf_rows,
        pgt_rows=pgt_rows,
        period_start=period_start,
        period_end=period_end,
    )


def confirm_reconciliation(
    db: Session,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID,
    *,
    exposure_id: uuid.UUID,
    financing_facility_id: uuid.UUID,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    if not _table_exists(db, "public", "exposure_facility_reconciliation"):
        raise HTTPException(status_code=503, detail="Exposure reconciliation is not available")
    exposure = (
        db.query(Exposure)
        .filter(Exposure.id == exposure_id, Exposure.organization_id == organization_id)
        .first()
    )
    if exposure is None:
        raise HTTPException(status_code=404, detail="Exposure not found")
    facility = (
        db.query(FinancingFacility)
        .filter(
            FinancingFacility.id == financing_facility_id,
            FinancingFacility.organization_id == organization_id,
        )
        .first()
    )
    if facility is None:
        raise HTTPException(status_code=404, detail="Financing facility not found")
    if facility.counterparty_id != exposure.counterparty_id:
        raise HTTPException(
            status_code=409,
            detail="A legacy exposure can be confirmed only against a facility of the same counterparty",
        )
    existing = (
        db.query(ExposureFacilityReconciliation)
        .filter(
            ExposureFacilityReconciliation.organization_id == organization_id,
            ExposureFacilityReconciliation.exposure_id == exposure_id,
        )
        .first()
    )
    if existing is not None:
        if existing.financing_facility_id != financing_facility_id:
            raise HTTPException(status_code=409, detail="This exposure is already confirmed against another facility")
        return {
            "id": str(existing.id),
            "exposure_id": str(existing.exposure_id),
            "financing_facility_id": str(existing.financing_facility_id),
            "counterparty_id": str(existing.counterparty_id),
            "confirmed": True,
        }
    row = ExposureFacilityReconciliation(
        organization_id=organization_id,
        exposure_id=exposure.id,
        financing_facility_id=facility.id,
        counterparty_id=exposure.counterparty_id,
        confirmed_by=actor_id,
        note=(note or "").strip() or None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "id": str(row.id),
        "exposure_id": str(row.exposure_id),
        "financing_facility_id": str(row.financing_facility_id),
        "counterparty_id": str(row.counterparty_id),
        "confirmed": True,
    }
